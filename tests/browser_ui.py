"""Optional Chromium smoke test: pip install playwright; python tests/browser_ui.py."""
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
from shopsleuth.db import connection, worker_checkin
from shopsleuth.identity import observe
from shopsleuth.web import create_app

SID = "s" * 43
CSRF = "ui-test-token"
MEMBER_SID = "m" * 43
URL = "https://shop.example.com/products/desk-lamp"
REPORT = {"recommendation": "Insufficient information", "confidence": "Moderate",
          "summary": "Published reviews give some insight, but do not guarantee safe shopping.", "ai_explanation": None,
          "evidence": [{"source": "Independent search reference",
                       "url": "https://example.com/" + "long-content" * 18,
                       "facts": ["Search result only. Stock unverified."], "id": "E1",
                       "checked": "2026-12-21T00:00:00Z"}],
          "limitations": ["The retailer rate limited this request (HTTP 429)."]}

# Synthetic report through the same signed-in submission/polling entry point.
REPORT["shopping"]={
    "website":{"score":80,"label":"Mostly positive","confidence":"Moderate","sources":2,
               "detail":"Published ratings, not a safety guarantee.","safety":"No known threat reported by the source checked"},
    "product":{"score":None,"label":"Not rated","confidence":"Low","sources":0,
               "detail":"Not enough independent reviews.","listing":{"name":"Example desk lamp","currency":"NZD","price":"69.99","stock":"InStock"}},
    "offers":[{"url":"https://alternative.example/desk-lamp","retailer":"alternative.example","currency":"NZD","price":"49.99","saving":"20.00","note":"Listed item price only. Verify shipping."}],
    "possible_matches":[{"url":"https://maker.example/desk-lamp","retailer":"maker.example","reason":"Model identifier only; not verified identical."}],
    "reviews":[{"kind":"website","url":"https://reviews.example/shop","source_host":"reviews.example","rating":4.0,"count":100},{"kind":"website","url":"https://feedback.example/shop","source_host":"feedback.example","rating":4.0,"count":75}],
    "region":"NZ","region_name":"New Zealand",
    "listings":[{"url":"https://alternative.example/desk-lamp","retailer":"alternative.example","region":"local","seller_country":"New Zealand",
                 "currency":"NZD","price":"49.99","listed_saving":"20.00","stock":"InStock","delivery_listed":True,"note":"Listed item price only. Verify shipping."},
                {"url":"https://world.example/desk-lamp","retailer":"world.example","region":"worldwide","seller_country":"United States",
                 "currency":"USD","price":"29.99","listed_saving":None,"stock":"InStock","delivery_listed":False,"note":"Listed item price only."}],
    "coverage":{"website_read":True,"product_identified":True,"threat_check":True,"reputation_sources":2,"product_review_sources":0},
    "advice":"Check the actual seller and returns before paying."
}



def reveal_admin_menu(page):
    menu = page.locator(".admin-menu")
    if not menu.evaluate("(el) => el.open"):
        menu.locator("summary").click()
    expect(menu.locator("nav")).to_be_visible()


def exercise(browser, base, width, height, output, database):
    context = browser.new_context(ignore_https_errors=True, viewport={"width": width, "height": height})
    page = context.new_page()
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.goto(base)
    expect(page.get_by_role("link", name="Sign in with Authentik")).to_be_visible()
    expect(page.locator("#sample-title")).to_be_visible()
    expect(page.get_by_role("link", name="Feedback", exact=True)).to_have_count(0)
    if width >= 912:
        expect(page.locator(".landing-editorial")).to_be_visible()
        assert page.locator(".investigation-art").evaluate("svg => svg.getBoundingClientRect().width > 0")
        expect(page.locator(".illustration-caption")).to_contain_text("RETAILER")
    else:
        expect(page.locator(".landing-editorial")).to_be_hidden()
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    def contrast():
        ratios = page.evaluate("""() => {
            const styles = getComputedStyle(document.documentElement);
            const rgb = name => styles.getPropertyValue(name).trim().slice(1).match(/../g).map(v => parseInt(v, 16) / 255);
            const lum = name => rgb(name).map(v => v <= .04045 ? v/12.92 : ((v + .055)/1.055)**2.4)
                .reduce((sum, v, i) => sum + v * [.2126,.7152,.0722][i],0);
            const pairs = [['--ink','--canvas'],['--muted','--canvas'],['--ink','--surface'],
              ['--muted','--surface'],['--muted','--panel'],['--muted','--field'],['--link','--panel'],
              ['--action-ink','--action'],['--action-ink','--action-hover'],['--failure-dot','--failure'],
              ['--field-border','--field',3],['--focus','--canvas',3],['--focus','--surface',3],
              ['--action','--surface']];
            for (const role of ['--companion','--detail']) {
              for (const surface of ['--canvas','--surface','--panel','--field','--state','--failure'])
                pairs.push([role,surface]);
            }
            return pairs.map(([a,b,min]) => [a,b,(Math.max(lum(a),lum(b))+.05)/(Math.min(lum(a),lum(b))+.05),min || 4.5]);
        }""")
        assert all(ratio >= minimum for _, _, ratio, minimum in ratios), ratios
    contrast()
    if output:
        page.screenshot(path=str(output / f"signedout-{width}.png"), full_page=True, animations="disabled")
    def scheme():
        return page.evaluate("getComputedStyle(document.documentElement).colorScheme")
    def open_appearance():
        picker = page.locator("#appearance-picker")
        if picker.get_attribute("open") is None:
            picker.locator("summary").click()
        return picker

    def set_mode(mode):
        open_appearance().get_by_label("Colour mode").select_option(mode)

    def set_accent(accent):
        open_appearance().get_by_label("Colour palette").select_option(accent)

    def accent_value():
        return page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--action').trim()")

    assert scheme() == "dark", "Dark mode must be the default"
    # Motion preferences must remove animation and transition durations.
    page.emulate_media(reduced_motion="reduce")
    assert page.locator(".checker").evaluate("el => getComputedStyle(el).animationDuration === '0s'")
    assert page.get_by_role("link", name="Sign in with Authentik").evaluate("el => getComputedStyle(el).transitionDuration === '0s'")
    page.emulate_media(reduced_motion="no-preference")
    accent_values = {"dark": set(), "light": set()}
    canvas_values = {"dark": set(), "light": set()}
    status_values = {"dark": set(), "light": set()}
    for mode in ("dark", "light"):
        set_mode(mode)
        assert scheme() == mode
        for accent in ("sage", "blue", "amber", "evergreen", "plum"):
            set_accent(accent)
            accent_values[mode].add(accent_value())
            canvas_values[mode].add(page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--canvas').trim()"))
            status_values[mode].add(tuple(page.evaluate("""() => {
              const root = getComputedStyle(document.documentElement);
              return ['--positive-dot','--waiting-dot','--failure-dot'].map(name => root.getPropertyValue(name).trim());
            }""")))
            # The preview must actually display the three distinct semantic
            # roles, not just three shades of one primary accent.
            assert page.evaluate("""() => {
              const root = getComputedStyle(document.documentElement);
              const roles = ['--action','--companion','--detail'].map(name => root.getPropertyValue(name).trim());
              const link = root.getPropertyValue('--link').trim();
              const rgb = hex => 'rgb(' + hex.slice(1).match(/../g).map(n => parseInt(n,16)).join(', ') + ')';
              return new Set(roles).size === 3 && link === roles[1] &&
                getComputedStyle(document.querySelector('.brand-mark-surface')).fill === rgb(roles[0]) &&
                [...document.querySelectorAll('.palette-preview span')].every((swatch,i) =>
                  getComputedStyle(swatch).backgroundColor === rgb(roles[i]));
            }""")
            if width >= 912:
                colours = page.locator(".investigation-art").evaluate("""svg => ['.art-retailer','.art-product','.art-lens']
                    .map(selector => getComputedStyle(svg.querySelector(selector)).stroke)""")
                assert len(set(colours)) == 3, colours
            if output:
                page.screenshot(path=str(output / f"palette-{accent}-{mode}-{width}.png"), full_page=True, animations="disabled")
            contrast()
            # Popover must remain clickable above the glass illustration and filters.
            assert page.locator("#appearance-picker select").first.evaluate("""el => {
              const r = el.getBoundingClientRect();
              return el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
            }""")
            assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    assert all(len(values) == 5 for values in accent_values.values())
    assert all(len(values) == 5 for values in canvas_values.values())
    assert all(len(values) == 1 for values in status_values.values()), "Status colours must not vary with decorative palettes"
    page.reload()
    expect(open_appearance().get_by_label("Colour palette")).to_have_value("plum")
    expect(open_appearance().get_by_label("Colour mode")).to_have_value("light")
    page.keyboard.press("Escape")
    expect(page.locator("#appearance-picker")).not_to_have_attribute("open", "")
    expect(page.locator("#appearance-picker summary")).to_be_focused()
    set_accent("sage")
    set_mode("dark")
    page.keyboard.press("Escape")

    set_mode("light")
    assert scheme() == "light"
    contrast()
    page.reload()
    assert scheme() == "light"
    set_mode("dark")
    assert scheme() == "dark"
    expect(page.get_by_role("textbox", name="Website or product URL")).to_have_count(0)
    assert page.request.get(base + "/api/admin/settings").status == 401
    context.add_cookies([{"name": "__Host-shopsleuth", "value": SID, "url": base, "secure": True}])
    page.reload()
    field = page.get_by_role("textbox", name="Website or product URL")
    action = page.get_by_role("button", name="Check this link")
    expect(field).to_be_visible()
    expect(action).to_be_visible()
    account = page.locator("#account-menu")
    account.locator("summary").click()
    feedback = page.get_by_role("link", name="Feedback", exact=True)
    expect(feedback).to_be_visible()
    assert feedback.bounding_box()["height"] >= 44
    assert feedback.bounding_box()["width"] >= 44
    expect(feedback).to_have_attribute("href", "/feedback")
    assert page.get_by_role("link",name="History",exact=True).is_visible()
    page.keyboard.press("Escape")
    expect(account.locator("summary")).to_be_focused()
    expect(feedback).to_be_hidden()
    if output:
        page.screenshot(path=str(output / f"home-{width}.png"), full_page=True, animations="disabled")
    field_rect, action_rect = field.bounding_box(), action.bounding_box()
    if width < 700:
        assert action_rect["y"] > field_rect["y"]
        assert abs(action_rect["width"] - field_rect["width"]) <= 1
    else:
        assert abs(action_rect["y"] - field_rect["y"]) <= 1
    assert action_rect["height"] >= 44 and field_rect["height"] >= 44
    field.fill(URL)
    region=page.get_by_label("Shopping country")
    expect(region).to_have_value("AUTO")
    expect(region).to_be_hidden()
    assert not page.locator("#precheck-product-name").count()
    page.locator("#precheck-details summary").click()
    region.select_option("NZ")
    posted = []
    def post_job(route):
        posted.append(route.request.post_data_json)
        assert route.request.headers.get("x-csrf-token") == CSRF
        route.fulfill(status=202, json={"id": "local-preview"})
    page.route("**/api/jobs", post_job)
    states = iter([{"status": "queued"}, {"status": "running", "phase":"research"}, {"status": "done", "report": REPORT}])
    page.route("**/api/jobs/local-preview", lambda route: route.fulfill(json=next(states)))
    action.click()
    expect(page.get_by_role("status")).to_contain_text("Queued")
    expect(page.get_by_role("status")).to_contain_text("shop.example.com")
    expect(action).to_be_hidden()
    expect(field).to_be_hidden()
    assert page.locator("#investigate button[type=submit]").is_disabled()
    assert page.locator("#url").evaluate("el => el.readOnly")
    if output:
        page.screenshot(path=str(output / f"progress-{width}.png"))
    expect(page.get_by_role("status")).to_contain_text("Researching products and reviews")
    expect(page.get_by_role("status")).to_contain_text("Report ready")
    expect(page.get_by_role("link", name="View report")).to_have_attribute("href", "#headline")
    expect(page.get_by_role("heading",name="Check before you buy")).to_be_visible()
    if output:
        page.screenshot(path=str(output / f"report-ready-{width}.png"), full_page=True, animations="disabled")
    expect(page.get_by_role("heading",name="Customer experience")).to_be_visible()
    expect(page.get_by_text("4.0/5",exact=True)).to_be_visible()
    expect(page.get_by_text("Not enough reviews",exact=True)).to_be_visible()
    expect(page.get_by_role("heading",name="Price comparison")).to_be_visible()
    expect(page.get_by_role("heading", name="Lowest matching local price we found")).to_be_visible()
    expect(page.get_by_role("link", name="View listing at alternative.example")).to_be_visible()
    assert page.locator(".shopping-next").bounding_box()["y"] < page.locator(".shopping-cards").bounding_box()["y"] <= page.locator(".best-alternative").bounding_box()["y"]
    expect(page.get_by_text("Compare all alternative listings", exact=True)).to_be_hidden()
    expect(page.get_by_text("The retailer rate limited this request (HTTP 429).", exact=False).first).to_be_hidden()
    page.get_by_text("See all sources and checks",exact=True).click()
    expect(page.get_by_text("Compare all alternative listings", exact=True)).to_be_visible()
    expect(page.locator(".report-disclosure").filter(has_text="Compare all alternative listings")).not_to_have_attribute("open","")
    page.get_by_text("Compare all alternative listings",exact=True).click()
    expect(page.get_by_text("Matching product · NZD 49.99")).to_be_visible()
    expect(page.get_by_text("Listed item price lower by NZD 20.00 (not including shipping)")).to_be_visible()
    expect(page.get_by_text("Matching product · USD 29.99")).to_be_visible()
    expect(page.get_by_role("heading",name="In New Zealand")).to_be_visible()
    expect(page.get_by_role("heading",name="Other countries")).to_be_visible()
    expect(page.get_by_role("heading",name="Seller country not confirmed")).to_be_visible()
    expect(page.get_by_role("link",name="alternative.example",exact=True)).to_have_attribute("href","https://alternative.example/desk-lamp")
    expect(page.get_by_text("Possible similar or shared-model product",exact=True)).to_be_visible()
    expect(page.get_by_role("button",name="Check again with fresh sources")).to_be_visible()
    if output and width == 1440:
        page.locator("#report").screenshot(path=str(output / "research-summary.png"), animations="disabled")
    expect(page.get_by_text("The retailer rate limited this request (HTTP 429).", exact=False).first).to_be_visible()
    expect(page.get_by_text("The shop is limiting requests. This does not tell us whether it is safe.")).to_be_visible()
    expect(page.locator(".community-stats")).to_be_hidden()
    page.get_by_role("link", name="View report").click()
    expect(page.locator("#headline")).to_be_focused()
    expect(action).to_be_hidden()
    expect(page.get_by_role("button",name="Check another link")).to_be_visible()
    page.get_by_role("button",name="Change shopping country for another check").click()
    expect(page.locator("#precheck-details")).to_have_attribute("open","")
    expect(region).to_be_focused()
    expect(field).to_have_value(URL)
    expect(region).to_have_value("NZ")
    expect(action).to_be_enabled()
    assert posted == [{"url": URL, "region":"NZ", "intake":True}]
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    if output:
        page.screenshot(path=str(output / f"report-{width}.png"), full_page=True)
    # A homepage investigation must not show empty product or price cards.
    # These fields are additive and reports from earlier versions stay readable.
    merchant_report = {
        **REPORT,
        "summary": "Business information was found, but independent confirmation is limited.",
        "shopping": {**REPORT["shopping"], "mode": "merchant", "price_applicable": False,
                     "product": {**REPORT["shopping"]["product"], "applicable": False, "listing": None},
                     "merchant": {
                         "identity": {"status": "reported", "names": ["Example Retail Ltd"], "evidence_ids": ["E1"]},
                         "marketplace": {"status": "reported", "evidence_ids": ["E1"]},
                         "policies": {"status": "reported", "evidence_ids": ["E1"]},
                         "coverage": {"read_sources": 1, "independent_sources": 0, "registry_verified": False},
                         "registration": {"evidence_ids": ["E2"]}
                     }},
        "evidence": [*REPORT["evidence"], {"id":"E2","source":"UK Companies House",
            "url":"https://find-and-update.company-information.service.gov.uk/",
            "facts":["A business register record was found. This does not prove website ownership."],
            "signals":["registry_record_found"]}],
        "ai_explanation": {"summary": "Check the individual marketplace seller.", "evidence_ids": ["E1", "E99"]},
        "ai_status": "available",
        "decision": {"label": "Some useful evidence", "confidence": "Moderate", "evidence_ids": ["E1"], "detail": "Verify the seller before paying."}
    }
    page.evaluate("(report) => showReport(report, null)", merchant_report)
    expect(page.get_by_text("Shop investigation", exact=True)).to_be_visible()
    expect(page.get_by_text("Business registration record found. We could not confirm the website belongs to that business.")).to_be_hidden()
    page.get_by_text("See all sources and checks",exact=True).click()
    expect(page.get_by_text("Business registration record found. We could not confirm the website belongs to that business.")).to_be_visible()
    expect(page.get_by_role("link",name="View source E2")).to_be_visible()
    expect(page.get_by_role("heading", name="Some useful evidence")).to_be_visible()
    expect(page.get_by_role("heading", name="Customer experience")).to_be_visible()
    expect(page.get_by_role("heading", name="Product reviews")).to_have_count(0)
    expect(page.get_by_role("heading", name="Price comparison")).to_have_count(0)
    expect(page.get_by_role("heading", name="Alternative listings by country")).to_have_count(0)
    expect(page.get_by_text("Published business name: Example Retail Ltd.")).to_be_visible()
    expect(page.get_by_text("Third-party selling is reported.", exact=False)).to_be_visible()
    expect(page.get_by_role("heading",name="AI-assisted assessment")).to_be_visible()
    expect(page.get_by_text("Check the individual marketplace seller.",exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="View source E99")).to_have_count(0)
    page.get_by_role("link", name="View source E1").first.click()
    expect(page.locator("#evidence-E1")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    if output:
        page.screenshot(path=str(output / f"merchant-{width}.png"), full_page=True)
    product_report = {**REPORT, "shopping": {**REPORT["shopping"], "mode": "product",
        "price_applicable": True, "price_history": [
            {"price": "77.95", "currency": "NZD", "observed_at": 1797811200, "retailer": "shop.example.com", "kind": "listed price"}]},
        "evidence": [{**REPORT["evidence"][0], "signals": ["possible_product_recall"]}]}
    page.evaluate("(report) => showReport(report, null)", product_report)
    expect(page.get_by_role("heading", name="Your observed prices")).to_be_hidden()
    expect(page.get_by_role("heading", name="Possible product recall")).to_be_visible()
    page.get_by_text("See all sources and checks",exact=True).click()
    expect(page.get_by_role("heading", name="Your observed prices")).to_be_visible()
    expect(page.get_by_text("NZD 77.95", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="Possible product recall")).to_be_visible()
    fallback_report = {**product_report, "shopping": {**product_report["shopping"], "price_applicable": False,
        "product": {**product_report["shopping"]["product"], "listing": None, "hint": {"name": "Desk lamp", "brand": "Example", "mpn": "L1"}}}}
    page.evaluate("(report) => showReport(report, null)", fallback_report)
    expect(page.get_by_role("heading", name="Product details you supplied")).to_be_hidden()
    page.get_by_text("See all sources and checks",exact=True).click()
    expect(page.get_by_role("heading", name="Product details you supplied")).to_be_visible()
    expect(page.get_by_text("These details are a research lead", exact=False)).to_be_visible()
    expect(page.get_by_role("heading", name="Price comparison")).to_have_count(0)
    page.get_by_text("See all possible product references",exact=True).click()
    expect(page.get_by_role("heading", name="Possible product references by country")).to_be_visible()
    expect(page.get_by_text("Listed item price lower by NZD 20.00 (not including shipping)")).to_have_count(0)
    unavailable = {**REPORT, "decision":{"label":"More verification needed","confidence":"Low"},
        "summary":"We could not open the shop page or find enough independent information to rate it.",
        "ai_status":"unavailable","shopping":{**REPORT["shopping"],"mode":"product",
        "website":{"score":None,"label":"Not rated","detail":"No published shop ratings found.","sources":0,"confidence":"Low"},
        "product":{"score":None,"label":"Not rated","detail":"The product could not be confirmed.","sources":0,"confidence":"Low"},
        "price_applicable":False,"offers":[],"listings":[],"possible_matches":[],"reviews":[],"coverage":{},
        "merchant":{"identity":{"status":"unknown"},"registration":{"status":"not_enabled"}}}}
    page.evaluate("(report) => showReport(report, null)", unavailable)
    expect(page.get_by_role("heading",name="More verification needed")).to_be_visible()
    expect(page.get_by_text("Limited evidence",exact=True)).to_be_visible()
    expect(page.get_by_text("AI analysis was unavailable.",exact=False)).to_be_hidden()
    expect(page.locator(".decision-summary")).to_contain_text("We could not open the shop page")
    expect(page.get_by_role("heading",name="What should I do?")).to_be_visible()
    expect(page.get_by_role("heading",name="Price comparison")).to_have_count(0)
    expect(page.get_by_text("Compare all alternative listings",exact=True)).to_have_count(0)
    expect(page.get_by_text("Business register checks are not enabled.")).to_be_hidden()
    if output:
        page.locator("#report").screenshot(path=str(output / f"limited-evidence-{width}.png"), animations="disabled")
    page.set_viewport_size({"width":320,"height":844})
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    expect(page.get_by_role("heading",name="More verification needed")).to_be_visible()
    expect(page.get_by_role("heading",name="What should I do?")).to_be_visible()
    expect(page.get_by_text("See all sources and checks",exact=True)).to_be_visible()
    if output:
        page.locator("#report").screenshot(path=str(output / "limited-evidence-320.png"), animations="disabled")
    page.set_viewport_size({"width":width,"height":height})
    page.get_by_text("See all sources and checks",exact=True).click()
    expect(page.get_by_text("Business register checks are not enabled.")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    if not page.locator("#precheck-details").evaluate("el => el.open"):
        page.locator("#precheck-details summary").click()
    region.select_option("AUTO")
    page.unroute("**/api/jobs", post_job)
    page.unroute("**/api/jobs/local-preview")
    def post_auto(route):
        assert route.request.post_data_json == {"url": URL, "region":"AUTO", "intake":True}
        route.fulfill(status=202, json={"id": "local-auto"})
    page.route("**/api/jobs", post_auto)
    auto_report = {**REPORT, "shopping": {**REPORT["shopping"], "region_source":"currency_domain"}}
    page.route("**/api/jobs/local-auto", lambda route: route.fulfill(json={"status": "done", "report": auto_report}))
    action.click()
    page.get_by_text("See all sources and checks",exact=True).click()
    page.get_by_text("Compare all alternative listings",exact=True).click()
    expect(page.get_by_text("Shopping country estimated from the listed currency and website: New Zealand.")).to_be_visible()
    page.get_by_role("button",name="Check another link").click()
    if not page.locator("#precheck-details").evaluate("el => el.open"):
        page.locator("#precheck-details summary").click()
    region.select_option("WORLD")
    page.unroute("**/api/jobs", post_auto)
    def post_worldwide(route):
        assert route.request.post_data_json == {"url": URL, "region":"WORLD", "intake":True}
        route.fulfill(status=401)
    page.route("**/api/jobs", post_worldwide)
    action.click()
    expect(page.get_by_role("status")).to_contain_text("Your session expired")
    expect(field).to_have_value(URL)
    expect(action).to_be_enabled()
    # New account, feedback and statistics routes use the real session and SQLite fixtures.
    expect(page.get_by_role("heading", name="Community statistics")).to_be_visible()
    expect(page.get_by_text("Optional details", exact=True)).to_have_count(0)
    expect(page.get_by_role("group", name="Is the item sensitive?")).to_have_count(0)
    expect(page.locator("#question-intake")).to_be_hidden()
    page.unroute("**/api/jobs")
    question_job = "synthetic-intake-preview-1"
    question_state = {"open":True, "question":"source", "completed":{}}
    selected = []
    done = False
    def intake_job(route):
        assert route.request.post_data_json == {"url":URL,"region":"WORLD","intake":True}
        route.fulfill(status=202,json={"id":question_job})
    def intake_poll(route):
        route.fulfill(json={"status":"done","report":REPORT,"intake":question_state,
                           "context":{"source":"Instagram","notes":""}} if done else
                      {"status":"running","intake":question_state,"target":{"url":URL,"region":"WORLD"}})
    def intake_submit(route):
        nonlocal done
        payload = route.request.post_data_json
        selected.append(payload)
        if payload["field"] == "source":
            question_state.update(question="notes", completed={"source":"answer"})
            route.fulfill(json={"intake":question_state})
        else:
            question_state.update(open=False, question=None)
            done=True
            route.fulfill(status=409,json={"error":"Questions have closed. This answer was not used."})
    page.route("**/api/jobs",intake_job)
    page.route("**/api/jobs/"+question_job,intake_poll)
    page.route("**/api/jobs/"+question_job+"/intake",intake_submit)
    action.click()
    panel=page.locator("#question-intake")
    expect(panel.get_by_role("heading",name="Where did you discover it?")).to_be_visible()
    assert panel.get_by_role("heading").evaluate("el => {const r=el.getBoundingClientRect();return r.top>=0 && r.bottom<=innerHeight}")
    source_group=panel.get_by_role("group",name="Choose where you saw it")
    instagram=source_group.get_by_role("radio",name="Instagram")
    assert instagram.locator("..").bounding_box()["height"] >= 44
    instagram.locator("..").click()
    expect(instagram).to_be_checked()
    instagram.press("ArrowRight")
    expect(source_group.get_by_role("radio",name="Facebook")).to_be_checked()
    instagram.locator("..").click()
    set_mode("light")
    assert scheme() == "light"
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    expect(instagram).to_be_checked()
    set_mode("dark")
    panel.get_by_role("button",name="Save answer").click()
    expect(panel.get_by_role("heading",name="Anything you'd like to remember?")).to_be_visible()
    expect(panel.get_by_role("heading")).to_be_focused()
    # Reload while the job is running. Only opaque ID persisted; the same
    # server question resumes and no additional job is created.
    page.reload()
    expect(panel.get_by_role("heading",name="Anything you'd like to remember?")).to_be_visible()
    expect(page.locator("#url")).to_have_value(URL)
    page.emulate_media(reduced_motion="reduce")
    expect(panel.get_by_role("heading",name="Anything you'd like to remember?")).to_be_visible()
    assert panel.get_by_role("heading").evaluate("el => getComputedStyle(el).animationName === 'none'")
    page.emulate_media(reduced_motion="no-preference")
    panel.get_by_label("Private notes").fill("Unsaved synthetic note")
    if output:
        page.screenshot(path=str(output / f"optional-{width}.png"), full_page=True, animations="disabled")
    panel.get_by_role("button",name="Save answer").click()
    expect(panel.get_by_label("Your unsaved answer (not used)")).to_have_value("Unsaved synthetic note")
    expect(page.locator("#status")).to_contain_text("Report ready")
    expect(page.get_by_text("Seen on: Instagram")).to_be_hidden()
    page.get_by_text("See all sources and checks",exact=True).click()
    expect(page.get_by_text("Seen on: Instagram")).to_be_visible()
    assert selected[0] == {"action":"answer","field":"source","value":"instagram"}
    assert selected[1]["value"] == "Unsaved synthetic note"
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    panel.get_by_role("button",name="Dismiss").click()
    expect(panel).to_be_hidden()
    page.unroute("**/api/jobs",intake_job)
    page.unroute("**/api/jobs/"+question_job,intake_poll)
    page.unroute("**/api/jobs/"+question_job+"/intake",intake_submit)
    page.locator("#account-menu summary").click()
    page.get_by_role("link", name="Profile").click()
    expect(page.get_by_role("heading", name="Your profile")).to_be_visible()
    preference = page.get_by_role("checkbox", name="Include my activity in community statistics")
    expect(preference).to_be_checked()
    preference.uncheck()
    page.get_by_role("button", name="Save preference").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="Cancel")).to_be_focused()
    dialog.get_by_role("button", name="Cancel").click()
    expect(preference).to_be_checked()
    preference.uncheck()
    page.get_by_role("button", name="Save preference").click()
    dialog.get_by_role("button", name="Remove contributions").click()
    expect(page.locator("#statistics-status")).to_have_text("Preference saved.")
    page.reload()
    expect(preference).not_to_be_checked()
    preference.check()
    page.get_by_role("button", name="Save preference").click()
    expect(page.locator("#statistics-status")).to_have_text("Preference saved.")
    page.locator(".advanced-profile > summary").click()
    expect(page.get_by_role("heading", name="Your API keys")).to_be_visible()
    page.locator(".profile-provider > summary").filter(has_text="Brave Search").click()
    expect(page.get_by_role("heading", name="Brave Search")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    page.get_by_role("link", name="Feedback", exact=True).click()
    expect(page.get_by_role("heading", name="Feedback", exact=True)).to_be_visible()
    if output:
        page.screenshot(path=str(output / f"feedback-{width}.png"), full_page=True, animations="disabled")
    page.get_by_label("Short title").fill("Synthetic feedback " + str(width))
    page.get_by_label("What happened, or what would help?").fill("Fixture only.")
    page.get_by_role("button", name="Send feedback").click()
    expect(page.get_by_role("heading", name="Synthetic feedback " + str(width))).to_be_visible()
    page.goto(base + "/admin/reports")
    expect(page.locator('.admin-section-nav [aria-current="page"]')).to_have_text("Feedback reports")
    item = page.locator("article").filter(has_text="Synthetic feedback " + str(width))
    item.get_by_label("Status", exact=True).select_option("resolved")
    item.get_by_label("Resolution (visible to reporter)").fill("Resolved in fixture.")
    item.get_by_role("button", name="Save resolution").click()
    dialog.get_by_role("button", name="Save resolution").click()
    expect(item.locator(".feedback-badge").filter(has_text="Resolved")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    page.goto(base + "/admin/notifications")
    expect(page.locator('.admin-section-nav [aria-current="page"]')).to_have_text("Notifications")
    page.locator(".notification-card").filter(has=page.locator("#smtp-title")).locator("summary").first.click()
    panel = page.locator('form[data-channel="smtp"]')
    expect(panel.get_by_label("SMTP host and port")).to_be_enabled()
    expect(panel.locator('[data-source="endpoint"] .source-badge')).to_have_count(0)
    panel.get_by_label("SMTP host and port").fill("mail.example.test:" + ("587" if width < 700 else "465"))
    panel.get_by_role("button", name="Save settings").click()
    expect(page.locator("#notification-status")).to_have_text("Settings saved.")
    expect(panel.locator('[data-source="endpoint"] .source-badge')).to_have_count(0)
    expect(panel.get_by_role("button", name="Send test notification")).to_be_disabled()
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    page.goto(base + "/admin/settings")
    expect(page.get_by_role("heading", name="Admin settings", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Feedback", exact=True)).to_be_visible()
    settings_nav = page.locator(".admin-section-nav")
    appearance = settings_nav.locator('[data-section-link="appearance-title"]')
    fetch_tools = settings_nav.locator('[data-section-link="retailer-tools"]')
    deployment = settings_nav.locator('[data-section-link="deployment-title"]')
    menu = page.locator(".admin-menu")
    if width < 832:
        expect(menu.locator("summary")).to_be_visible()
        expect(menu).not_to_have_attribute("open", "")
        menu.locator("summary").focus()
        page.keyboard.press("Enter")
        expect(menu).to_have_attribute("open", "")
        page.keyboard.press("Escape")
        expect(menu).not_to_have_attribute("open", "")
        expect(menu.locator("summary")).to_be_focused()
    else:
        expect(menu).to_have_attribute("open", "")
        assert settings_nav.bounding_box()["x"] < page.locator(".admin-content").bounding_box()["x"]
    reveal_admin_menu(page)
    expect(settings_nav.locator('[data-section-link="overview-title"]')).to_have_attribute("aria-current", "location")
    expect(page.locator("#overview-summary")).to_be_visible()
    expect(page.locator("#retailer-tools")).to_be_hidden()
    fetch_tools.focus()
    fetch_tools.press("Enter")
    expect(page.locator("#retailer-tools")).to_be_focused()
    expect(fetch_tools).to_have_attribute("aria-current", "location")
    expect(menu.locator("[data-admin-current]")).to_have_text("Page fetching")
    if width < 832:
        expect(menu).not_to_have_attribute("open", "")
    expect(page.locator("#appearance-title")).to_be_hidden()
    reveal_admin_menu(page)
    page.locator('[data-section-link="security-reputation"]').click()
    security = page.locator("details:has(form[data-provider='web_risk'])")
    security.locator(":scope > summary").click()
    cap = security.locator('[name="request_limit"]')
    expect(cap).to_be_enabled()
    cap.fill("1")
    security.get_by_role("button", name="Save changes").click()
    expect(security.locator(".provider-save-status")).to_have_text("Settings saved.")
    cap.fill("0")
    security.get_by_role("button", name="Save changes").click()
    expect(security.locator(".provider-save-status")).to_have_text("Settings saved.")
    expect(security.locator("[data-security-usage]")).to_contain_text("0 / 0")
    expect(security.locator("[data-security-usage]")).to_contain_text("allowance used")
    for check_width in (320,390,768,1440):
        page.set_viewport_size({"width":check_width,"height":844})
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth"), check_width
    page.set_viewport_size({"width":width,"height":height})
    page.reload()
    expect(page.locator("#security-reputation")).to_be_visible()
    reveal_admin_menu(page)
    page.locator('[data-section-link="retailer-tools"]').click()
    firecrawl = page.locator("details:has(form[data-provider='firecrawl'])")
    renderer_cards = page.locator(".renderer-card")
    assert renderer_cards.count() == 3
    assert renderer_cards.evaluate_all("(cards) => cards.every(card => !card.open)")
    for fetch_width in (320,390,1440):
        page.set_viewport_size({"width":fetch_width,"height":844})
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth"), fetch_width
        assert page.locator(".admin-sidebar").evaluate("el => getComputedStyle(el).position") == ("static" if fetch_width<832 else "sticky")
        if output: page.screenshot(path=str(output/f"fetch-collapsed-{fetch_width}.png"),full_page=True,animations="disabled")
    page.set_viewport_size({"width":width,"height":height})
    expect(firecrawl.get_by_label("Service URL")).to_be_hidden()
    firecrawl.locator(":scope > summary").click()
    expect(firecrawl.get_by_label("Service URL")).to_be_enabled()
    for fetch_width in (320,390,1440):
        page.set_viewport_size({"width":fetch_width,"height":844})
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth"), fetch_width
        assert firecrawl.get_by_role("button",name="Save changes").bounding_box()["height"] >= 44
        if output: page.screenshot(path=str(output/f"fetch-editor-{fetch_width}.png"),full_page=True,animations="disabled")
    page.set_viewport_size({"width":width,"height":height})
    endpoint = "http://10.10.10.30:" + ("3000" if width < 700 else "3002")
    firecrawl.get_by_label("Service URL").fill(endpoint)
    expect(firecrawl.get_by_role("checkbox", name="Use this provider for checks")).not_to_be_checked()
    firecrawl.get_by_role("button", name="Save changes").click()
    expect(firecrawl.get_by_text("Saved draft:", exact=False)).to_be_visible()
    expect(firecrawl.get_by_role("checkbox", name="Use this provider for checks")).not_to_be_checked()
    expect(firecrawl.get_by_label("Service URL")).to_have_value(endpoint)
    expect(firecrawl.locator(".provider-save-status")).to_have_text("Settings saved.")
    expect(firecrawl.locator("#ownership-firecrawl-endpoint")).to_be_hidden()
    data = page.request.get(base + "/api/admin/settings").json()
    assert data["providers"]["firecrawl"]["endpoint_draft"] == endpoint
    expect(firecrawl.get_by_role("button",name="Test saved connection")).to_be_disabled()
    browserless = page.locator("details:has(form[data-provider='browserless'])")
    other_endpoint = "http://10.10.10.31:" + ("3000" if width < 700 else "3002")
    browserless.locator(":scope > summary").click()
    browserless.get_by_label("Service URL").fill(other_endpoint)
    firecrawl.get_by_label("Firecrawl API version").select_option("v1")
    browserless.get_by_role("button",name="Save changes").click()
    expect(browserless.locator(".provider-save-status")).to_have_text("Settings saved.")
    assert page.request.get(base + "/api/admin/settings").json()["providers"]["browserless"]["endpoint_draft"] == other_endpoint
    expect(firecrawl.get_by_label("Firecrawl API version")).to_have_value("v1")
    expect(firecrawl.locator(".provider-save-status")).to_contain_text("Unsaved changes retained")
    firecrawl.get_by_label("Firecrawl API version").select_option("v2")
    firecrawl.get_by_label("Service URL").fill("https://example.invalid")
    firecrawl.get_by_role("button",name="Save changes").click()
    expect(firecrawl.locator(".provider-save-status")).to_contain_text("No changes were saved")
    expect(firecrawl.get_by_label("Service URL")).to_have_attribute("aria-invalid","true")
    expect(firecrawl.locator(".field-error")).to_contain_text("enter a private HTTP service URL")
    expect(firecrawl.get_by_label("Service URL")).to_have_value("https://example.invalid")
    firecrawl.get_by_label("Service URL").fill(endpoint)
    page.reload()
    firecrawl.locator(":scope > summary").click()
    expect(firecrawl.get_by_label("Service URL")).to_have_value(endpoint)
    firecrawl.get_by_label("API key (optional)").fill("synthetic-local-key")
    firecrawl.get_by_role("button",name="Save changes").click()
    expect(firecrawl.get_by_label("API key (optional)")).to_have_attribute("placeholder","********")
    expect(firecrawl.get_by_label("API key (optional)")).to_have_value("")
    firecrawl.locator(".renderer-danger > summary").click()
    remove=firecrawl.get_by_role("button",name="Remove credential and disable provider")
    remove.click()
    page.get_by_role("dialog").get_by_role("button",name="Cancel").click()
    assert page.request.get(base+"/api/admin/settings").json()["providers"]["firecrawl"]["credential_configured"]
    remove.click()
    page.get_by_role("dialog").get_by_role("button",name="Remove and disable").click()
    expect(firecrawl.get_by_label("API key (optional)")).to_have_attribute("placeholder","Not configured")
    assert not page.request.get(base+"/api/admin/settings").json()["providers"]["firecrawl"]["credential_configured"]
    reveal_admin_menu(page)
    page.get_by_role("link", name="Troubleshooting").click()
    expect(page.locator("#fetch-health")).to_be_visible()
    expect(page.locator("#fetch-metrics")).to_contain_text("AI explanations")
    page.get_by_text("AI usage (last seven UTC days)", exact=True).click()
    expect(page.locator("#fetch-metrics")).to_contain_text("a partial total; unavailable receipts are not assumed free")
    expect(page.locator("#fetch-metrics")).to_contain_text("95 reasoning")
    expect(page.locator("#fetch-metrics")).to_contain_text("Request limit reached")
    page.locator("#fetch-metrics").get_by_text("Request limit reached · 1", exact=True).click()
    expect(page.locator("#fetch-metrics")).to_contain_text("Check provider usage and try later")
    width_before, height_before = page.viewport_size["width"], page.viewport_size["height"]
    for check_width in (320, 390, 768, 1440):
        page.set_viewport_size({"width": check_width, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth"), check_width
    page.set_viewport_size({"width": width_before, "height": height_before})
    page.reload()
    expect(page.locator("#fetch-health")).to_be_visible()
    reveal_admin_menu(page)
    page.get_by_role("link", name="Page fetching").click()
    expect(page.get_by_role("button", name="Save tier order")).to_be_visible()
    page.get_by_role("button", name="Move Firecrawl down").click()
    page.get_by_role("button", name="Save tier order").click()
    expect(page.locator("#tier-status")).to_have_text("Tier order saved.")
    expect(page.locator("#tier-list li").first).to_contain_text("Browserless (self-hosted)")
    expect(page.locator("#tier-list li").first.locator(".source-badge")).to_have_count(0)
    page.get_by_role("button", name="Move Firecrawl up").click()
    page.get_by_role("button", name="Save tier order").click()
    expect(page.locator("#tier-list li").first).to_contain_text("Firecrawl")
    expect(page).to_have_url(base + "/admin/settings#retailer-tools")
    cloud = page.locator("details:has(form[data-provider='browserless_cloud'])")
    cloud.locator(":scope > summary").click()
    expect(cloud.get_by_role("button", name="Save changes")).to_be_enabled()
    expect(cloud.locator(".provider-status")).to_contain_text("Add an account token before testing.")
    expect(cloud.get_by_role("button", name="Test saved connection")).to_be_disabled()
    # A fixture deployment token is never passed to the external network.
    with patch.dict(os.environ, {"SHOPSLEUTH_BROWSERLESS_CLOUD_TOKEN": "fixture-only"}), \
         patch("shopsleuth.renderers.cloud_probe", return_value=200) as probe:
        page.reload()
        cloud.locator(":scope > summary").click()
        test = cloud.get_by_role("button", name="Test saved connection")
        expect(test).to_be_enabled()
        expect(cloud.locator("#cloud-usage")).to_contain_text("ShopSleuth attempts")
        region = cloud.get_by_label("Browserless Cloud region")
        expect(region).to_be_enabled()
        target_region = "https://production-lon.browserless.io" if width < 700 else "https://production-sfo.browserless.io"
        target_name = "London (UK)" if width < 700 else "San Francisco (US West)"
        region.select_option(target_region)
        cloud.get_by_role("button", name="Save changes").click()
        expect(cloud.locator(".provider-save-status")).to_have_text("Settings saved.")
        expect(region).to_have_value(target_region)
        expect(region.locator("option:checked")).to_have_text(target_name)
        expect(cloud.get_by_label("Account token")).to_have_attribute("placeholder","********")
        test.click()
        expect(page.get_by_role("dialog")).to_contain_text("may consume Browserless account units")
        page.get_by_role("dialog").get_by_role("button", name="Cancel").click()
        probe.assert_not_called()
        test.click()
        page.get_by_role("dialog").get_by_role("button", name="Run test").click()
        expect(cloud.locator("[data-cloud-test-status]")).to_contain_text("A sample page loaded successfully")
        probe.assert_called_once_with(target_region, "fixture-only")
        with patch.dict(os.environ, {"SHOPSLEUTH_BROWSERLESS_CLOUD_URL": "https://production-ams.browserless.io"}):
            page.reload()
            cloud.locator(":scope > summary").click()
            expect(region).to_be_disabled()
            expect(region).to_have_value("https://production-ams.browserless.io")
            expect(cloud.get_by_role("button", name="Save changes")).to_be_enabled()
            expect(cloud.locator("#ownership-browserless_cloud-endpoint")).to_contain_text("SHOPSLEUTH_BROWSERLESS_CLOUD_URL")
            for fetch_width in (320,390,1440):
                page.set_viewport_size({"width":fetch_width,"height":844})
                assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth"), fetch_width
                if output: page.screenshot(path=str(output/f"fetch-cloud-env-{fetch_width}.png"),full_page=True,animations="disabled")
            page.set_viewport_size({"width":width,"height":height})
    # Preserve the preceding navigation-history assertions after reloads.
    page.reload()
    reveal_admin_menu(page)
    deployment.click()
    expect(deployment).to_have_attribute("aria-current", "location")
    page.go_back()
    expect(fetch_tools).to_have_attribute("aria-current", "location")
    page.go_forward()
    expect(deployment).to_have_attribute("aria-current", "location")
    # Simulate a fresh heartbeat from the fixture worker just before health
    # checks. The earlier browser exercises may outlast the stale threshold.
    worker_checkin(database, "b" * 40)
    page.reload()
    expect(deployment).to_have_attribute("aria-current", "location")
    health = page.locator("#health-details")
    expect(health).to_contain_text("Recently checked in")
    expect(health).to_contain_text("Reachable")
    reveal_admin_menu(page)
    settings_nav.get_by_role("link", name="Search & AI").click()
    ollama = page.locator("details").filter(has_text="Ollama (local)")
    ollama.locator("summary").first.click()
    expect(ollama.get_by_role("textbox", name="Installed model")).to_be_enabled()
    ollama.get_by_role("textbox", name="Installed model").fill("qwen3:4b")
    ollama.get_by_role("checkbox", name="Enable this provider").check()
    ollama.get_by_role("button", name="Save changes").click()
    dialog.get_by_role("button", name="Switch provider").click()
    expect(page.locator("#settings-status")).to_contain_text("Configure a fixed private Ollama endpoint")
    openrouter = page.locator("details:has(form[data-provider='openrouter'])")
    catalog = [f"example/model-{i:04}" for i in range(350)] + ["example/sample"]
    page.route("**/api/admin/openrouter-models", lambda route: route.fulfill(json={"models": catalog}))
    openrouter.locator("summary").first.click()
    model = openrouter.get_by_label("Available models")
    expect(model.locator("option")).to_have_count(352)
    search = openrouter.get_by_label("Filter models")
    search.fill("0349")
    expect(model.locator("option[value='example/model-0349']")).to_have_count(1)
    search.fill("zz-no-match")
    expect(model.locator("option[value='example/model-0349']")).to_have_count(0)
    search.fill("")
    expect(model.locator("option[value='example/model-0349']")).to_have_count(1)
    if width < 700:
        credential = openrouter.get_by_label("Replace credential")
        credential.fill("synthetic-ui-key")
        price = openrouter.get_by_label("Input price", exact=False)
        price.fill("wrong")
        price.blur()
        expect(price).to_have_attribute("aria-invalid","true")
        expect(openrouter.locator(".field-error")).to_be_visible()
        openrouter.get_by_role("button", name="Save configuration only").click()
        expect(openrouter.locator(".provider-save-status")).to_contain_text("Correct the highlighted")
        expect(credential).to_have_value("synthetic-ui-key")
        price.fill("")
        expect(price).not_to_have_attribute("aria-invalid","true")
        openrouter.get_by_role("checkbox", name="Enable this provider").check()
        openrouter.get_by_role("button", name="Save changes").click()
        expect(openrouter.locator(".provider-save-status")).to_contain_text("Required before enabling")
        expect(price).to_have_attribute("aria-invalid","true")
        openrouter.get_by_role("button", name="Save configuration only").click()
        expect(credential).to_have_attribute("placeholder", "********")
        expect(openrouter.get_by_role("checkbox", name="Enable this provider")).not_to_be_checked()
        with patch("shopsleuth.sources.provider_json", return_value={"data": {"id": "example/sample", "pricing": {"prompt": "0.0000001", "completion": "0.0000003"}}}) as lookup:
            search.fill("sample")
            expect(openrouter.get_by_label("Available models").locator("option[value='example/sample']")).to_have_count(1)
            openrouter.get_by_label("Available models").select_option("example/sample")
            expect(model).to_have_value("example/sample")
            expect(openrouter.get_by_label("Input price", exact=False)).to_have_value("0.1")
            expect(openrouter.get_by_label("Output price", exact=False)).to_have_value("0.3")
            lookup.assert_called_once_with("https://openrouter.ai/api/v1/model/example/sample")
        openrouter.get_by_role("checkbox", name="Enable this provider").check()
        openrouter.get_by_role("button", name="Save changes").click()
        dialog.get_by_role("button", name="Switch provider").click()
        expect(openrouter.locator(".provider-state")).to_have_text("Active")
        openrouter.locator(".security-danger > summary").click()
        openrouter.get_by_role("button", name="Remove credential and disable provider").click()
        dialog.get_by_role("button", name="Remove and disable").click()
        expect(openrouter.locator(".provider-state")).to_have_text("Off")
    snapshot = page.request.get(base + "/api/admin/settings").json()
    assert page.request.post(base + "/api/admin/settings", headers={"X-CSRF-Token": CSRF},
        data={"revision": snapshot["revision"], "providers": {"openai": {"secret": "fixture-direct-key"}}}).ok
    direct = page.locator("details:has(form[data-provider='openai'])")
    page.route("**/api/admin/direct-models", lambda route: route.fulfill(json={"models":["gpt-example", "gpt-another"]}))
    page.reload()
    reveal_admin_menu(page)
    page.get_by_role("link", name="Search & AI").click()
    direct.locator("summary").first.click()
    expect(direct.get_by_label("Available models").locator("option[value='gpt-example']")).to_have_count(1)
    expect(direct.get_by_label("Model", exact=True)).not_to_be_editable()
    direct.get_by_label("Available models").select_option("gpt-example")
    expect(direct.get_by_label("Model", exact=True)).to_have_value("gpt-example")
    expect(direct.get_by_label("Input price", exact=False)).to_have_value("")
    direct.locator(".security-danger > summary").click()
    direct.get_by_role("button", name="Remove credential and disable provider").click()
    dialog.get_by_role("button", name="Remove and disable").click()
    expect(direct.get_by_label("Replace credential")).to_have_attribute("placeholder","Not configured")
    brave = page.locator("details:has(form[data-provider='brave'])")
    brave.locator("summary").first.click()
    brave.get_by_label("Replace credential").fill("synthetic-ui-key")
    brave.get_by_role("checkbox", name="Enable this provider").check()
    brave.get_by_role("button", name="Save changes").click()
    brave.locator(".security-danger > summary").click()
    expect(brave.get_by_role("button", name="Disable provider", exact=True)).to_be_enabled()
    remove = brave.get_by_role("button", name="Remove credential and disable provider")
    remove.click()
    dialog.get_by_role("button", name="Cancel").click()
    expect(remove).to_be_enabled()
    expect(brave.get_by_text("Credential: set", exact=False)).to_be_visible()
    remove.click()
    dialog.get_by_role("button", name="Remove and disable").click()
    expect(brave.get_by_text("Credential: not set", exact=False)).to_be_visible()
    expect(remove).to_be_disabled()
    reveal_admin_menu(page)
    appearance.click()
    label = page.get_by_role("textbox", name="Login button text")
    expect(label).to_have_value("Sign in with Authentik")
    label.fill("Continue to ShopSleuth")
    page.get_by_role("button", name="Save appearance").click()
    expect(page.locator("#appearance-status")).to_contain_text("Saved")
    anonymous = browser.new_context(viewport={"width": width, "height": height}, ignore_https_errors=True)
    landing = anonymous.new_page()
    landing.goto(base)
    expect(landing.get_by_role("link", name="Continue to ShopSleuth")).to_have_attribute("href", "/login")
    anonymous.close()
    page.get_by_role("button", name="Restore default label").click()
    dialog.get_by_role("button", name="Restore default", exact=True).click()
    expect(label).to_have_value("Sign in with Authentik")
    reveal_admin_menu(page)
    deployment.click()
    queue_limit = page.get_by_role("spinbutton", name="Maximum queued and running jobs")
    expect(queue_limit).to_have_value("25")
    queue_limit.fill("20")
    page.get_by_role("button", name="Save app limits").click()
    expect(page.locator("#app-settings-status")).to_contain_text("App limits saved")
    expect(page.locator("#max-active-origin .source-badge")).to_have_count(0)
    page.get_by_role("button", name="Use deployment defaults").click()
    dialog.get_by_role("button", name="Restore defaults").click()
    expect(queue_limit).to_have_value("25")
    expect(page.locator("#max-active-origin .source-badge")).to_have_count(0)
    page.get_by_role("button", name="Refresh health").click()
    expect(health).to_contain_text("Recently checked in")
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    assert not failures, failures
    if output:
        page.screenshot(path=str(output / f"admin-{width}.png"), full_page=True)
    reveal_admin_menu(page)
    page.get_by_role("link", name="Users and sign-in").click()
    expect(page.locator('.admin-section-nav [aria-current="page"]')).to_have_text("Users and sign-in")
    expect(page.get_by_role("heading", name="ShopSleuth users")).to_be_visible()
    expect(page.locator("#identity-users")).to_contain_text("Test Shopper")
    expect(page.locator("#identity-users")).to_contain_text("Member")
    expect(page.locator("#oidc-issuer")).to_have_value("https://auth.example/application/o/shop/")
    expect(page.locator("#oidc-issuer")).to_be_disabled()
    expect(page.locator("#oidc-callback")).to_be_disabled()
    expect(page.get_by_role("button", name="Copy callback URL")).to_be_visible()
    context.grant_permissions(["clipboard-read","clipboard-write"])
    page.get_by_role("button", name="Copy callback URL").click()
    expect(page.locator("#oidc-copy-status")).to_have_text("Callback URL copied.")
    with patch("shopsleuth.identity_http.discovery_check", return_value="Provider discovery is connected. Sign-in has not been tested."):
        page.get_by_text("Provider checks and recovery (advanced)", exact=True).click()
        page.get_by_role("button",name="Test connection",exact=True).click()
        expect(page.locator("#oidc-discovery-status")).to_contain_text("Sign-in has not been tested")
        page.get_by_text("Provider checks and recovery (advanced)", exact=True).click()
    expect(page.locator("#oidc-admin-groups")).to_be_disabled()
    expect(page.locator("#oidc-advanced")).not_to_have_attribute("open", "")
    expect(page.get_by_role("textbox", name="Client ID", exact=True)).to_be_enabled()
    expect(page.locator("#oidc-active")).to_contain_text("fixture")
    page.get_by_role("textbox", name="Client ID").fill("draft-fixture")
    page.get_by_label("Client secret", exact=True).fill("synthetic-ui-secret")
    page.get_by_role("button", name="Save client changes").click()
    expect(page.locator("#oidc-draft")).to_contain_text("draft-fixture")
    expect(page.locator("#oidc-activate")).to_be_hidden(); expect(page.get_by_role("button", name="Test sign-in", exact=True)).to_be_visible()
    expect(page.get_by_label("Client secret", exact=True)).to_have_value("")
    expect(page.locator("#oidc-active")).to_contain_text("fixture")
    page.get_by_role("button", name="Discard draft").click()
    dialog.get_by_role("button", name="Discard draft").click()
    expect(page.locator("#oidc-draft")).not_to_contain_text("draft-fixture")
    page.get_by_text("Advanced sign-in options", exact=True).click()
    expect(page.locator("#oidc-scope-source")).to_contain_text("OIDC_SCOPE")
    page.locator("#oidc-scope-email").check()
    page.locator("#oidc-prompt").select_option("login")
    page.get_by_role("button", name="Save sign-in options").click()
    expect(page.locator("#oidc-protocol-draft")).to_contain_text("openid profile email")
    expect(page.locator("#oidc-scope-source")).to_contain_text("Live: openid profile (default)")
    expect(page.locator("#oidc-protocol-activate")).to_be_hidden(); expect(page.get_by_role("button", name="Test sign-in options")).to_be_visible()
    page.get_by_role("button", name="Discard options draft").click()
    dialog.get_by_role("button", name="Discard protocol", exact=True).click()
    expect(page.locator("#oidc-protocol-draft")).to_have_text("No protocol draft.")
    if output:
        page.screenshot(path=str(output / f"identity-{width}.png"), full_page=True)
    with patch.dict(app.config, {"OIDC_CLIENT_ID": "env-client", "OIDC_CLIENT_SECRET": "synthetic-env-secret",
                                 "OIDC_SCOPE": "openid profile groups", "OIDC_PROMPT": "",
                                 "ALLOWED_GROUPS": ("users",)}):
        page.reload()
        expect(page.locator("#oidc-client-id")).to_have_value("env-client")
        expect(page.locator("#oidc-client-id")).to_be_disabled()
        expect(page.locator("#oidc-secret")).to_be_disabled()
        expect(page.locator("#oidc-secret")).to_have_value("")
        expect(page.locator("#oidc-client-source")).to_contain_text("OIDC_CLIENT_ID")
        expect(page.locator("#oidc-secret-source")).to_contain_text("OIDC_CLIENT_SECRET")
        page.get_by_text("Advanced sign-in options", exact=True).click()
        expect(page.locator("#oidc-scope-groups")).to_be_checked()
        expect(page.locator("#oidc-scope-groups")).to_be_disabled()
        expect(page.locator("#oidc-scope-source")).to_contain_text("OIDC_SCOPE")
        expect(page.locator("#oidc-prompt")).to_be_disabled()
        expect(page.locator("#oidc-prompt-source")).to_contain_text("OIDC_PROMPT")
        expect(page.locator("#identity-group-options input").first).to_be_disabled()
        expect(page.locator("#oidc-groups-source")).to_contain_text("OIDC_ALLOWED_GROUPS")
        assert "synthetic-env-secret" not in page.content()
        page.get_by_text("Provider checks and recovery (advanced)", exact=True).click()
        expect(page.locator("#oidc-discovery")).to_be_disabled()
        expect(page.locator("#oidc-recovery")).to_have_value("fixture")
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
        if output:
            page.screenshot(path=str(output / f"identity-env-{width}.png"), full_page=True)

    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    assert not failures, failures
    with patch.dict(os.environ, {"SHOPSLEUTH_MAX_ACTIVE_JOBS": "29",
                                "SHOPSLEUTH_LOGIN_BUTTON_TEXT": "Environment sign-in",
                                "BRAVE_SEARCH_API_KEY": "",
                                "SHOPSLEUTH_SEARXNG_ALLOWED_URLS": "http://10.10.10.12:8080"}):
        page.goto(base + "/admin/settings#deployment-title")
        expect(page.get_by_role("spinbutton", name="Maximum queued and running jobs")).to_have_value("29")
        expect(page.get_by_role("spinbutton", name="Maximum queued and running jobs")).to_be_disabled()
        expect(page.locator("#max-active-origin")).to_contain_text("SHOPSLEUTH_MAX_ACTIVE_JOBS")
        expect(page.locator("#max-active-origin .source-badge")).to_have_text("Environment · locked")
        expect(page.get_by_role("spinbutton", name="New jobs per user per hour")).to_be_enabled()
        reveal_admin_menu(page)
        page.get_by_role("link", name="Appearance").click()
        expect(page.get_by_role("textbox", name="Login button text")).to_be_disabled()
        expect(page.locator("#login-label-source")).to_contain_text("SHOPSLEUTH_LOGIN_BUTTON_TEXT")
        reveal_admin_menu(page)
        page.get_by_role("link", name="Search & AI").click()
        brave = page.locator("details:has(form[data-provider='brave'])")
        brave.locator("summary").first.click()
        expect(brave.get_by_label("Replace credential")).to_be_disabled()
        expect(brave.locator("#ownership-brave-secret")).to_contain_text("Configured by BRAVE_SEARCH_API_KEY")
        expect(brave.locator("#ownership-brave-secret .source-badge")).to_have_text("Environment · locked")
        expect(brave.get_by_label("Replace credential")).to_have_value("")
        expect(brave.get_by_label("Replace credential")).to_have_attribute("aria-describedby", "ownership-brave-secret")
        local = page.locator("details").filter(has_text="Local search")
        local.locator("summary").first.click()
        expect(local.get_by_label("Approved endpoint")).to_be_enabled()
        expect(local.locator('option[value="http://10.10.10.12:8080"]')).to_have_count(1)
    assert not failures, failures
    context.close()
    print(f"Passed investigation and admin UI at {width} × {height}")


def member_preview(browser, base, output):
    context = browser.new_context(ignore_https_errors=True, viewport={"width": 1440, "height": 900})
    context.add_cookies([{"name": "__Host-shopsleuth", "value": MEMBER_SID, "url": base, "secure": True}])
    page = context.new_page()
    page.goto(base)
    page.locator("#account-menu summary").click()
    expect(page.get_by_role("link", name="Feedback", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Admin settings", exact=True)).to_have_count(0)
    page.locator("#account-menu summary").click()
    assert page.request.get(base + "/api/admin/settings").status == 403
    # All sample names, prices, ratings and links are fictional. The public
    # documentation screenshot is generated from this fixture only.
    report = {
        **REPORT,
        "summary": "Example report: published reviews and a matching lower-priced listing were found; check the seller and delivery.",
        "decision": {"label":"Some useful evidence", "confidence":"Moderate","evidence_ids":["E1","E2"],
                     "detail":"Check seller terms and compare the full delivered cost."},
        "ai_explanation":{"summary":"The lower listed price is promising; verify the same variant and total delivery cost.",
                          "evidence_ids":["E1","E2"]},
        "shopping": {**REPORT["shopping"], "mode":"product", "price_applicable": True,
                     "merchant":{"identity":{"status":"reported","names":["Example Retail Ltd"],"evidence_ids":["E1"]},
                                 "marketplace":{"status":"unknown","evidence_ids":[]},
                                 "policies":{"status":"unknown","evidence_ids":[]},
                                 "coverage":{"read_sources":3,"independent_sources":2,"registry_verified":False}}},
        "evidence": [
            {"source":"Retailer website","url":URL,"facts":["Example desk lamp is listed at NZD 69.99.","Business name: Example Retail Ltd. Price not verified at checkout."],
             "id":"E1","checked":"2026-12-21T00:00:00Z"},
            {"source":"Verified product listing","url":"https://alternative.example/desk-lamp",
             "facts":["Matching product model and variant. Listed price NZD 49.99; shipping not verified."],"id":"E2","checked":"2026-12-21T00:00:00Z"},
        ],
        "limitations":["Registry verification not completed.","Checkout totals are not confirmed."]
    }
    page.locator("#url").fill(URL)
    page.route("**/api/jobs", lambda route: route.fulfill(status=202, json={"id": "synthetic-preview"}))
    page.route("**/api/jobs/synthetic-preview", lambda route: route.fulfill(json={"status": "done", "report": report}))
    page.get_by_role("button", name="Check this link").click()
    expect(page.get_by_text("Report ready")).to_be_visible()
    if output:
        page.locator("#report").screenshot(path=str(output / "readme-preview.png"), animations="disabled")
    for width in (320, 768, 1024):
        page.set_viewport_size({"width": width, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth"), width
        expect(page.get_by_role("link", name="History", exact=True)).to_be_visible()
        assert page.get_by_role("button", name="Check another link").bounding_box()["height"] >= 44
    page.locator("#account-menu summary").click()
    page.get_by_role("link", name="Feedback", exact=True).click()
    expect(page.get_by_role("heading", name="Send feedback")).to_be_visible()
    expect(page.get_by_role("link", name="Admin reports")).to_have_count(0)
    context.close()


def responsive_new_controls(browser, base):
    context = browser.new_context(ignore_https_errors=True, viewport={"width": 320, "height": 844})
    context.add_cookies([{"name": "__Host-shopsleuth", "value": SID, "url": base, "secure": True}])
    page = context.new_page()
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    for route, selector in [("/", "#shopping-region"), ("/history", "#history-title"),
                            ("/profile", ".advanced-profile > summary"), ("/admin/settings", "#overview-summary"),
                            ("/admin/identity", "#identity-login-label"), ("/admin/notifications", ".notification-card > summary")]:
        page.goto(base + route)
        if route == "/":
            page.locator("#precheck-details summary").click()
        expect(page.locator(selector).first).to_be_visible()
        if route == "/":
            page.locator("#region-filter").fill("Zealand")
            assert page.locator("#shopping-region option[value='NZ']").evaluate("el => !el.hidden")
            assert page.locator("#shopping-region option[value='US']").evaluate("el => el.hidden")
            page.locator("#shopping-region").select_option("NZ")
            expect(page.locator("#region-filter")).to_have_value("")
        if route == "/admin/identity":
            label = page.locator("#identity-login-label")
            if label.is_enabled():
                initial = label.input_value()
                label.fill("Synthetic sign-in label")
                page.get_by_role("button",name="Save label",exact=True).click()
                expect(page.locator("#identity-login-label-status")).to_have_text("Label saved.")
                expect(page.locator("#login-label-preview")).to_have_text("Synthetic sign-in label")
                label.fill(initial)
                page.get_by_role("button",name="Save label",exact=True).click()
                expect(page.locator("#login-label-preview")).to_have_text(initial)
        for width in (320, 390, 1440):
            page.set_viewport_size({"width": width, "height": 844})
            for mode in ("dark", "light"):
                for palette in ("sage", "blue", "amber", "evergreen", "plum"):
                    page.evaluate("""([mode,palette]) => {
                        const root = document.documentElement;
                        if (mode === "light") root.dataset.theme = mode;
                        else delete root.dataset.theme;
                        root.dataset.palette = palette;
                    }""", [mode,palette])
                    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth"), (route,width,mode,palette)
    assert not failures, failures
    context.close()
    print("New shopper and admin controls: 320/390/1440 px, five palettes, light/dark passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        database = str(Path(temp) / "preview.db")
        os.environ["SHOPSLEUTH_BROWSERLESS_CLOUD_TOKEN"] = ""
        os.environ["SHOPSLEUTH_OLLAMA_LOCAL_ONLY"] = "0"
        app = create_app({"TESTING": True, "DATABASE": database, "APP_URL": "https://app.example",
                          "OIDC_ISSUER": "https://auth.example/application/o/shop/",
                          "OIDC_CLIENT_ID": None, "OIDC_CLIENT_SECRET": None,
                          "OIDC_RECOVERY_CLIENT_ID": "fixture", "OIDC_RECOVERY_CLIENT_SECRET": "fixture",
                          "OIDC_ALLOW_WEB_CLIENT": True,
                          "SECRET_KEY": "s" * 40, "ALLOWED_GROUPS": None, "OIDC_ALLOWED_MEMBER_GROUPS": ("users",),
                          "OIDC_ADMIN_GROUPS": ("admins",),
                          "SHOPSLEUTH_SETTINGS_KEY": Fernet.generate_key().decode()})
        with connection(database) as db:
            payload = json.dumps({"owner": "fixture-user", "csrf": CSRF,
                                  "admin_group": "admins", "admin_until": int(time.time()) + 300})
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (SID, payload, int(time.time()) + 300))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)",
                       (MEMBER_SID, json.dumps({"owner": "fixture-member", "csrf": CSRF}), int(time.time()) + 300))
        from shopsleuth.db import record_fetch, record_ai_usage
        record_fetch(database, "direct", "rate_limit")
        record_ai_usage(database, {"attempts":[{"phase":"summary","finish":"stop","prompt_tokens":50,"completion_tokens":100,"reasoning_tokens":95,"visible_tokens":5,"cost_usd":.000123},{"phase":"repair","finish":"error"}]})
        worker_checkin(database, "b" * 40)
        observe(database, "fixture-shopper", {"name": "Test Shopper"}, False, "s" * 40)
        server = make_server("127.0.0.1", 0, app, ssl_context="adhoc")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        output = Path(os.environ["SHOP_UI_SCREENSHOTS"]) if os.getenv("SHOP_UI_SCREENSHOTS") else None
        if output:
            output.mkdir(parents=True, exist_ok=True)
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(channel="msedge")
                for viewport in [(390, 844), (1440, 900)]:
                    exercise(browser, f"https://127.0.0.1:{server.server_port}", *viewport, output, database)
                member_preview(browser, f"https://127.0.0.1:{server.server_port}", output)
                responsive_new_controls(browser, f"https://127.0.0.1:{server.server_port}")
        finally:
            server.shutdown()
