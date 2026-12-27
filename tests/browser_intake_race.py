"""Chromium regression: an earlier answer in flight cannot strand the next check."""
import json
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
        state = {"open": True, "question": "product_name", "completed": {}}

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
        expect(panel.get_by_label("Public product name")).to_be_visible()
        panel.get_by_label("Public product name").fill("Synthetic lamp")
        buttons[0].click()
        expect(buttons[0]).to_be_disabled()
        expect(page.get_by_role("button", name="Check another link")).to_be_visible()
        assert old_job in pending
        page.get_by_role("button", name="Check another link").click()
        field.fill(URL + "-second")
        action.click()
        expect(panel.get_by_label("Public product name")).to_be_visible()
        for button in buttons:
            expect(button).to_be_enabled(timeout=1000)

        # Keep the new answer pending when the late response from the old job
        # arrives. It must not change the new controls or completed state.
        buttons[1].click()
        expect(buttons[0]).to_be_disabled()
        assert new_job in pending
        with page.expect_response("**/api/jobs/" + old_job + "/intake"):
            pending[old_job].fulfill(json={"intake": {"open": True, "question": "notes",
                                                      "completed": {"product_name": "answer"}}})
        for button in buttons:
            expect(button).to_be_disabled()
        expect(panel.get_by_label("Public product name")).to_be_visible()
        with page.expect_response("**/api/jobs/" + new_job + "/intake"):
            pending[new_job].fulfill(json={"intake": {"open": True, "question": "product_model",
                                                      "completed": {"product_name": "skip"}}})
        expect(panel.get_by_label("Public model or SKU")).to_be_visible()
        for button in buttons:
            expect(button).to_be_enabled()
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
        finally:
            server.shutdown()
