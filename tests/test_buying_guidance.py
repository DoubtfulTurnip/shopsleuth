"""Plain advice separates reputation, safety, product identity and passive history."""
import io
import unittest
from unittest.mock import patch
from PIL import Image, ImageDraw
from shopsleuth import grades, buying_guidance, domain_context, research, comparison_media

def shopping(score=90,risk="no_known_threat",identity="corroborated",product=None):
    return {"website":{"score":score,"sources":2,"confidence":"Moderate"},"reviews":[],
            "trust":{"link_safety":{"status":risk},"identity":{"status":identity}},
            "product":product or {"applicable":False}}

def advice(data,evidence=()):
    return buying_guidance.assess(data,evidence,grades.assess(data,evidence))

def product(name,gtin="0123456789012",variants=None):
    return {"name":name,"brand":"Fixture","mpn":"AB12","gtin":gtin,"variants":variants or {}}

class GuidanceTests(unittest.TestCase):
    def test_known_threat_and_exact_recall_distinct(self):
        self.assertEqual(advice(shopping(),[{"signals":["verified_threat"]}])["label"],"Avoid this link")
        item={"applicable":True,"listing":{"name":"Fixture kettle"},"score":90,"sources":2}
        self.assertEqual(advice(shopping(product=item),[{"signals":["verified_product_recall"]}])["label"],"Check recall before buying")
    def test_recall_caution_never_overrides_verified_website_threat(self):
        item={"applicable":True,"listing":{"name":"Fixture kettle"}}
        self.assertEqual(advice(shopping(product=item),[{"signals":["verified_product_recall","verified_threat"]}])["label"],"Avoid this link")
    def test_recall_does_not_supplant_security_concern(self):
        item={"applicable":True,"listing":{"name":"Fixture kettle"}}
        self.assertIn("security check",advice(shopping(product=item,risk="possible_concern"),[{"signals":["verified_product_recall"]}])["reason"])
    def test_normal_requires_actual_reputation_and_completed_check(self):
        self.assertEqual(advice(shopping())["level"],"normal")
        self.assertEqual(advice(shopping(risk="unavailable"))["level"],"unknown")
        self.assertEqual(advice(shopping(identity="unknown"))["level"],"unknown")
        self.assertEqual(advice(shopping(product={"applicable":True,"listing":None}))["level"],"unknown")
    def test_merchant_homepage_marketplace_requires_actual_seller_check(self):
        data=shopping()
        data["mode"]="merchant"
        data["merchant"]={"marketplace":{"status":"reported"}}
        self.assertEqual(advice(data)["label"],"Check the actual seller")
        self.assertEqual(advice(data,[{"signals":["verified_threat"]}])["label"],"Avoid this link")
    def test_reviews_and_product_quality_caution_not_scam(self):
        self.assertEqual(advice(shopping(score=42))["level"],"caution")
        item={"applicable":True,"listing":{"name":"Fixture kettle"},"score":42,"sources":2}
        result=advice(shopping(product=item))
        self.assertEqual(result["level"],"caution")
        self.assertIn("product",result["reason"].lower())
        self.assertNotIn("scam",result["reason"].lower())
    def test_domain_age_alone_never_penalizes(self):
        self.assertEqual(advice(shopping(),[{"signals":["recent_domain"]}])["level"],"normal")
        self.assertEqual(advice(shopping(score=None,risk="unavailable",identity="unknown"),[{"signals":["recent_domain"]}])["level"],"unknown")

class VariantTests(unittest.TestCase):
    def test_capacity_and_variant_disagreement_prevents_exact_gtin(self):
        self.assertEqual(research.match(product("Fixture kettle 1.7L"),product("Fixture kettle 1.5L")),"possible")
        self.assertEqual(research.match(product("Fixture kettle 1.7L"),product("Fixture kettle 1700ml")),"exact")
        self.assertEqual(research.match(product("Fixture laptop 128GB"),product("Fixture laptop 256GB")),"possible")
        self.assertEqual(research.match(product("Fixture kettle",variants={"material":"steel"}),product("Fixture kettle")),"possible")
    def test_same_image_is_not_product_identity(self):
        im=Image.new("RGB",(144,144),"#ffffff");draw=ImageDraw.Draw(im)
        draw.rectangle((25,20,95,110),fill="#123456");draw.ellipse((75,65,120,105),fill="#ac4320")
        raw=io.BytesIO();im.save(raw,format="PNG")
        self.assertTrue(comparison_media.similar_image(raw.getvalue(),raw.getvalue()))
        blank=io.BytesIO();Image.new("RGB",(144,144),"white").save(blank,format="PNG")
        self.assertFalse(comparison_media.similar_image(blank.getvalue(),blank.getvalue()))
        self.assertEqual(research.match(product("Fixture kettle 1.5L"),product("Fixture kettle 1.7L")),"possible")

    def test_attach_compares_original_without_storing_original_pixels(self):
        im=Image.new("RGB",(144,144),"white")
        draw=ImageDraw.Draw(im); draw.rectangle((20,20,95,110),fill="#123456")
        draw.ellipse((75,65,120,105),fill="#ac4320")
        raw=io.BytesIO(); im.save(raw,format="PNG")
        original={"url":"https://fixture.example/product","_image_url":"https://fixture.example/original.png"}
        rows=[{"url":"https://alternative.example/product","_image_url":"https://alternative.example/alternative.png"}]
        with patch.object(comparison_media,"normalise",side_effect=lambda link,blocked:link),patch.object(comparison_media,"fetch",side_effect=lambda link,*args,**kwargs:(link,raw.getvalue())) as fetch:
            result=comparison_media.attach(rows,(),{},original=original)
        self.assertEqual(result,[rows[0]["url"]])
        self.assertEqual(fetch.call_count,2)
        self.assertNotIn("thumbnail",original)
        self.assertNotIn("_image_url",original)
        self.assertTrue(rows[0]["similar_image"])
        self.assertIn("thumbnail",rows[0])

class ArchiveTests(unittest.TestCase):
    def test_archive_only_uses_base_domain_and_existing_capture(self):
        snap={"archived_snapshots":{"closest":{"available":True,"timestamp":"20190401000000","status":"200","url":"https://web.archive.org/web/20190401000000/http://www.fixture.co.nz/"}}}
        with patch.object(domain_context,"provider_json",return_value=snap) as provider,patch.object(domain_context,"pinned_ip"):
            rows=domain_context.lookup("archive_context","https://www.fixture.co.nz/product",())
        self.assertIn("2019-04-01",str(rows))
        self.assertNotIn("product",str(provider.call_args))
        self.assertIn("not a registration date",str(rows))
        self.assertFalse(rows[0].get("signals"))
    def test_corporate_registrant_only_compare_explicit_organisation(self):
        row={"roles":["registrant"],"vcardArray":["vcard",[["kind",{},"text","org"],["org",{},"text","Example Holdings Limited"],["email",{},"text","private@example.com"]]]}
        self.assertEqual(domain_context.corporate_registrant({"entities":[row]}),"Example Holdings Limited")
        row["vcardArray"][1][0][3]="individual"
        self.assertIsNone(domain_context.corporate_registrant({"entities":[row]}))
        evidence=[{"source":"Domain registration (RDAP)","facts":[],"_corporate_registrant":"Example Holdings Limited"},
                  {"source":"Merchant website disclosure","merchant_names":["Example Shop Limited"],"facts":[]}]
        domain_context.corporate_comparison(evidence,{})
        self.assertNotIn("_corporate_registrant",evidence[0])
        self.assertIn("different",evidence[0]["facts"][0])
        self.assertNotIn("scam",evidence[0]["facts"][0])
        self.assertNotIn("private@",str(evidence))

    def test_archive_rejects_unrelated_and_private_nested_capture(self):
        for inner in ("https://evil.example/","https://fixture.co.nz/account?token=secret","https://fixture.co.nz/product"):
            snap={"archived_snapshots":{"closest":{"available":True,"timestamp":"20190401000000","status":"200","url":"https://web.archive.org/web/20190401000000/"+inner}}}
            with patch.object(domain_context,"provider_json",return_value=snap):
                self.assertEqual(domain_context.archive_observation("fixture.co.nz"),[])
if __name__=="__main__": unittest.main()
