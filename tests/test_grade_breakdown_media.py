from unittest import TestCase
from unittest.mock import patch
import io
from PIL import Image
from shopsleuth import grades, research, comparison_media

class BreakdownTests(TestCase):
    def test_malware_warning_does_not_mean_phishing_or_scam(self):
        rows=grades.breakdown({"trust":{},"website":{},"product":{"applicable":False}},
            [{"source":"URLhaus active malware feed","signals":["verified_threat"],"facts":["This exact link is in the downloaded recent active malware list."]}])
        lookup={r["name"]:r for r in rows}
        self.assertEqual(lookup["Malware"]["level"],"high")
        self.assertEqual(lookup["Phishing"]["level"],"unknown")
        self.assertEqual(lookup["Shop / scam indicators"]["level"],"unknown")
    def test_no_match_is_not_a_safe_or_numeric_probability(self):
        rows=grades.breakdown({"trust":{},"website":{},"product":{"applicable":False}},
            [{"source":"Google Web Risk","signals":[],"facts":["The submitted URL did not match the threat categories checked."]}])
        self.assertEqual(rows[0]["label"],"No known match")
        self.assertEqual(rows[0]["level"],"low")
        self.assertNotIn("score",rows[0])

class ThumbnailTests(TestCase):
    def test_same_publisher_raster_and_no_redirect(self):
        raw=io.BytesIO()
        Image.new("RGB",(64,64),"blue").save(raw,"PNG")
        rows=[{"url":"https://shop.example/item/lamp","_image_url":"https://images.shop.example/images/lamp.png","price":"20","currency":"NZD","listed_saving":"10"}]
        with patch.object(comparison_media,"fetch",return_value=(rows[0]["_image_url"],raw.getvalue())) as fetch:
            comparison_media.attach(rows,(),{},limit=1)
        self.assertIn("thumbnail",rows[0])
        self.assertNotIn("_image_url",rows[0])
        self.assertFalse(fetch.call_args.kwargs["allow_redirects"])
    def test_no_untrusted_or_tracking_request(self):
        rows=[{"url":"https://shop.example/item/lamp","_image_url":"https://tracker.example/pixel.png"},
              {"url":"https://shop.example/item/lamp","_image_url":"https://shop.example/a.png?session=secret"}]
        with patch.object(comparison_media,"fetch") as f:
            comparison_media.attach(rows,(),{})
        f.assert_not_called()
        self.assertTrue(all("_image_url" not in r for r in rows))

    def test_select_first_same_publisher_raster_from_alternative_metadata(self):
        from bs4 import BeautifulSoup
        from shopsleuth import classification
        row={"name":"Example kettle","brand":"Example","image":[
             "https://tracker.example/pixel.png","https://images.shop.example/kettle.webp"]}
        with patch.object(classification,"ordinary_product",return_value=True):
            result=research.product(BeautifulSoup("<html></html>","html.parser"),
                "https://shop.example/products/kettle",selected=(row,"schema"))
        self.assertEqual(result["_image_url"],"https://images.shop.example/kettle.webp")

class AlternativeSellerTests(TestCase):
    def test_one_review_publisher_is_not_reputable_seller_certificate(self):
        listing={"url":"https://alternative.example/item/lamp","listed_saving":"12.00"}
        lead={"url":"https://reviews.example/alternative.example","title":"alternative.example reviews","snippet":""}
        vote={"kind":"website","source_host":"reviews.example","url":lead["url"],"rating":4.6,"count":100}
        with patch.object(research.searx,"enabled",return_value=True), patch.object(research,"query_links",return_value=[lead]), patch.object(research,"_verify",return_value=vote):
            rows=research.compare_seller_reviews([listing],"https://original.example/item/lamp",(),{})
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["source"],"Alternative seller review context")
        self.assertFalse(listing["seller_review_context"]["supported"])

class OwnerThumbnailTests(TestCase):
    def test_thumbnail_is_owner_only_and_never_inline_report_payload(self):
        import base64,json,tempfile,time
        from pathlib import Path
        from cryptography.fernet import Fernet
        from shopsleuth.db import connection,enqueue,claim,finish
        from shopsleuth.web import create_app
        with tempfile.TemporaryDirectory() as tmp:
            dbpath=str(Path(tmp)/"test.db")
            app=create_app({"TESTING":True,"DATABASE":dbpath,"APP_URL":"https://app.example",
                "OIDC_ISSUER":"https://auth.example/application/o/shop/","OIDC_CLIENT_ID":"fixture","OIDC_CLIENT_SECRET":"fixture",
                "ALLOWED_GROUPS":None,"OIDC_ALLOWED_MEMBER_GROUPS":("users",),"OIDC_ADMIN_GROUPS":("admins",),
                "SECRET_KEY":"s"*40,"SHOPSLEUTH_SETTINGS_KEY":Fernet.generate_key().decode()})
            with connection(dbpath) as db:
                for sid,owner in (("a"*43,"owner-a"),("b"*43,"owner-b")):
                    db.execute("INSERT INTO sessions VALUES (?,?,?)",(sid,json.dumps({"owner":owner,"csrf":"csrf"}),int(time.time())+300))
            job=enqueue(dbpath,"owner-a","https://shop.example/products/lamp")
            claim(dbpath)
            raw=io.BytesIO();Image.new("RGB",(64,64),"red").save(raw,"PNG")
            png=raw.getvalue()
            finish(dbpath,job,{"recommendation":"Insufficient information","shopping":{"product":{},"listings":[{"thumbnail":base64.b64encode(png).decode()}]},"evidence":[]})
            route=f"/api/jobs/{job}/thumbnail/0"
            a=app.test_client();a.set_cookie("__Host-shopsleuth","a"*43,secure=True)
            b=app.test_client();b.set_cookie("__Host-shopsleuth","b"*43,secure=True)
            self.assertEqual(a.get(route).data,png)
            self.assertEqual(a.get(route).headers["Cache-Control"],"no-store")
            self.assertEqual(b.get(route).status_code,404)
            self.assertEqual(app.test_client().get(route).status_code,401)
            item=a.get(f"/api/jobs/{job}").get_json()["report"]["shopping"]["listings"][0]
            self.assertEqual(item,{"thumbnail_url":route})
