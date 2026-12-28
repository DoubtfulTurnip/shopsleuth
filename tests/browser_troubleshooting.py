"""Synthetic browser test of the actual admin diagnostics view; no provider calls."""
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from cryptography.fernet import Fernet
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shopsleuth.db import connection, record_fetch
from shopsleuth.web import create_app


def run():
    with tempfile.TemporaryDirectory() as temp:
        path = str(Path(temp) / 'fixture.db')
        app = create_app({'TESTING': True, 'DATABASE': path, 'APP_URL': 'https://app.example',
                          'OIDC_ISSUER': 'https://auth.example/application/o/shop/',
                          'OIDC_CLIENT_ID': 'fixture', 'OIDC_CLIENT_SECRET': 'fixture',
                          'SECRET_KEY': 's'*40, 'ALLOWED_GROUPS': None,
                          'OIDC_ALLOWED_MEMBER_GROUPS': ('users',), 'OIDC_ADMIN_GROUPS': ('admins',),
                          'SHOPSLEUTH_SETTINGS_KEY': Fernet.generate_key().decode()})
        sid = 's'*43
        with connection(path) as db:
            db.execute('INSERT INTO sessions VALUES (?, ?, ?)', (sid, json.dumps({'owner':'fixture-user','csrf':'fixture','admin_group':'admins'}), int(time.time())+300))
        for tier, outcome in [('direct','rate_limit'), ('overall','no_product'), ('firecrawl_probe','network'), ('ai','timeout'), ('browserless_cloud_probe','auth')]:
            record_fetch(path, tier, outcome)
        server = make_server('127.0.0.1', 0, app, ssl_context='adhoc')
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f'https://127.0.0.1:{server.server_port}'
        output = Path(os.getenv('SHOP_UI_SCREENSHOTS', temp)); output.mkdir(parents=True, exist_ok=True)
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(channel='msedge')
                for width, height in [(320,844),(390,844),(1440,900)]:
                    context = browser.new_context(ignore_https_errors=True, viewport={'width':width,'height':height})
                    context.add_cookies([{'name':'__Host-shopsleuth','value':sid,'url':base,'secure':True,'httpOnly':True}])
                    page=context.new_page(); failed=[]; page.on('pageerror', lambda error: failed.append(str(error)))
                    page.goto(base+'/admin/settings#fetch-health')
                    metrics=page.locator('#fetch-metrics'); overview=metrics.locator('.diagnostic-overview')
                    expect(overview).to_contain_text('Direct page reads')
                    expect(overview).to_contain_text('Request limit reached')
                    expect(overview).to_contain_text('Why it matters:')
                    expect(overview).to_contain_text('Respect the limit. Use independent evidence and try later')
                    expect(overview).to_contain_text('Timed out')
                    expect(overview).not_to_contain_text('Page read; no product found')
                    expect(metrics).to_contain_text('No recent applicable work recorded')
                    expect(metrics).to_contain_text("Connection test couldn't connect")
                    expect(metrics).to_contain_text('Last manual test')
                    expect(metrics).to_contain_text('Access rejected')
                    expect(metrics).to_contain_text('Last actual outcome')
                    expect(metrics).to_contain_text('Page read; no product found')
                    expect(page.locator('#fetch-status')).to_contain_text('No provider tests were run.')
                    assert page.evaluate('document.documentElement.scrollWidth === window.innerWidth'), width
                    assert page.locator('#refresh-fetch').bounding_box()['height'] >= 44
                    summary=metrics.get_by_text('Request limit reached · 1',exact=True)
                    assert summary.bounding_box()['height'] >= 44
                    summary.focus(); page.keyboard.press('Enter')
                    assert summary.evaluate('(el) => el.parentElement.open')
                    page.keyboard.press('Enter')
                    assert not summary.evaluate('(el) => el.parentElement.open')
                    assert not failed, failed
                    page.screenshot(path=str(output / f'troubleshooting-{width}.png'), full_page=True, animations='disabled')
                    page.evaluate("document.documentElement.dataset.theme='light'")
                    assert page.evaluate('document.documentElement.scrollWidth === window.innerWidth'), width
                    page.screenshot(path=str(output / f'troubleshooting-light-{width}.png'), full_page=True, animations='disabled')
                    context.close()
                browser.close()
        finally: server.shutdown()
    print('Troubleshooting: 320/390/1440 synthetic fixture passed')

if __name__ == '__main__': run()
