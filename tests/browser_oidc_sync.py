"""Real Chromium fixture for same-session OIDC refresh, group sync and local images."""
import base64
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from cryptography.fernet import Fernet
from flask import redirect
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shopsleuth.db import connection
from shopsleuth.web import create_app
from test_oidc_sync import PNG, ISSUER, MOCK_AUTH, MOCK_TOKEN

SID = "r" * 43
OWNER = json.dumps([ISSUER, "synthetic-admin"])
CSRF = "fixture-csrf"
GROUPS = ["shoppers", "admins"]


def exercise(browser, base, database, width):
    GROUPS[:] = ["shoppers", "admins"]
    with connection(database) as db:
        db.execute("INSERT OR REPLACE INTO sessions VALUES (?, ?, ?)",
                   (SID, json.dumps({"owner": OWNER, "csrf": CSRF, "admin_group": "admins", "admin_until": 0}), int(time.time())+600))
        db.execute("DELETE FROM login_icon")
    context = browser.new_context(ignore_https_errors=True, viewport={"width": width, "height": 844})
    context.add_cookies([{"name":"__Host-shopsleuth","value":SID,"url":base,"secure":True}])
    page=context.new_page()
    page.goto(base)
    page.locator("#account-menu summary").click()
    page.get_by_role("link",name="Admin settings",exact=True).click()
    expect(page.get_by_role("heading",name="Admin settings",exact=True)).to_be_visible()
    assert context.cookies()[0]["value"] == SID
    page.goto(base+"/profile")
    page.get_by_role("link",name="Refresh account from sign-in provider").click()
    expect(page.get_by_role("status").filter(has_text="Account and group membership refreshed.")).to_be_visible()
    page.goto(base+"/admin/identity")
    expect(page.locator("#oidc-panel")).to_be_visible()
    expect(page.locator("#login-icon-form")).to_have_count(0)
    expect(page.locator("#login-button-text")).to_have_count(0)
    expect(page.locator("#identity-login-label")).to_have_count(0)
    page.goto(base+"/admin/identity#login-appearance")
    expect(page).to_have_url(base+"/admin/settings#appearance-title")
    expect(page.get_by_role("heading",name="Sign-in button",exact=True)).to_be_visible()
    expect(page.locator("#login-icon-form")).to_be_visible()
    label=page.locator("#login-button-text")
    expect(label).to_be_enabled()
    label.focus()
    page.keyboard.press("Tab")
    expect(page.get_by_role("button",name="Save label",exact=True)).to_be_focused()
    assert page.get_by_role("button",name="Save label",exact=True).bounding_box()["height"] >= 44
    label.fill("Synthetic login label")
    page.get_by_role("button",name="Save label",exact=True).click()
    expect(page.locator("#appearance-status")).to_have_text("Saved.")
    expect(page.locator("#login-label-preview")).to_have_text("Synthetic login label")
    page.get_by_role("button",name="Restore default label",exact=True).click()
    page.get_by_role("dialog").get_by_role("button",name="Cancel").click()
    expect(page.locator("#login-label-preview")).to_have_text("Synthetic login label")
    page.get_by_role("button",name="Restore default label",exact=True).click()
    page.get_by_role("dialog").get_by_role("button",name="Restore default").click()
    expect(page.locator("#appearance-status")).to_have_text("Default restored.")
    expect(page.locator("#login-label-preview")).not_to_have_text("Synthetic login label")
    page.locator("#login-icon-file").set_input_files({"name":"synthetic.png","mimeType":"image/png","buffer":base64.b64decode(PNG)})
    page.get_by_role("button",name="Save icon",exact=True).click()
    expect(page.locator("#login-icon-status")).to_have_text("Icon saved.")
    expect(page.locator("#login-icon-preview")).to_be_visible()
    # Replacement and removal keep their secondary confirmation; cancellation changes nothing.
    page.locator("#login-icon-file").set_input_files({"name":"synthetic.png","mimeType":"image/png","buffer":base64.b64decode(PNG)})
    page.get_by_role("button",name="Save icon",exact=True).click()
    expect(page.get_by_role("dialog")).to_be_visible()
    page.get_by_role("dialog").get_by_role("button",name="Cancel").click()
    expect(page.locator("#login-icon-preview")).to_be_visible()
    page.get_by_role("button",name="Remove icon",exact=True).click()
    page.get_by_role("dialog").get_by_role("button",name="Cancel").click()
    expect(page.locator("#login-icon-preview")).to_be_visible()
    screenshot_dir=os.getenv("SHOPSLEUTH_APPEARANCE_SCREENSHOTS")
    if screenshot_dir:
        output=Path(screenshot_dir)
        output.mkdir(parents=True,exist_ok=True)
        for mode in ("dark","light"):
            page.evaluate("(mode) => {if(mode==='light') document.documentElement.dataset.theme=mode;else delete document.documentElement.dataset.theme}",mode)
            assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
            page.screenshot(path=output/f"appearance-{width}-{mode}.png",full_page=True,animations="disabled")
    # Verify both server-owned fields remain individually locked.
    from shopsleuth.identity_media import ICON_ENV
    with patch.dict(os.environ,{"SHOPSLEUTH_LOGIN_BUTTON_TEXT":"Env sign-in",ICON_ENV:"missing-fixture.png"}):
        page.reload()
        expect(page.locator("#login-button-text")).to_be_disabled()
        expect(page.locator("#login-label-source")).to_contain_text("SHOPSLEUTH_LOGIN_BUTTON_TEXT")
        expect(page.locator("#login-icon-file")).to_be_disabled()
        expect(page.locator("#login-icon-source")).to_contain_text(ICON_ENV)
        expect(page.get_by_role("button",name="Remove icon",exact=True)).to_be_disabled()
        expect(page.get_by_role("button",name="Save icon",exact=True)).to_be_disabled()
        expect(page.locator("#login-icon-preview")).to_be_hidden()
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
        if screenshot_dir:
            page.screenshot(path=output/f"appearance-{width}-locked.png",full_page=True,animations="disabled")
    page.reload()
    expect(page.locator("#login-icon-preview")).to_be_visible()
    page.get_by_role("button",name="Remove icon",exact=True).click()
    page.get_by_role("dialog").get_by_role("button",name="Remove icon",exact=True).click()
    expect(page.locator("#login-icon-status")).to_have_text("Icon removed.")
    expect(page.locator("#login-icon-preview")).to_be_hidden()
    page.locator("#login-icon-file").set_input_files({"name":"synthetic.png","mimeType":"image/png","buffer":base64.b64decode(PNG)})
    page.get_by_role("button",name="Save icon",exact=True).click()
    expect(page.locator("#login-icon-status")).to_have_text("Icon saved.")
    page.goto(base+"/profile")
    expect(page.get_by_role("img",name="Your profile picture")).to_be_visible()
    GROUPS[:] = ["shoppers"]
    page.get_by_role("link",name="Refresh account from sign-in provider").click()
    expect(page.get_by_role("status").filter(has_text="Account and group membership refreshed.")).to_be_visible()
    assert page.request.get(base+"/api/admin/settings").status == 403
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    context.close()
    visitor=browser.new_context(ignore_https_errors=True,viewport={"width":width,"height":844})
    page=visitor.new_page()
    page.goto(base)
    expect(page.locator(".login-icon")).to_be_visible()
    assert page.locator(".login-icon").evaluate("image => image.naturalWidth > 0")
    assert page.request.get(base+"/api/account/avatar").status == 401
    visitor.close()


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        database=str(Path(tmp)/"fixture.db")
        app=create_app({"TESTING":True,"DATABASE":database,"APP_URL":"https://shop.example","OIDC_ISSUER":ISSUER,
                        "OIDC_CLIENT_ID":"test","OIDC_CLIENT_SECRET":"fixture","SECRET_KEY":"x"*40,
                        "OIDC_ADMIN_GROUPS":("admins",),"ALLOWED_GROUPS":("shoppers",),
                        "SHOPSLEUTH_SETTINGS_KEY":Fernet.generate_key().decode()})
        server=make_server("127.0.0.1",0,app,ssl_context="adhoc")
        threading.Thread(target=server.serve_forever,daemon=True).start()
        def authorise(client, callback, **kwargs):
            return redirect("/oauth/callback?"+urlencode({"state":kwargs["state"]}))
        def token():
            return {"userinfo":{"iss":ISSUER,"sub":"synthetic-admin","groups":GROUPS.copy(),"picture":"data:image/png;base64,"+PNG}}
        try:
            with patch(MOCK_AUTH,autospec=True,side_effect=authorise),patch(MOCK_TOKEN,side_effect=token),sync_playwright() as p:
                browser=p.chromium.launch(channel="msedge")
                for width in (320,390,1440):
                    exercise(browser,f"https://127.0.0.1:{server.server_port}",database,width)
                print("OIDC refresh and avatar/branding browser checks passed at 320px, 390px and 1440px.")
                browser.close()
        finally:
            server.shutdown()
