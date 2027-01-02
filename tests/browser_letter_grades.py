"""Real authenticated browser layout and image privacy checks; synthetic data only."""
import base64,copy,io,json,os,sys,tempfile,threading,time
from pathlib import Path
from cryptography.fernet import Fernet
from PIL import Image,ImageDraw
from playwright.sync_api import expect,sync_playwright
from werkzeug.serving import make_server
from browser_ui import REPORT,SID,CSRF
from shopsleuth.db import connection,enqueue,claim,finish
from shopsleuth.web import create_app
from shopsleuth import grades, buying_guidance

def sample():
    result=copy.deepcopy(REPORT)
    result["shopping"]["mode"]="product"
    result["shopping"]["product"].update(applicable=True,score=92,sources=2,confidence="Moderate")
    result["shopping"]["trust"]={"identity":{"status":"corroborated"},"link_safety":{"status":"no_known_threat"}}
    result["shopping"]["merchant"]={"policies":{"status":"reported","source_level":"retailer"}}
    result["reputation_grades"]=grades.refine(grades.assess(result["shopping"],[]),{"website_grade":"B+","product_grade":"A-"})
    result["ai_explanation"]={"summary":"Independent reviews are generally positive and published business details agree. Check the named seller and refund terms before paying.","evidence_ids":["E1"],"website_grade":"B+","product_grade":"A-"}
    result["ai_status"]="available"
    result["evidence"].append({"source":"Google Web Risk","url":"https://cloud.google.com/web-risk","id":"E2","facts":["The submitted URL did not match the threat categories checked."],"checked":"2026-12-29T00:00:00Z"})
    result["warning_breakdown"]=grades.breakdown(result["shopping"],result["evidence"])
    result["buying_guidance"]=buying_guidance.assess(result["shopping"],result["evidence"],result["reputation_grades"])
    result["shopping"]["listings"][1]["name"]="Example desk lamp"
    first=result["shopping"]["listings"][0]
    first.update(name="Example desk lamp",seller_review_context={"supported":True,"label":"Positive independent ratings","sources":2},shipping_rate="5.00",listed_delivery_total="54.99",delivery_comparison="lower",delivery_saving="15.00",return_days=30)
    result["shopping"]["product"]["listing"].update(shipping_rate="0.00",listed_delivery_total="69.99")
    result["shopping"]["consumer_help"]={"name":"New Zealand Consumer Protection","url":"https://www.consumerprotection.govt.nz/general-help/ways-to-buy-and-pay/online-shopping/report-a-scam","region":"NZ"}
    # Synthetic visual fixture, not a claimed real product picture.
    im=Image.new("RGB",(144,144),"#ede9e4");d=ImageDraw.Draw(im)
    d.rounded_rectangle((30,118,114,128),radius=5,fill="#29394a")
    d.line((75,121,75,47),fill="#29394a",width=7)
    d.polygon([(47,25),(104,25),(121,57),(30,57)],fill="#63a7aa")
    buf=io.BytesIO();im.save(buf,format="PNG")
    first["thumbnail"]=base64.b64encode(buf.getvalue()).decode()
    return result

def run():
    with tempfile.TemporaryDirectory() as temp:
        path=str(Path(temp)/"preview.db")
        app=create_app({"TESTING":True,"DATABASE":path,"APP_URL":"https://app.example",
            "OIDC_ISSUER":"https://auth.example/application/o/shop/","OIDC_CLIENT_ID":"fixture","OIDC_CLIENT_SECRET":"fixture",
            "ALLOWED_GROUPS":None,"OIDC_ALLOWED_MEMBER_GROUPS":("users",),"OIDC_ADMIN_GROUPS":("admins",),
            "SECRET_KEY":"s"*40,"SHOPSLEUTH_SETTINGS_KEY":Fernet.generate_key().decode()})
        with connection(path) as db:
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)",(SID,json.dumps({"owner":"fixture-user","csrf":CSRF,
                "admin_group":"admins","admin_until":int(time.time())+300}),int(time.time())+300))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)",("b"*43,json.dumps({"owner":"other-user","csrf":CSRF}),int(time.time())+300))
        job=enqueue(path,"fixture-user","https://shop.example/products/desk-lamp")
        claim(path)
        result=sample()
        finish(path,job,result)
        route=f"/api/jobs/{job}/thumbnail/0"
        owner=app.test_client();owner.set_cookie("__Host-shopsleuth",SID,secure=True)
        other=app.test_client();other.set_cookie("__Host-shopsleuth","b"*43,secure=True)
        assert owner.get(route).status_code==200
        assert owner.get(route).mimetype=="image/png"
        assert other.get(route).status_code==404
        assert app.test_client().get(route).status_code==401
        report=owner.get(f"/api/jobs/{job}").get_json()["report"]
        assert report["shopping"]["listings"][0]["thumbnail_url"]==route
        assert "thumbnail" not in report["shopping"]["listings"][0]
        server=make_server("127.0.0.1",0,app,ssl_context="adhoc")
        threading.Thread(target=server.serve_forever,daemon=True).start()
        base=f"https://127.0.0.1:{server.server_port}"
        output=Path(os.environ["SHOP_UI_SCREENSHOTS"]);output.mkdir(parents=True,exist_ok=True)
        try:
            with sync_playwright() as p:
                browser=p.chromium.launch(channel="msedge")
                context=browser.new_context(ignore_https_errors=True,viewport={"width":390,"height":844})
                context.add_cookies([{"name":"__Host-shopsleuth","value":SID,"url":base,"secure":True}])
                page=context.new_page();errors=[]
                page.on("pageerror",lambda err:errors.append(str(err)))
                page.goto(base)
                for width in (320,390,1440):
                    page.set_viewport_size({"width":width,"height":844})
                    for mode in ("dark","light"):
                        for palette in ("sage","blue","amber","evergreen","plum"):
                            page.evaluate("([mode,palette])=>{document.documentElement.dataset.palette=palette;if(mode==='light') document.documentElement.dataset.theme=mode;else delete document.documentElement.dataset.theme}",[mode,palette])
                            page.evaluate("data=>showReport(data,null)",report)
                            expect(page.locator(".grade-letter")).to_have_text(["B+","A-"])
                            expect(page.locator(".buying-guidance")).to_have_attribute("data-level","normal")
                            assert page.locator(".buying-guidance").bounding_box()["y"] < page.locator(".reputation-grades").bounding_box()["y"]
                            expect(page.get_by_text("Website reputation",exact=True)).to_be_visible()
                            expect(page.get_by_text("Product reputation",exact=True)).to_be_visible()
                            expect(page.locator(".grade-meta").first).to_contain_text("Confidence: Moderate")
                            expect(page.get_by_role("heading",name="AI assessment")).to_be_visible()
                            expect(page.locator(".warning-bar")).to_have_count(6)
                            expect(page.get_by_text("View all sources",exact=True)).to_be_visible()
                            expect(page.get_by_text("Sources reviewed",exact=True)).to_be_hidden()
                            expect(page.locator(".value-media img")).to_be_visible()
                            expect(page.get_by_text("Worldwide alternatives",exact=True)).to_be_visible()
                            expect(page.locator(".value-section").get_by_text("Subtotal saving NZD 15.00",exact=True)).to_be_visible()
                            expect(page.locator(".value-section").get_by_text("Item + listed delivery: NZD 54.99",exact=True)).to_be_visible()
                            expect(page.get_by_text("Already paid and worried?",exact=True)).to_be_hidden()
                            expect(page.get_by_text("Different currency; saving not confirmed.",exact=True)).to_be_visible()
                            page.locator(".value-media img").evaluate("img=>img.scrollIntoView()")
                            expect(page.locator(".value-media img")).to_have_js_property("complete",True)
                            assert page.locator(".value-media img").evaluate("img=>img.naturalWidth")>0
                            assert page.evaluate("document.documentElement.scrollWidth===innerWidth"),(width,mode,palette)
                            assert page.locator(".value-section").bounding_box()["y"] < page.locator(".shopping-details").bounding_box()["y"]
                            if palette in ("sage","plum"):
                                page.locator("#report").screenshot(path=str(output/f"grade-{width}-{mode}-{palette}.png"),animations="disabled")
                            page.get_by_text("View all sources",exact=True).click()
                            expect(page.get_by_text("Sources reviewed",exact=True)).to_be_visible()
                            assert page.locator(".evidence-id").count()==0
                crossborder=copy.deepcopy(report)
                crossborder["shopping"]["listings"][0].pop("delivery_comparison",None)
                crossborder["shopping"]["listings"][0].pop("delivery_saving",None)
                page.evaluate("data=>showReport(data,null)",crossborder)
                expect(page.locator(".value-section").get_by_text("Listed delivery totals do not include any unconfirmed taxes, import duties or checkout charges.",exact=True)).to_be_visible()
                expect(page.locator(".value-section").get_by_text("Subtotal saving",exact=False)).to_have_count(0)
                higher=copy.deepcopy(report)
                higher["shopping"]["listings"][0].update(delivery_comparison="higher",delivery_saving=None,listed_delivery_total="94.99")
                higher["shopping"]["price_history"]=[{"currency":"NZD","price":"89.99","observed_at":1798000000,"retailer":"shop.example"},{"currency":"NZD","price":"69.99","observed_at":1798086400,"retailer":"shop.example"}]
                higher["shopping"]["price_history_summary"]={"count":2,"currency":"NZD","direction":"lower","change":"20.00","minimum":"69.99","maximum":"89.99"}
                higher["shopping"]["reviews"][0].update(count_kind="reviews",source_kind="review_publisher",sample_count=4,dated_count=3,recent_count=2,recurring_topics=["delivery"])
                page.evaluate("data=>showReport(data,null)",higher)
                expect(page.locator(".value-section").get_by_text("Subtotal saving",exact=False)).to_have_count(0)
                expect(page.locator(".value-section").get_by_text("Example desk lamp",exact=True)).to_have_count(1)
                page.get_by_text("View all sources",exact=True).click()
                expect(page.get_by_text("Already paid and worried?",exact=True)).to_be_visible()
                expect(page.get_by_text("Listed price lower by NZD 20.00 since your first observation.",exact=True)).to_be_visible()
                expect(page.get_by_text("4 distinct excerpts read; 3 dated, 2 within the past year. Not the aggregate sample.",exact=True)).to_be_visible()
                page.locator("#report").screenshot(path=str(output/"delivery-higher-and-sources.png"),animations="disabled")
                # Reproduce live JB Hi-Fi result: a directly read manufacturer
                # page without a price, plus a separately unverified retailer lead.
                incomplete=copy.deepcopy(report)
                incomplete["shopping"]["product"]["listing"]=None
                incomplete["shopping"]["listings"]=[{"name":"Example kettle - matte black","retailer":"maker.example","url":"https://maker.example/kettle","candidate":True,"price":None,"currency":None,"region":"unknown"}]
                incomplete["shopping"]["offers"]=[]
                incomplete["shopping"]["possible_matches"]=[{"title":"Example kettle at independent shop","retailer":"other.example","url":"https://other.example/kettle","reason":"Search reference only; price and exact match unverified."}]
                incomplete["reputation_grades"]=grades.refine(grades.assess(incomplete["shopping"],[]),None)
                incomplete["ai_explanation"]=None
                incomplete["warning_breakdown"]=grades.breakdown(incomplete["shopping"],incomplete["evidence"])
                incomplete["buying_guidance"]=buying_guidance.assess(incomplete["shopping"],incomplete["evidence"],incomplete["reputation_grades"])
                page.evaluate("data=>showReport(data,null)",incomplete)
                expect(page.locator(".value-section").get_by_text("Example kettle - matte black",exact=True)).to_be_visible(timeout=2500)
                expect(page.locator(".value-section").get_by_text("Price not confirmed",exact=True)).to_be_visible()
                expect(page.locator(".value-section").get_by_text("Example kettle at independent shop",exact=True)).to_be_visible()
                expect(page.locator(".value-section").get_by_text("Listed saving",exact=False)).to_have_count(0)
                assert not page.locator(".shopping-details").evaluate("element=>element.open")
                page.locator("#report").screenshot(path=str(output/"unpriced-candidate.png"),animations="disabled")
                page.set_viewport_size({"width":390,"height":844})
                assert page.evaluate("document.documentElement.scrollWidth===innerWidth")
                expect(page.locator(".value-section").get_by_text("Price not confirmed",exact=True)).to_be_visible()
                page.evaluate("delete document.documentElement.dataset.theme")
                page.locator("#report").screenshot(path=str(output/"unpriced-candidate-mobile.png"),animations="disabled")
                page.set_viewport_size({"width":1440,"height":844})
                risk=copy.deepcopy(report);risk["shopping"]["product"]["listing"]=None; risk["reputation_grades"]=grades.refine(grades.assess({**risk["shopping"],"trust":{"link_safety":{"status":"known_threat"}}},[]),None)
                risk["recommendation"]="Avoid";risk["summary"]="A known-dangerous-link check flagged the address."
                risk["evidence"][-1]["signals"]=["verified_threat"]
                risk["evidence"][-1]["facts"]=["The submitted URL matched: malware."]
                risk["warning_breakdown"]=grades.breakdown(risk["shopping"],risk["evidence"])
                risk["buying_guidance"]=buying_guidance.assess(risk["shopping"],risk["evidence"],risk["reputation_grades"])
                page.evaluate("data=>showReport(data,null)",risk)
                expect(page.locator(".grade-letter")).to_have_text(["F","-"])
                expect(page.locator(".buying-guidance")).to_have_attribute("data-level","avoid")
                expect(page.get_by_role("heading",name="AI assessment")).to_have_count(0)
                expect(page.locator(".value-section")).to_have_count(0)
                expect(page.locator(".warning-bar").filter(has_text="Malware")).to_have_attribute("data-level","high")
                page.locator("#report").screenshot(path=str(output/"danger.png"),animations="disabled")
                unknown=copy.deepcopy(report);unknown["shopping"]["website"]={};unknown["shopping"]["product"]={"applicable":True,"listing":None};unknown["reputation_grades"]=grades.refine(grades.assess(unknown["shopping"],[]),None)
                unknown["ai_explanation"]=None;unknown["ai_status"]="unavailable"
                unknown["warning_breakdown"]=grades.breakdown(unknown["shopping"],unknown["evidence"])
                unknown["buying_guidance"]=buying_guidance.assess(unknown["shopping"],unknown["evidence"],unknown["reputation_grades"])
                page.evaluate("data=>showReport(data,null)",unknown)
                expect(page.locator(".grade-letter")).to_have_text(["-","-"])
                expect(page.locator(".buying-guidance")).to_have_attribute("data-level","unknown")
                expect(page.locator(".grade-copy h3").filter(has_text="Not enough information")).to_be_visible()
                page.locator("#report").screenshot(path=str(output/"unknown.png"),animations="disabled")
                homepage=copy.deepcopy(report)
                homepage["shopping"]["mode"]="merchant"
                homepage["shopping"]["product"]["applicable"]=False
                homepage["reputation_grades"]=grades.refine(grades.assess(homepage["shopping"],[]),{"website_grade":"B+"})
                homepage["ai_explanation"]=None
                homepage["warning_breakdown"]=grades.breakdown(homepage["shopping"],homepage["evidence"])
                homepage["buying_guidance"]=buying_guidance.assess(homepage["shopping"],homepage["evidence"],homepage["reputation_grades"])
                page.evaluate("data=>showReport(data,null)",homepage)
                expect(page.locator(".grade-letter")).to_have_text("B+")
                expect(page.get_by_text("Product reputation",exact=True)).to_have_count(0)
                expect(page.get_by_text("Product reviews",exact=True)).to_have_count(0)
                page.locator("#report").screenshot(path=str(output/"homepage.png"),animations="disabled")
                marketplace=copy.deepcopy(homepage)
                marketplace["shopping"]["merchant"]["marketplace"]={"status":"reported"}
                marketplace["shopping"]["product"]={"applicable":False,"listing":None}
                marketplace["buying_guidance"]=buying_guidance.assess(marketplace["shopping"],marketplace["evidence"],marketplace["reputation_grades"])
                page.evaluate("data=>showReport(data,null)",marketplace)
                expect(page.locator(".buying-guidance")).to_have_attribute("data-level","unknown")
                expect(page.locator(".buying-guidance")).to_contain_text("Check the actual seller")
                page.locator("#report").screenshot(path=str(output/"marketplace-homepage.png"),animations="disabled")
                specific=copy.deepcopy(homepage)
                specific["shopping"]["website"]={"sources":1,"score":None}
                specific["shopping"]["reviews"]=[{"kind":"website","rating":2.5,"count":70,"topics":["refunds"],"recurring_higher_rated_topics":["delivery"],"source_host":"nz.trustpilot.com","url":"https://nz.trustpilot.com/review/shop.example"}]
                specific["reputation_grades"]=grades.refine(grades.assess(specific["shopping"],[]),None)
                from shopsleuth import findings, trust
                specific["research_summary"]=findings.summary(specific["shopping"],specific["evidence"],specific["reputation_grades"])
                specific["warning_breakdown"]=grades.breakdown(specific["shopping"],specific["evidence"])
                specific["buying_guidance"]=buying_guidance.assess(specific["shopping"],specific["evidence"],specific["reputation_grades"])
                specific["shopping"]["advice"]=trust.next_step(specific["shopping"],set())
                page.set_viewport_size({"width":390,"height":844})
                page.evaluate("data=>showReport(data,null)",specific)
                expect(page.locator(".grade-letter")).to_have_text("D")
                expect(page.locator(".grade-observation")).to_contain_text("Trustpilot: 2.5/5 from 70")
                expect(page.locator(".grade-review")).to_contain_text("Trustpilot publishes 2.5/5 from 70")
                expect(page.locator(".grade-review")).to_contain_text("Higher-rated excerpts repeatedly mention delivery")
                expect(page.locator(".warning-bar").filter(has_text="Customer experience")).to_contain_text("mostly negative")
                assert page.evaluate("document.documentElement.scrollWidth===innerWidth")
                page.locator("#report").screenshot(path=str(output/"specific-low-review.png"),animations="disabled")
                directory_sample=copy.deepcopy(specific)
                directory_sample["shopping"]["reviews"]=[{"kind":"website","rating":1.9,"count":26,"source_host":"ratingfacts.com","source_kind":"rating_directory","url":"https://ratingfacts.com/reviews/shop.example"}]
                directory_sample["reputation_grades"]=grades.refine(grades.assess(directory_sample["shopping"],[]),None)
                directory_sample["research_summary"]=findings.summary(directory_sample["shopping"],directory_sample["evidence"],directory_sample["reputation_grades"])
                directory_sample["warning_breakdown"]=grades.breakdown(directory_sample["shopping"],directory_sample["evidence"])
                directory_sample["buying_guidance"]=buying_guidance.assess(directory_sample["shopping"],directory_sample["evidence"],directory_sample["reputation_grades"])
                page.evaluate("data=>showReport(data,null)",directory_sample)
                expect(page.locator(".grade-letter")).to_have_text("E")
                expect(page.locator(".grade-observation")).to_contain_text("sample unverified")
                expect(page.locator(".grade-review")).to_contain_text("may republish")
                assert page.evaluate("document.documentElement.scrollWidth===innerWidth")
                page.locator("#report").screenshot(path=str(output/"rating-directory-review.png"),animations="disabled")
                recall=copy.deepcopy(report)
                recall["evidence"].append({"id":"E7","source":"Product Safety New Zealand (MBIE)","url":"https://www.productsafety.govt.nz/recalls/cygnett-magslim-5k-power-bank-black","signals":["verified_product_recall"],"facts":["Synthetic fixture: barcode matches, unit unknown."]})
                recall["reputation_grades"]=grades.refine(grades.assess(recall["shopping"],recall["evidence"]),None)
                recall["buying_guidance"]=buying_guidance.assess(recall["shopping"],recall["evidence"],recall["reputation_grades"])
                recall["research_summary"]=findings.summary(recall["shopping"],recall["evidence"],recall["reputation_grades"])
                recall["warning_breakdown"]=grades.breakdown(recall["shopping"],recall["evidence"])
                for width in (390,1440):
                    page.set_viewport_size({"width":width,"height":844})
                    page.evaluate("data=>showReport(data,null)",recall)
                    expect(page.locator(".grade-letter")).to_have_text(["B","E"])
                    expect(page.locator(".buying-guidance")).to_have_attribute("data-level","caution")
                    expect(page.locator(".buying-guidance")).to_contain_text("Check recall before buying")
                    expect(page.locator(".buying-guidance a")).to_have_attribute("href",recall["evidence"][-1]["url"])
                    expect(page.locator(".grade-review")).to_contain_text("affected units are not confirmed")
                    assert page.evaluate("document.documentElement.scrollWidth===innerWidth")
                    page.locator("#report").screenshot(path=str(output/f"recall-warning-{width}.png"),animations="disabled")
                legacy=copy.deepcopy(recall)
                legacy["reputation_grades"]["product"].update(grade="F",label="Recall match",meaning="An official recall matches this product")
                legacy["buying_guidance"]={"level":"avoid","label":"Avoid this product","reason":"Old scope wording"}
                page.evaluate("data=>showReport(data,null)",legacy)
                expect(page.locator(".grade-letter")).to_have_text(["B","E"])
                expect(page.locator(".buying-guidance")).to_have_attribute("data-level","caution")
                expect(page.locator(".grade-review")).to_contain_text("affected units are not confirmed")
                legacy["shopping"]["trust"]["link_safety"]["status"]="possible_concern"
                legacy["reputation_grades"]["website"].update(grade="E",label="Serious security warning")
                legacy["research_summary"]="A security check raised a serious concern about this website. Verify the shop independently before entering payment or login details."
                page.evaluate("data=>showReport(data,null)",legacy)
                expect(page.locator(".grade-review")).to_contain_text("Verify the shop independently before entering payment or login details")
                expect(page.locator(".buying-guidance")).to_contain_text("website security concern")
                expect(page.locator(".buying-guidance a")).to_have_attribute("href",legacy["evidence"][-1]["url"])
                historical=copy.deepcopy(report)
                historical.pop("reputation_grades")
                historical["buying_grade"]={"grade":"A","label":"Old evidence grade"}
                historical["ai_explanation"]=None
                page.evaluate("data=>showReport(data,null)",historical)
                expect(page.locator(".grade-letter")).to_have_count(0)
                expect(page.get_by_text("This older report predates separate website and product ratings.",exact=False)).to_be_visible()
                assert not errors,errors
                browser.close()
        finally: server.shutdown()
    print("30 report layouts, owner-only thumbnails, safety and unknown states passed")
if __name__=="__main__": run()
