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
    expect(page.get_by_role("heading",name="Website safety services")).to_be_visible()
    expect(page.get_by_role("heading",name="Other scanning services")).to_be_visible()
    expect(page.get_by_role("heading",name="Downloaded threat lists")).to_be_visible()
    expect(page.get_by_text("CheckPhish (new scan)",exact=True)).to_be_visible()
    expect(page.locator("#other-security-sources")).to_have_count(0)
    expect(page.get_by_text("VirusTotal",exact=True)).to_have_count(0)
    urlscan=page.locator("details:has(form[data-provider='urlscan'])")
    urlscan.locator(":scope > summary").click()
    expect(urlscan.get_by_label("API key", exact=True)).to_be_visible()
    expect(urlscan.locator("input[type=password]")).to_have_count(1)
    expect(page.locator("form[data-provider='urlscan_private']")).to_have_count(0)
    expect(urlscan.get_by_text("urlscan.io's own database",exact=False)).to_be_visible()
    expect(urlscan.get_by_text("not published to other users",exact=False)).to_be_visible()
    expect(urlscan.locator(".provider-plan")).to_have_text("Free or paid account")
    if urlscan.locator(".provider-state").inner_text() == "Off":
        urlscan.get_by_label("API key", exact=True).fill("fixture-urlscan-key")
        urlscan.get_by_label("Search previous scans").check()
        urlscan.get_by_label("Allow new website scans").check()
        urlscan.get_by_role("button",name="Save changes").click()
        expect(urlscan.locator(".provider-state")).to_have_text("On")
    # The currently active card and a disabled card use semantic colours
    # independent of dark/light theme or palette. Inject an isolated fixture
    # chip for the warning colour; actual warning text mapping is checked below.
    active = urlscan.locator(".provider-state")
    off = page.locator(".provider-state[data-status='off']").first
    expect(active).to_have_attribute("data-status", "active")
    expect(off).to_have_text("Off")
    page.evaluate("""() => {
        const warning=document.createElement("span");
        warning.className="provider-state";
        warning.dataset.status="warning";
        warning.id="fixture-warning-colour";
        warning.textContent="Not ready";
        document.querySelector(".admin-content").append(warning);
    }""")
    for theme in ("dark", "light"):
        for palette in ("blue", "amber", "plum", "evergreen"):
            page.evaluate("([theme,palette])=>{document.documentElement.dataset.theme=theme;document.documentElement.dataset.palette=palette}", [theme,palette])
            expect(active).to_have_css("background-color", "rgb(212, 248, 227)")
            expect(off).to_have_css("background-color", "rgb(255, 224, 228)")
            expect(page.locator("#fixture-warning-colour")).to_have_css("background-color", "rgb(255, 240, 189)")
    page.evaluate("document.querySelector('#fixture-warning-colour').remove()")
    expect(urlscan.get_by_label("API key", exact=True)).to_have_value("")
    expect(urlscan.get_by_label("API key", exact=True)).to_have_attribute("placeholder","********")
    expect(urlscan.get_by_label("Search previous scans")).to_be_checked()
    expect(urlscan.get_by_label("Allow new website scans")).to_be_checked()
    expect(urlscan.locator("[data-security-usage]")).not_to_have_text("Usage not loaded.")
    expect(urlscan.locator("[data-scan-usage]")).not_to_have_text("Usage not loaded.")
    assert urlscan.locator("input[type=password]").count() == 1
    for check_width in (320,390,1440):
        page.set_viewport_size({"width":check_width,"height":900})
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth"), check_width
        assert page.locator(".admin-sidebar").evaluate("el => getComputedStyle(el).position") == ("static" if check_width<832 else "sticky")
        expect(urlscan.get_by_label("API key",exact=True)).to_have_attribute("placeholder","********")
    page.set_viewport_size({"width":width,"height":900})

    if width == 390 and os.environ.get("SHOP_SECURITY_PREVIEW"):
        urlscan.screenshot(path=os.environ["SHOP_SECURITY_PREVIEW"], animations="disabled")
    # A single profile field covers both URLScan operations.
    page.goto(base+"/profile")
    page.locator(".advanced-profile > summary").click()
    page.locator(".profile-provider > summary").filter(has_text="urlscan.io").click()
    expect(page.get_by_role("heading",name="urlscan.io",exact=True)).to_have_count(1)
    page.goto(base+"/admin/settings#security-reputation")
    urlscan=page.locator("details:has(form[data-provider='urlscan'])")
    urlscan.locator(":scope > summary").click()
    cards = page.locator('[data-admin-section="security-reputation"] .provider-card')
    assert cards.first.bounding_box()["x"] == cards.nth(1).bounding_box()["x"]
    assert cards.nth(1).bounding_box()["y"] > cards.first.bounding_box()["y"]
    expect(urlscan.get_by_role("button",name="Test connection")).to_be_visible()
    urlscan.locator(".security-danger summary").click()
    urlscan.get_by_role("button", name="Remove key and turn off both checks").click()
    page.get_by_role("button",name="Cancel",exact=True).click()
    expect(urlscan.get_by_label("Search previous scans")).to_be_checked()
    expect(urlscan.get_by_label("Allow new website scans")).to_be_checked()
    urlscan.locator(".security-danger summary").click()
    feed=page.locator("details:has(form[data-provider='phishtank'])")
    feed.locator(":scope > summary").click()
    expect(feed.locator(".provider-plan")).to_have_text("Free service / application key")
    feed.get_by_label("Replace credential").fill("fixture-feed-key")
    feed.get_by_label("Enable this provider").check()
    feed.get_by_role("button",name="Save changes").click()
    expect(feed.locator(".provider-state")).to_have_text("On")
    expect(feed.get_by_label("Replace credential")).to_have_value("")
    expect(feed.get_by_label("Replace credential")).to_have_attribute("placeholder", "********")
    feed.locator(".security-danger summary").click()
    feed.get_by_role("button",name="Remove credential and disable provider").click()
    page.get_by_role("button",name="Remove and disable").click()
    expect(feed.locator(".provider-state")).to_have_text("Off")
    feed.locator(":scope > summary").click()
    scan=page.locator("details:has(form[data-provider='checkphish'])")
    scan.locator(":scope > summary").click()
    scan.get_by_label("Replace credential").fill("fixture-scan-key")
    scan.get_by_label("Maximum daily submissions (all accounts)").fill("2")
    scan.get_by_label("Enable this provider").check()
    scan.get_by_role("button",name="Save changes").click()
    expect(scan.locator(".provider-state")).to_have_text("On")
    page.goto(base+"/")
    checkbox=page.get_by_role("checkbox",name="Send link for security scans (optional)")
    page.get_by_role("button",name="About security scans").focus()
    expect(page.locator("#scan-tip")).to_contain_text("CheckPhish new scan")
    expect(checkbox).to_be_visible()
    expect(checkbox).not_to_be_checked()
    page.goto(base+"/admin/settings#security-reputation")
    scan=page.locator("details:has(form[data-provider='checkphish'])")
    scan.locator(":scope > summary").click()
    expect(scan.get_by_label("Maximum daily submissions (all accounts)")).to_have_value("2")
    scan.locator(".security-danger summary").click()
    scan.get_by_role("button",name="Remove credential and disable provider").click()
    page.get_by_role("button",name="Remove and disable").click()
    expect(scan.locator(".provider-state")).to_have_text("Off")
    scan.locator(":scope > summary").click()
    expect(page.get_by_role("heading",name="Business registration")).to_be_visible()
    for name in ("gleif","siren","us_ny","us_co","us_tx","companies_house","abn"):
        card=page.locator(f"details:has(form[data-provider='{name}'])")
        card.locator(":scope > summary").click()
        expect(card.locator("input[type=password]")).to_have_count(0 if name in ("gleif","siren","us_ny","us_co","us_tx") else 1)
        expect(card.get_by_label("Daily lookup requests cap")).to_be_visible()
        expect(card.get_by_role("button",name="Test connection")).to_be_visible()
        expect(card.locator("[data-security-usage]")).not_to_have_text("Usage not loaded.")
        if name in ("gleif","us_ny","us_co","us_tx"):
            card.get_by_label("Enable this provider").check()
            card.get_by_label("Daily lookup requests cap").fill("7")
            card.get_by_role("button",name="Save changes").click()
            expect(card.locator(".provider-state")).to_have_text("On")
            expect(card.get_by_label("Daily lookup requests cap")).to_have_value("7")
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
        if name in ("us_ny","us_co","us_tx") and os.environ.get("SHOP_REGISTRY_PREVIEW"):
            card.screenshot(path=os.path.join(os.environ["SHOP_REGISTRY_PREVIEW"],f"{name}-{width}.png"),animations="disabled")
        card.locator(":scope > summary").click()
    for name in (n for n in PROVIDERS if n != "urlscan_private"):
        security = name in ("web_risk","urlscan","phishtank","urlhaus","checkphish","urlscan_private","dns_context","rdap_context","nzbn","gleif","companies_house","abn","siren","us_ny","us_co","us_tx")
        reveal_admin_menu(page)
        page.get_by_role("link",name="Security & reputation" if security else "Search & AI").click()
        card = page.locator(f"details:has(form[data-provider='{name}'])")
        if not card.evaluate("(el) => el.open"):
            card.locator(":scope > summary").click()
        button = card.get_by_role("button",name="Test connection")
        expect(button).to_be_visible()
        if name in QUOTA:
            button.click()
            expect(page.get_by_role("dialog")).to_contain_text("quota")
            page.get_by_role("button",name="Cancel",exact=True).click()
            expect(card.locator("[data-provider-probe-status]")).to_contain_text("Tests the saved key" if name=="urlscan" else "Tests your saved settings")
        button.click()
        if name in QUOTA:
            page.get_by_role("button",name="Run test").click()
        expect(card.locator("[data-provider-probe-status]")).to_have_text("Provider is connected. A test request worked.")
        card.locator(":scope > summary").click()
    reveal_admin_menu(page)
    page.get_by_role("link", name="Page fetching").click()
    for name, label in (("firecrawl", "Firecrawl"), ("browserless", "Browserless")):
        card = page.locator(f"details:has(form[data-provider='{name}'])")
        if card.locator(":scope > summary").count() and not card.evaluate("(el) => el.open"):
            card.locator(":scope > summary").click()
        if name == "firecrawl":
            endpoint = card.get_by_label("Service URL")
            expect(endpoint).to_have_js_property("tagName", "SELECT")
            expect(endpoint.locator("option", has_text="http://10.9.8.7:3000")).to_have_count(1)
            expect(card.get_by_text("Choose a deployment-approved, network-isolated URL.", exact=False)).to_be_visible()
            expect(endpoint).to_have_value("http://10.9.8.7:3000")
            card.get_by_role("button", name="Save changes").click()
            expect(card.locator(".provider-save-status")).to_contain_text(__import__("re").compile("Settings saved|No settings changed"))
            version=card.get_by_label("Firecrawl API version")
            version.select_option("v1")
            card.get_by_role("button",name="Test saved connection").click()
            expect(card.locator("[data-probe-status='firecrawl']")).to_have_text("Save your changes before testing.")
            version.select_option("v2")
        card.get_by_role("button", name="Test saved connection").click()
        expect(card.locator(f"[data-probe-status='{name}']")).to_have_text(
            f"{label} is connected. Page fetching has not been tested.")
        if name == "firecrawl":
            card.get_by_role("checkbox",name="Use this provider for checks").check()
            card.get_by_role("button",name="Save changes").click()
            expect(card.locator(".provider-state")).to_have_text("Enabled")
            expect(card.get_by_role("checkbox",name="Use this provider for checks")).to_be_hidden()
            card.locator(".renderer-danger > summary").click()
            turn_off=card.get_by_role("button",name="Turn off provider")
            turn_off.click()
            page.get_by_role("dialog").get_by_role("button",name="Cancel").click()
            expect(card.locator(".provider-state")).to_have_text("Enabled")
            turn_off.click()
            page.get_by_role("dialog").get_by_role("button",name="Disable provider").click()
            expect(card.locator(".provider-state")).to_have_text("Off")
    def warning_settings(route):
        response = route.fetch()
        data = response.json()
        data["providers"]["urlscan"]["credential_conflict"] = True
        route.fulfill(status=response.status, content_type="application/json", body=json.dumps(data))
    page.route("**/api/admin/settings", warning_settings)
    page.goto(base+"/admin/settings#security-reputation")
    page.reload()
    warning = page.locator("details:has(form[data-provider='urlscan']) .provider-state")
    expect(warning).to_have_text("Check key")
    expect(warning).to_have_attribute("data-status", "warning")
    expect(warning).to_have_css("background-color", "rgb(255, 240, 189)")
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
                assert probe.call_count == (len(PROVIDERS)-1)*2, probe.call_count
                assert renderer_probe.call_count == 4, renderer_probe.call_count
                print("All provider-test controls and both local renderers verified at 390px and 1440px.")
        finally:
            server.shutdown()
