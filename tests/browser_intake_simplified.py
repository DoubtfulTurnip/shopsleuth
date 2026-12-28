"""Local, synthetic-browser gate for the uncluttered shopper intake."""
import json
import os
import tempfile
import threading
import time
from pathlib import Path

from cryptography.fernet import Fernet
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from browser_ui import REPORT, SID, CSRF, URL
from shopsleuth import settings
from shopsleuth.db import connection
from shopsleuth.web import create_app


def exercise(browser, base, width, height, mode, output):
    context = browser.new_context(ignore_https_errors=True, viewport={"width": width, "height": height},
                                  has_touch=width < 700)
    context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/") else route.abort())
    context.add_cookies([{"name":"__Host-shopsleuth","value":SID,"url":base,"secure":True}])
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base)
    page.evaluate("(mode) => { document.documentElement.dataset.theme = mode; }", mode)
    field = page.get_by_role("textbox", name="Website or product URL")
    submit = page.get_by_role("button", name="Check this link")
    source = page.get_by_label("Where did you see it? (optional)")
    scan = page.get_by_role("checkbox", name="Send link for security scans (optional)")
    tip = page.locator("#scan-tip")
    info = page.get_by_role("button", name="About security scans")
    assert page.locator("#investigate select").count() == 1
    assert page.locator("#investigate textarea").count() == 0
    assert page.locator("#investigate input[type=checkbox]").count() == 1
    expect(scan).not_to_be_checked()
    expect(tip).to_be_hidden()
    expect(source).to_have_value("")
    expect(page.get_by_text("Public links only",exact=True)).to_have_count(0)
    for control in (submit, field, source, info, page.locator(".scan-check")):
        assert control.bounding_box()["height"] >= 44
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    # Initial URL search and all optional controls must fit, without restricting
    # subsequent natural scrolling when text or an explanation expands.
    for control in (field, submit, source, info, page.locator(".scan-check"), page.locator(".optional-during-check"), page.locator(".checker")):
        box = control.bounding_box()
        assert box["y"] >= 0 and box["y"] + box["height"] <= height, (width, height, mode, box)
    assert page.evaluate("window.scrollY === 0")
    expect(page.get_by_role("link",name="History")).to_be_visible()
    expect(page.locator("#community-title")).to_be_visible()
    page.locator("#community-title").scroll_into_view_if_needed()
    assert page.locator("#community-title").bounding_box()["y"] < height
    page.evaluate("window.scrollTo(0,0)")
    if output:
        page.screenshot(path=str(output/f"intake-{mode}-{width}x{height}.png"),full_page=False,animations="disabled")
    # Reduced effective viewport models browser zoom/keyboard space. Keep the
    # entire form reachable rather than forcing it to fit or clipping it.
    if width == 320 and mode == "dark":
        page.set_viewport_size({"width": 320, "height": 284})
        field.focus()
        for control in (submit, source, scan, info):
            page.keyboard.press("Tab")
            expect(control).to_be_focused()
            box = control.bounding_box()
            assert box["y"] >= 0 and box["y"] + box["height"] <= 284
        expect(tip).to_be_visible()
        info.press("Escape")
        expect(tip).to_be_hidden()
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
        page.set_viewport_size({"width": width, "height": height})
        field.focus()
        page.evaluate("window.scrollTo(0,0)")
    if width < 700:
        info.tap()
    else:
        info.hover()
    expect(tip).to_be_visible()
    expect(tip).to_contain_text("CheckPhish new scan")
    expect(tip).to_contain_text("urlscan.io new scan")
    expect(tip).to_contain_text("may visit and retain the exact link")
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    if output:
        page.screenshot(path=str(output/f"scan-tip-{mode}-{width}.png"),full_page=True,animations="disabled")
    info.focus()
    expect(tip).to_be_visible()
    info.press("Escape")
    expect(tip).to_be_hidden()

    payloads = []
    states = iter(("consent-example", "plain-example"))
    def post(route):
        payloads.append(route.request.post_data_json)
        route.fulfill(status=202,json={"id":next(states)})
    page.route("**/api/jobs",post)
    page.route("**/api/jobs/consent-example",lambda route:route.fulfill(json={"status":"done","report":REPORT}))
    page.route("**/api/jobs/plain-example",lambda route:route.fulfill(json={"status":"done","report":REPORT}))
    field.fill(URL)
    source.select_option("instagram")
    expect(page.locator("#source-help")).to_be_visible()
    scan.check()
    expect(page.locator("#precheck-conflict")).to_be_visible()
    submit.click()
    assert not payloads, "Conflicting consent should not submit a job"
    source.select_option("")
    expect(page.locator("#precheck-conflict")).to_be_hidden()
    submit.click()
    expect(page.locator("#status")).to_contain_text("Report ready")
    assert len(payloads) == 1 and payloads[0]["url"] == URL
    assert payloads[0]["region"] == "AUTO" and payloads[0]["intake"] is False
    assert set(payloads[0]["active_scans"]) == {"checkphish","urlscan_private"}
    expect(page.locator("#question-intake")).to_be_hidden()
    if output:
        page.screenshot(path=str(output/f"intake-result-{mode}-{width}.png"),full_page=True,animations="disabled")
    page.get_by_role("button",name="Check another link").click()
    expect(scan).not_to_be_checked()
    submit.click()
    expect(page.locator("#status")).to_contain_text("Report ready")
    assert payloads[1] == {"url": URL,"region":"AUTO","intake":True}
    assert not errors, errors
    context.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        database = str(Path(temp) / "preview.db")
        key=Fernet.generate_key().decode()
        app=create_app({"TESTING":True,"DATABASE":database,"APP_URL":"https://app.example",
                        "OIDC_ISSUER":"https://auth.example/","OIDC_CLIENT_ID":"fixture",
                        "OIDC_CLIENT_SECRET":"fixture","SECRET_KEY":"s"*40,
                        "ALLOWED_GROUPS":("users",),"SHOPSLEUTH_SETTINGS_KEY":key})
        with connection(database) as db:
            db.execute("INSERT INTO sessions VALUES (?,?,?)",(SID,json.dumps(
                {"owner":"fixture-user","csrf":CSRF}),int(time.time())+300))
        settings.save_settings(database,key,{"revision":0,"providers":{
            "checkphish":{"secret":"fixture-key","daily_limit":2,"enabled":True},
            "urlscan":{"secret":"fixture-other","enabled":True},
            "urlscan_private":{"enabled":True,"daily_limit":2}}})
        server=make_server("127.0.0.1",0,app,ssl_context="adhoc")
        threading.Thread(target=server.serve_forever,daemon=True).start()
        output=Path(os.environ["SHOP_UI_SCREENSHOTS"]) if os.getenv("SHOP_UI_SCREENSHOTS") else None
        if output:
            output.mkdir(parents=True,exist_ok=True)
        try:
            with sync_playwright() as p:
                browser=p.chromium.launch(channel="msedge")
                for width,height in ((320,568),(360,640),(390,844),(1366,768),(1440,900)):
                    for mode in ("dark","light"):
                        exercise(browser,f"https://127.0.0.1:{server.server_port}",width,height,mode,output)
        finally:
            server.shutdown()
    print("Simplified intake: scan consent, tooltip, mobile and desktop light/dark passed")
