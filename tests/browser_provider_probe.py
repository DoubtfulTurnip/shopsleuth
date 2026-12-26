"""Local browser fixture for all Search and analysis connection tests."""
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch
from cryptography.fernet import Fernet
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shopsleuth.db import connection
from shopsleuth.web import create_app
from shopsleuth.provider_probe import PROVIDERS, QUOTA

SID = "u" * 43
CSRF = "fixture-csrf"



def reveal_admin_menu(page):
    menu = page.locator(".admin-menu")
    if not menu.evaluate("(el) => el.open"):
        menu.locator("summary").click()
    expect(menu.locator("nav")).to_be_visible()


def exercise(browser, base, width):
    context = browser.new_context(ignore_https_errors=True, viewport={"width": width, "height":900})
    context.add_cookies([{"name":"__Host-shopsleuth", "value":SID,"url":base,"secure":True,"httpOnly":True,"sameSite":"Lax"}])
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base + "/admin/settings#search-tools")
    reveal_admin_menu(page)
    page.get_by_role("link",name="Security & reputation").click()
    expect(page.get_by_role("heading",name="Security & reputation")).to_be_visible()
    expect(page.get_by_role("heading",name="Look up known threats and past reports")).to_be_visible()
    expect(page.get_by_role("heading",name="Request a new website scan")).to_be_visible()
    expect(page.get_by_role("heading",name="Check downloaded lists of unsafe links")).to_be_visible()
    expect(page.get_by_text("CheckPhish (new scan)",exact=True)).to_be_visible()
    other=page.locator("#other-security-sources")
    expect(other).to_be_visible()
    expect(page.get_by_text("VirusTotal",exact=True)).to_be_hidden()
    other.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_text("VirusTotal",exact=True)).to_be_visible()
    page.keyboard.press("Enter")
    expect(page.get_by_text("VirusTotal",exact=True)).to_be_hidden()
    urlscan=page.locator("details:has(form[data-provider='urlscan'])")
    urlscan.locator("summary").click()
    expect(urlscan.get_by_label("Replace credential")).to_be_visible()
    expect(urlscan.get_by_text("It does not request or publish a new scan.",exact=False)).to_be_visible()
    expect(urlscan.locator(".provider-state")).to_have_text("Off")
    expect(urlscan.locator(".provider-plan")).to_have_text("Free or paid account")
    expect(urlscan.get_by_text("Sends only the hostname",exact=False)).to_be_visible()
    private_scan=page.locator("details:has(form[data-provider='urlscan_private'])")
    private_scan.locator("summary").click()
    expect(private_scan.get_by_text("private visibility is not a confidentiality guarantee",exact=False)).to_be_visible()
    expect(private_scan.get_by_text("unrelated to ShopSleuth report sharing",exact=False)).to_be_visible()
    expect(private_scan.locator(".provider-plan")).to_have_text("Free or paid account")
    expect(private_scan.get_by_text("only when they choose it",exact=False)).to_be_visible()
    private_scan.locator("summary").click()
    cards = page.locator('[data-admin-section="security-reputation"] .provider-card')
    assert cards.first.bounding_box()["x"] == cards.nth(1).bounding_box()["x"]
    assert cards.nth(1).bounding_box()["y"] > cards.first.bounding_box()["y"]
    expect(urlscan.get_by_role("button",name="Test connection")).to_be_visible()
    feed=page.locator("details:has(form[data-provider='phishtank'])")
    feed.locator("summary").click()
    expect(feed.locator(".provider-plan")).to_have_text("Free service / application key")
    feed.get_by_label("Replace credential").fill("fixture-feed-key")
    feed.get_by_label("Enable this provider").check()
    feed.get_by_role("button",name="Save PhishTank (phishing link list)").click()
    expect(feed.locator(".provider-state")).to_have_text("On")
    expect(feed.get_by_label("Replace credential")).to_have_value("")
    expect(feed.get_by_label("Replace credential")).to_have_attribute("placeholder", "********")
    feed.get_by_role("button",name="Remove credential and disable provider").click()
    page.get_by_role("button",name="Remove and disable").click()
    expect(feed.locator(".provider-state")).to_have_text("Off")
    feed.locator("summary").click()
    scan=page.locator("details:has(form[data-provider='checkphish'])")
    scan.locator("summary").click()
    scan.get_by_label("Replace credential").fill("fixture-scan-key")
    scan.get_by_label("Maximum daily submissions (all accounts)").fill("2")
    scan.get_by_label("Enable this provider").check()
    scan.get_by_role("button",name="Save CheckPhish (new scan)").click()
    expect(scan.locator(".provider-state")).to_have_text("On")
    page.goto(base+"/")
    page.get_by_text("Optional security scans",exact=True).click()
    checkbox=page.get_by_role("checkbox",name="CheckPhish active scan")
    expect(checkbox).to_be_visible()
    expect(checkbox).not_to_be_checked()
    page.goto(base+"/admin/settings#security-reputation")
    scan=page.locator("details:has(form[data-provider='checkphish'])")
    scan.locator("summary").click()
    expect(scan.get_by_label("Maximum daily submissions (all accounts)")).to_have_value("2")
    scan.get_by_role("button",name="Remove credential and disable provider").click()
    page.get_by_role("button",name="Remove and disable").click()
    expect(scan.locator(".provider-state")).to_have_text("Off")
    scan.locator("summary").click()
    for name in PROVIDERS:
        security = name in ("web_risk","urlscan","phishtank","urlhaus","checkphish","urlscan_private","dns_context","rdap_context","nzbn")
        reveal_admin_menu(page)
        page.get_by_role("link",name="Security & reputation" if security else "Search & AI").click()
        card = page.locator(f"details:has(form[data-provider='{name}'])")
        if not card.evaluate("(el) => el.open"):
            card.locator("summary").click()
        button = card.get_by_role("button",name="Test connection")
        expect(button).to_be_visible()
        if name in QUOTA:
            button.click()
            expect(page.get_by_role("dialog")).to_contain_text("quota")
            page.get_by_role("button",name="Cancel",exact=True).click()
            expect(card.locator("[data-provider-probe-status]")).to_contain_text("Tests your saved settings")
        button.click()
        if name in QUOTA:
            page.get_by_role("button",name="Run test").click()
        expect(card.locator("[data-provider-probe-status]")).to_have_text("Provider is connected. A test request worked.")
        card.locator("summary").click()
    reveal_admin_menu(page)
    page.get_by_role("link", name="Page fetching").click()
    for name, label in (("firecrawl", "Firecrawl"), ("browserless", "Browserless")):
        card = page.locator(f"details:has(form[data-provider='{name}'])")
        if card.locator("summary").count() and not card.evaluate("(el) => el.open"):
            card.locator("summary").click()
        if name == "firecrawl":
            endpoint = card.get_by_label("Service URL")
            expect(endpoint).to_have_js_property("tagName", "SELECT")
            expect(endpoint.locator("option", has_text="http://10.9.8.7:3000")).to_have_count(1)
            expect(card.get_by_text("Only approved, network-isolated URLs can be used.", exact=False)).to_be_visible()
            expect(endpoint).to_have_value("http://10.9.8.7:3000")
            card.get_by_role("button", name="Save URL only").click()
            expect(card.locator(".provider-save-status")).to_contain_text("saved")
        card.get_by_role("button", name="Test connection").click()
        expect(card.locator(f"[data-probe-status='{name}']")).to_have_text(
            f"{label} is connected. Page fetching has not been tested.")
    assert not errors, errors
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    context.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        database = str(Path(temp) / "app.db")
        app = create_app({"TESTING":True,"DATABASE":database,"SECRET_KEY":"fixture-"*8,
                          "SHOPSLEUTH_SETTINGS_KEY":Fernet.generate_key().decode(),
                          "APP_URL":"https://app.example","OIDC_ISSUER":"https://auth.example/",
                          "OIDC_CLIENT_ID":"fixture","OIDC_CLIENT_SECRET":"fixture",
                          "ALLOWED_GROUPS":("users",),"OIDC_ADMIN_GROUPS":("admins",)})
        with connection(database) as db:
            data = json.dumps({"owner":"fixture","csrf":CSRF,"admin_group":"admins","admin_until":int(time.time())+300})
            db.execute("INSERT INTO sessions VALUES (?,?,?)",(SID,data,int(time.time())+300))
        server = make_server("127.0.0.1", 0, app, ssl_context="adhoc")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with sync_playwright() as p, patch("shopsleuth.sources.openrouter_models",return_value=[]), patch("shopsleuth.provider_probe.probe",return_value="Provider is connected. A test request worked.") as probe, \
                 patch.dict(os.environ, {"SHOPSLEUTH_ISOLATED_RENDERERS":"1", "SHOPSLEUTH_FIRECRAWL_ALLOWED_URLS":"http://10.9.8.7:3000", "SHOPSLEUTH_BROWSERLESS_URL":"http://10.9.8.8:3000"}), \
                 patch("shopsleuth.renderers.probe", return_value=200) as renderer_probe:
                browser = p.chromium.launch(channel="msedge")
                for width in (390,1440):
                    exercise(browser,f"https://127.0.0.1:{server.server_port}",width)
                assert probe.call_count == len(PROVIDERS)*2, probe.call_count
                assert renderer_probe.call_count == 4, renderer_probe.call_count
                print("All provider-test controls and both local renderers verified at 390px and 1440px.")
        finally:
            server.shutdown()
