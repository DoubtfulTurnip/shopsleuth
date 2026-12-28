"""Chromium regression: an earlier answer in flight cannot strand the next check."""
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
from shopsleuth.db import connection
from shopsleuth.web import create_app


def exercise(browser, base, viewport):
    context = browser.new_context(ignore_https_errors=True,
                                  viewport={"width": viewport[0], "height": viewport[1]})
    try:
        # All network access in this browser test stays on the local fixture.
        context.route("**/*", lambda route: route.continue_()
                      if route.request.url.startswith(base + "/") else route.abort())
        context.add_cookies([{"name": "__Host-shopsleuth", "value": SID, "url": base, "secure": True}])
        page = context.new_page()
        page.goto(base)
        old_job, new_job = "synthetic-generation-old", "synthetic-generation-new"
        job_ids = iter([old_job, new_job])
        pending = {}
        state = {"open": True, "question": "notes", "completed": {}}

        page.route("**/api/jobs", lambda route: route.fulfill(status=202, json={"id": next(job_ids)}))
        page.route("**/api/jobs/" + old_job, lambda route: route.fulfill(json=(
            {"status": "done", "report": REPORT, "intake": {"open": False, "completed": {}}}
            if old_job in pending else {"status": "running", "intake": state})))
        page.route("**/api/jobs/" + new_job, lambda route: route.fulfill(json={
            "status": "running", "intake": state}))
        page.route("**/api/jobs/" + old_job + "/intake", lambda route: pending.update({old_job: route}))
        page.route("**/api/jobs/" + new_job + "/intake", lambda route: pending.update({new_job: route}))

        action = page.get_by_role("button", name="Check this link")
        field = page.get_by_role("textbox", name="Website or product URL")
        panel = page.locator("#question-intake")
        buttons = [panel.get_by_role("button", name=name, exact=True)
                   for name in ("Save answer", "Skip", "No more questions")]
        field.fill(URL)
        action.click()
        expect(panel.get_by_label("Private notes")).to_be_visible()
        panel.get_by_label("Private notes").fill("Synthetic lamp")
        buttons[0].click()
        expect(buttons[0]).to_be_disabled()
        expect(page.get_by_role("button", name="Check another link")).to_be_visible()
        assert old_job in pending
        page.get_by_role("button", name="Check another link").click()
        field.fill(URL + "-second")
        action.click()
        expect(panel.get_by_label("Private notes")).to_be_visible()
        for button in buttons:
            expect(button).to_be_enabled(timeout=1000)

        # Keep the new answer pending when the late response from the old job
        # arrives. It must not change the new controls or completed state.
        buttons[1].click()
        expect(buttons[0]).to_be_disabled()
        assert new_job in pending
        with page.expect_response("**/api/jobs/" + old_job + "/intake"):
            pending[old_job].fulfill(json={"intake": {"open": True, "question": "notes",
                                                      "completed": {"notes": "answer"}}})
        for button in buttons:
            expect(button).to_be_disabled()
        expect(panel.get_by_label("Private notes")).to_be_visible()
        with page.expect_response("**/api/jobs/" + new_job + "/intake"):
            pending[new_job].fulfill(json={"intake": {"open": True, "question": "source",
                                                      "completed": {"notes": "skip"}}})
        expect(panel.get_by_role("group",name="Choose where you saw it")).to_be_visible()
        for button in buttons:
            expect(button).to_be_enabled()
    finally:
        context.close()


def exercise_timing(browser, base, viewport):
    context = browser.new_context(ignore_https_errors=True,
                                  viewport={"width": viewport[0], "height": viewport[1]})
    try:
        context.route("**/*", lambda route: route.continue_()
                      if route.request.url.startswith(base + "/") else route.abort())
        context.add_cookies([{"name":"__Host-shopsleuth","value":SID,"url":base,"secure":True}])
        page=context.new_page()
        page.goto(base)
        submitted=[]
        intake_posts=[]
        stage={"open":True,"done":False}
        job_ids=iter(["synthetic-prefill","synthetic-slow","synthetic-retry","synthetic-idle"])
        def create(route):
            submitted.append(route.request.post_data_json)
            route.fulfill(status=202,json={"id":next(job_ids)})
        page.route("**/api/jobs",create)
        page.route("**/api/jobs/synthetic-prefill",lambda route: route.fulfill(json={"status":"done","report":REPORT}))
        def slow_poll(route):
            state={"open":stage["open"],"question":"notes" if stage["open"] else None,"completed":{}}
            route.fulfill(json={"status":"done","report":REPORT,"intake":state} if stage["done"] else
                               {"status":"running","phase":"research","intake":state})
        page.route("**/api/jobs/synthetic-slow",slow_poll)
        page.route("**/api/jobs/synthetic-idle",slow_poll)
        page.route("**/api/jobs/synthetic-slow/intake",lambda route:
                   (intake_posts.append(route.request.post_data_json),route.fulfill(status=409,json={"error":"closed"})))
        page.route("**/api/jobs/synthetic-retry",lambda route: route.fulfill(json={"status":"done","report":REPORT}))
        field=page.get_by_role("textbox",name="Website or product URL")
        action=page.get_by_role("button",name="Check this link")
        details=page.locator("#precheck-details")
        panel=page.locator("#question-intake")
        expect(details).not_to_have_attribute("open","")
        details.get_by_text("Add details (optional)",exact=True).click()
        expect(details.locator("#precheck-notes")).to_be_visible()
        details.locator("#precheck-source").select_option("instagram")
        details.locator("#precheck-notes").fill("Check warranty")
        assert not submitted
        field.fill(URL)
        action.click()
        expect(page.locator("#status")).to_contain_text("Report ready")
        assert submitted[0]["source"]=="instagram"
        assert submitted[0]["notes"]=="Check warranty"
        assert submitted[0]["intake"] is False
        expect(panel).to_be_hidden()
        page.get_by_role("button",name="Check another link").click()
        expect(details.locator("#precheck-notes")).to_have_value("")
        expect(details).not_to_have_attribute("open","")
        field.fill(URL+"-slow")
        action.click()
        expect(panel.get_by_label("Private notes")).to_be_visible()
        # Merely showing a question must not steal focus.
        expect(panel.locator("#question-title")).not_to_be_focused()
        # User hasn't answered yet when the worker seals its research snapshot.
        stage["open"]=False
        expect(panel.get_by_text("Optional draft",exact=True)).to_be_visible()
        editor=panel.get_by_label("Private notes")
        expect(editor).to_be_visible()
        expect(editor).to_be_enabled()
        editor.fill("Untimed answer")
        expect(panel.get_by_role("button",name="Use in another check")).to_be_disabled()
        assert len(submitted)==2 and not intake_posts
        # Report arrives without waiting on the answer and must not erase it.
        stage["done"]=True
        expect(page.locator("#status")).to_contain_text("Report ready")
        expect(editor).to_have_value("Untimed answer")
        expect(panel.get_by_role("button",name="Use in another check")).to_be_enabled()
        if os.getenv("SHOP_UI_SCREENSHOTS"):
            output=Path(os.environ["SHOP_UI_SCREENSHOTS"])
            output.mkdir(parents=True,exist_ok=True)
            page.screenshot(path=str(output/f"late-draft-ready-{viewport[0]}.png"),full_page=True,animations="disabled")
        panel.get_by_role("button",name="Use in another check").click()
        expect(details).to_have_attribute("open","")
        expect(details.locator("#precheck-notes")).to_have_value("Untimed answer")
        assert len(submitted)==2 and not intake_posts
        action.click()
        expect(page.locator("#status")).to_contain_text("Report ready")
        assert submitted[2]["notes"]=="Untimed answer"
        assert submitted[2]["intake"] is False
        assert not intake_posts

        # An empty question stays available during research, but disappears
        # when the report is ready and the user has not interacted with it.
        page.get_by_role("button",name="Check another link").click()
        stage.update(open=True,done=False)
        field.fill(URL+"-idle")
        action.click()
        expect(panel.get_by_label("Private notes")).to_be_visible()
        stage["open"]=False
        expect(panel.get_by_text("Optional draft",exact=True)).to_be_visible()
        stage["done"]=True
        expect(page.locator("#status")).to_contain_text("Report ready")
        expect(panel).to_be_hidden()
        assert len(submitted)==4 and not intake_posts
    finally:
        context.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        db_path = str(Path(temp) / "intake-race.db")
        app = create_app({"TESTING": True, "DATABASE": db_path, "APP_URL": "https://app.example",
                          "OIDC_ISSUER": "https://auth.example/", "OIDC_CLIENT_ID": "fixture",
                          "OIDC_CLIENT_SECRET": "fixture", "SECRET_KEY": "s" * 40,
                          "ALLOWED_GROUPS": ("users",), "SHOPSLEUTH_SETTINGS_KEY": Fernet.generate_key().decode()})
        with connection(db_path) as conn:
            conn.execute("INSERT INTO sessions VALUES (?,?,?)", (SID,
                         json.dumps({"owner": "fixture-user", "csrf": CSRF}), int(time.time()) + 300))
        server = make_server("127.0.0.1", 0, app, ssl_context="adhoc")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(channel="msedge")
                for viewport in ((390, 844), (1440, 900)):
                    exercise(browser, f"https://127.0.0.1:{server.server_port}", viewport)
                    exercise_timing(browser, f"https://127.0.0.1:{server.server_port}", viewport)
        finally:
            server.shutdown()
