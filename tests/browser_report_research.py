"""Responsive checks for customer experience, identity, safety and uncertain product leads."""
import copy
import json
import os
import tempfile
import threading
import time
from pathlib import Path

from cryptography.fernet import Fernet
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from browser_ui import REPORT, SID, CSRF
from shopsleuth.db import connection
from shopsleuth.web import create_app


def merchant_report():
    report = copy.deepcopy(REPORT)
    report["decision"] = {"label": "Some useful evidence", "confidence": "Moderate"}
    shopping = report["shopping"]
    shopping.update(mode="merchant", price_applicable=False)
    shopping["product"].update(applicable=False, listing=None)
    shopping["website"].update(score=51, label="Mixed", sources=2)
    shopping["trust"] = {
        "identity": {"status": "reported", "label": "Business relationship reported",
                     "detail": "The current operator is not independently confirmed.", "evidence_ids": ["E1"]},
        "link_safety": {"status": "no_known_threat", "label": "No threat reported",
                        "detail": "Not a guarantee of safety.", "evidence_ids": ["E1"]},
        "customer_experience": shopping["website"],
    }
    return report


def candidate_report():
    report = merchant_report()
    report["decision"] = {"label": "More verification needed", "confidence": "Low"}
    report["summary"] = "The original product page was unavailable."
    shopping = report["shopping"]
    shopping.update(mode="product", price_applicable=False, offers=[], reviews=[], possible_matches=[])
    shopping["website"].update(score=None, label="Not rated", sources=1,
                               detail="One site lists 3.4/5 from 102 ratings or reviews. More evidence is needed.")
    shopping["product"].update(applicable=True, listing=None, score=None,
                               detail="No single identifiable product listing was confirmed.",
                               lead={"title": "Blink Mini 2K black 2 pack", "basis": "public_url_slug", "evidence_ids": ["E1"]})
    shopping["listings"] = [
        {"url":"https://alternative.example/black-pack", "retailer":"alternative.example",
         "name":"Blink Mini 2K black two-pack", "region":"local", "seller_country":"",
         "listing_market":"New Zealand", "listing_market_source":"currency_domain",
         "currency":"NZD", "price":"49.9", "listed_saving":None,"stock":"InStock",
         "delivery_listed":False, "note":"Original item not confirmed.", "variants":{"color":"Black"}},
        {"url":"https://world.example/black-pack", "retailer":"world.example",
         "name":"Blink Mini 2K black two-pack", "region":"worldwide", "seller_country":"United States",
         "currency":"USD", "price":"29.99", "listed_saving":None,"stock":"InStock",
         "delivery_listed":False, "note":"Original item not confirmed."},
    ]
    return report


def run(browser, base, output):
    context = browser.new_context(ignore_https_errors=True)
    context.add_cookies([{"name": "__Host-shopsleuth", "value": SID, "url": base, "secure": True}])
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base)
    # Fixture uses the same signed-in view as the real browser; no external calls.
    expect(page.locator("#report")).to_have_count(1)
    show = lambda report: page.evaluate("(data) => showReport(data, null)", report)
    merchant = merchant_report()
    candidate = candidate_report()
    # Regression based on a real report where an alternative price was
    # attributed by the model to the unverified original retailer.
    candidate["ai_explanation"]={"summary":"The listing is priced at NZD 49.90, but the original could not be verified.","evidence_ids":["E1"]}
    candidate["ai_status"]="available"
    old = copy.deepcopy(merchant)
    old["shopping"].pop("trust")
    old["shopping"]["website"].update(score=None, label="Not rated", sources=0,
                                      safety="Known-dangerous-link check unavailable")
    old["shopping"]["coverage"]["threat_check"] = False
    old["shopping"]["merchant"] = {
        "identity":{"status":"unknown","names":[],"evidence_ids":[]},
        "history":{"status":"reported","evidence_ids":["E1"]},
        "coverage":{},
    }
    # Missing evidence does not imply unsafe; historical evidence isn't current ownership.
    show(old)
    expect(page.locator(".shopper-brief")).to_contain_text("Link safety was not checked")
    expect(page.get_by_role("heading", name="Business identity")).to_be_hidden()
    page.get_by_text("See all sources and checks",exact=True).click()
    expect(page.get_by_role("heading", name="Business identity")).to_be_visible()
    expect(page.get_by_text("Historical information only", exact=True)).to_be_visible()
    expect(page.get_by_text("Link check unavailable", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="Product reviews")).to_have_count(0)
    expect(page.get_by_role("heading", name="Price comparison")).to_have_count(0)
    assert page.locator("#report").get_attribute("data-outcome") != "avoid"
    rated = copy.deepcopy(REPORT)
    rated["shopping"]["product"].update(score=None, sources=0)
    rated["shopping"]["product"]["listing"]["published_rating"]={"rating":4.3,"count":40}
    show(rated)
    expect(page.locator(".shopper-brief")).to_contain_text("Product: 4.3/5 reported by the retailer")
    page.get_by_text("See all sources and checks",exact=True).click()
    expect(page.locator(".review-card").get_by_text("Retailer-reported rating",exact=True)).to_be_visible()
    expect(page.locator(".review-card").get_by_text("4.3/5",exact=True)).to_be_visible()
    expect(page.locator(".review-card").get_by_text("40 shop ratings; not independently verified.",exact=True)).to_be_visible()
    simple = copy.deepcopy(REPORT)
    simple["decision"]={"label":"Check carefully","confidence":"Low"}
    simple["shopping"]["trust"]=copy.deepcopy(merchant["shopping"]["trust"])
    simple["shopping"]["trust"]["identity"].update(status="corroborated",label="Business identity supported")
    simple["shopping"]["website"].update(score=None,sources=1)
    simple["shopping"]["trust"]["customer_experience"]=simple["shopping"]["website"]
    simple["shopping"]["reviews"]=[{"kind":"website","url":"https://reviews.example/shop","source_host":"reviews.example","rating":2.1,"count":292}]
    simple["shopping"]["product"]["listing"].update(name="Example massage tool", listing_context={"return_days":60})
    simple["shopping"].update(offers=[],listings=[],possible_matches=[],warnings=["Published information indicates a marketplace. Check the individual seller and its return policy."],
                              advice="Read published complaints about delivery and refunds. Check the seller's refund policy and use a payment method with buyer protection.")
    for width in (320,390,1440):
        for theme in ("light","dark"):
            for palette in ("sage","blue","amber","plum","evergreen"):
                page.set_viewport_size({"width":width,"height":844})
                page.evaluate("([theme,palette]) => { document.documentElement.dataset.palette=palette; if(theme==='light') document.documentElement.dataset.theme='light'; else delete document.documentElement.dataset.theme; }",[theme,palette])
                show(simple)
                expect(page.locator(".shopper-brief")).to_contain_text("2.1/5 from 292 reviews on one site")
                expect(page.locator(".shopper-brief")).to_contain_text("60 days")
                expect(page.locator(".report-summary")).not_to_contain_text("marketplace")
                expect(page.locator(".shopping-details")).not_to_have_attribute("open","")
                expect(page.locator("#report")).to_have_attribute("data-tone","caution")
                assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth"), (width,theme,palette)
                if output:
                    page.locator("#report").screenshot(path=str(output/f"plain-{width}-{theme}-{palette}.png"),animations="disabled")
    marketplace=copy.deepcopy(simple)
    marketplace["shopping"]["product"]["listing"]["listing_context"]={"seller":"Example Retailer","marketplace":True}
    show(marketplace)
    expect(page.locator(".shopper-brief")).to_contain_text("Example Retailer (named on the listing)")
    overseas = copy.deepcopy(candidate)
    overseas["shopping"]["listings"] = [overseas["shopping"]["listings"][1]]
    overseas["shopping"]["region"]="NZ"
    overseas["shopping"]["region_name"]="New Zealand"
    overseas["shopping"]["possible_matches"]=[{"url":"https://local.example.nz/product/fixture","retailer":"local.example.nz",
       "title":"Possible local product","region":"unknown","seller_country":"","listing_market":"New Zealand",
       "listing_market_source":"domain_only","reason":"Unverified reference"}]
    show(overseas)
    expect(page.get_by_text("No local price verified.",exact=True)).to_be_visible()
    expect(page.get_by_text("Possible local listing (website region only); price and delivery unverified.",exact=True)).to_be_visible()
    expect(page.get_by_text("Overseas market · United States · seller-listed",exact=True)).to_be_visible()
    if output:
        for width in (320,390,1440):
            page.set_viewport_size({"width":width,"height":844})
            assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
            page.locator("#report").screenshot(path=str(output / f"overseas-{width}.png"),animations="disabled")
    single = copy.deepcopy(merchant)
    single["summary"]="Evidence-based fallback summary."
    single["ai_explanation"]={"summary":"One actionable explanation.","evidence_ids":["E1"]}
    single["ai_status"]="available"
    show(single)
    expect(page.locator(".shopper-brief")).to_be_visible()
    expect(page.get_by_text("One actionable explanation.",exact=True)).to_be_hidden()
    expect(page.locator(".report-summary .trust-detail")).to_have_count(0)
    page.get_by_text("See all sources and checks",exact=True).click()
    expect(page.get_by_text("One actionable explanation.",exact=True)).to_be_visible()
    # Positive identity evidence and threat findings remain independent.
    show(merchant)
    expect(page.locator(".shopper-brief")).to_contain_text("2.6/5 across 2 sources")
    page.get_by_text("See all sources and checks",exact=True).click()
    expect(page.get_by_text("Business relationship reported",exact=True)).to_be_visible()
    expect(page.get_by_text("No threat reported",exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="Customer experience")).to_be_visible()
    expect(page.locator(".shopping-details .review-card").get_by_text("2.6/5",exact=True)).to_be_visible()
    expect(page.get_by_text("2 published rating sources", exact=False)).to_be_visible()
    assert page.get_by_text("51/100", exact=True).count() == 0
    threat = copy.deepcopy(merchant)
    threat["recommendation"] = "Avoid"
    threat["decision"]["label"] = "Avoid this link"
    threat["shopping"]["trust"]["link_safety"].update(status="known_threat", label="Threat reported",detail="Do not visit.")
    show(threat)
    expect(page.get_by_role("heading",name="Avoid this link")).to_be_visible()
    expect(page.locator(".shopper-brief")).to_contain_text("flagged this exact link")
    expect(page.get_by_text("Threat reported",exact=True)).to_be_hidden()
    expect(page.get_by_text("2.6/5",exact=True)).to_be_hidden()
    expect(page.locator(".report-summary .shopping-next")).to_contain_text("Do not open this link or pay.")
    page.get_by_text("See all sources and checks",exact=True).click()
    expect(page.get_by_text("2.6/5",exact=True)).to_be_visible()
    assert page.locator("#report").get_attribute("data-outcome") == "avoid"
    risky_product = copy.deepcopy(REPORT)
    risky_product["recommendation"]="Avoid"
    risky_product["ai_explanation"]={"summary":"A shopping suggestion must not override the threat.", "evidence_ids":["E1"]}
    show(risky_product)
    expect(page.locator(".report-summary .shopping-next")).to_contain_text("Do not open this link or pay.")
    expect(page.locator(".best-alternative")).to_be_hidden()
    expect(page.get_by_text("A shopping suggestion must not override the threat.",exact=True)).to_be_hidden()
    page.get_by_text("See all sources and checks",exact=True).click()
    expect(page.locator(".best-alternative")).to_be_visible()
    expect(page.get_by_text("A shopping suggestion must not override the threat.",exact=True)).to_be_visible()

    for width in (320, 390, 1440):
        page.set_viewport_size({"width":width,"height":844})
        for mode in ("light","dark"):
            for palette in ("sage","blue","amber","evergreen","plum"):
                page.evaluate("""([mode,palette]) => {
                    document.documentElement.dataset.palette = palette;
                    if (mode === "light") document.documentElement.dataset.theme = mode;
                    else delete document.documentElement.dataset.theme;
                }""",[mode,palette])
                show(candidate)
                expect(page.locator(".shopper-brief")).to_contain_text("Original listing could not be confirmed.")
                expect(page.get_by_text("Listed by this retailer",exact=True)).to_be_visible()
                expect(page.get_by_text(candidate["ai_explanation"]["summary"],exact=True)).to_have_count(0)

                expect(page.get_by_role("heading", name="Possible product matches")).to_be_visible()
                expect(page.locator(".candidate-products").get_by_text("Blink Mini 2K black two-pack",exact=True)).to_be_visible()
                expect(page.locator(".candidate-products").get_by_text("Original item not confirmed",exact=False).first).to_be_visible()
                expect(page.locator(".candidate-products").get_by_text("NZD 49.90",exact=False).first).to_be_visible()
                expect(page.locator(".candidate-products").get_by_text("USD 29.99",exact=False)).to_have_count(0)
                expect(page.locator(".candidate-preview .shopping-row")).to_have_count(1)
                expect(page.locator(".candidate-preview").get_by_text("New Zealand · estimated market",exact=True)).to_be_visible()
                expect(page.get_by_role("heading", name="Price comparison")).to_have_count(0)
                expect(page.get_by_role("heading", name="Product reviews")).to_have_count(0)
                expect(page.get_by_text("Listed saving",exact=False)).to_have_count(0)
                expect(page.get_by_role("heading",name="Lowest matching local price we found")).to_have_count(0)
                assert not page.locator(".shopping-details").evaluate("element => element.open")
                assert not page.locator(".report-disclosure").evaluate("element => element.open")
                assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth"), (width, mode, palette)
                expect(page.get_by_role("link", name="View at alternative.example")).to_have_attribute("href","https://alternative.example/black-pack")
                if width==390:
                    assert page.locator("#report").bounding_box()["height"] < 840
                if output and mode=="dark" and palette=="sage":
                    page.locator("#report").screenshot(path=str(output / f"candidate-{width}.png"),animations="disabled")
                # Full alternative listing remains available after opening details.
                page.get_by_text("See all sources and checks",exact=True).click()
                page.get_by_text("See all possible product references",exact=True).click()
                expect(page.get_by_text("Possible product reference · USD 29.99",exact=True)).to_be_visible()
                expect(page.get_by_text("Estimated listing market: New Zealand; seller country not confirmed",exact=True)).to_be_visible()
                expect(page.get_by_text("Blink Mini 2K black 2 pack",exact=True)).to_be_visible()
                if output and mode=="dark" and palette=="sage":
                    show(rated)
                    page.locator("#report").screenshot(path=str(output / f"rated-{width}.png"),animations="disabled")
    assert not errors, errors
    context.close()
    print("Report identity, link checks, review scores and unverified candidates passed 320/390/1440, all palettes, dark/light.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        database = str(Path(temp)/"preview.db")
        app=create_app({"TESTING":True,"DATABASE":database,"APP_URL":"https://app.example",
                        "OIDC_ISSUER":"https://auth.example/application/o/shop/",
                        "OIDC_CLIENT_ID":"fixture","OIDC_CLIENT_SECRET":"fixture",
                        "ALLOWED_GROUPS":None,"OIDC_ALLOWED_MEMBER_GROUPS":("users",),"OIDC_ADMIN_GROUPS":("admins",),
                        "SECRET_KEY":"s"*40,"SHOPSLEUTH_SETTINGS_KEY":Fernet.generate_key().decode()})
        with connection(database) as db:
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)",(SID,json.dumps({"owner":"fixture-user","csrf":CSRF,
                       "admin_group":"admins","admin_until":int(time.time())+300}),int(time.time())+300))
        server=make_server("127.0.0.1",0,app,ssl_context="adhoc")
        threading.Thread(target=server.serve_forever,daemon=True).start()
        output=Path(os.environ["SHOP_UI_SCREENSHOTS"]) if os.getenv("SHOP_UI_SCREENSHOTS") else None
        if output:
            output.mkdir(parents=True,exist_ok=True)
        try:
            with sync_playwright() as p:
                browser=p.chromium.launch(channel="msedge")
                run(browser,f"https://127.0.0.1:{server.server_port}",output)
        finally:
            server.shutdown()