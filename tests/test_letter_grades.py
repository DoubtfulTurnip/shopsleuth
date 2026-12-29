"""The grade is a buying assessment, never a probability or a fraud allegation."""
import unittest
from unittest.mock import patch
from shopsleuth import grades, research, sources

def report(identity="unknown", risk="unavailable", score=None, count=0, policies=False):
    return {"trust":{"identity":{"status":identity},"link_safety":{"status":risk}},
            "website":{"score":score,"sources":count,"confidence":"Moderate"},
            "product":{"applicable":False},"reviews":[],
            "merchant":{"policies":{"source_level":"retailer" if policies else "", "status":"reported" if policies else "unknown"}}}

class GradeTests(unittest.TestCase):
    def test_clean_security_alone_cannot_rate_shop(self):
        self.assertIsNone(grades.assess(report(risk="no_known_threat"), [])["grade"])
    def test_proven_threat_overrides_good_reviews(self):
        r=report("corroborated","known_threat",96,3,True)
        self.assertEqual(grades.assess(r,[{"signals":["verified_threat"]}])["grade"],"F")
    def test_grade_requires_multiple_distinct_dimensions(self):
        r=report("corroborated","no_known_threat",92,3,True)
        self.assertEqual(grades.assess(r,[])["grade"],"A")
        self.assertNotEqual(grades.assess(report("unknown","no_known_threat",92,3,True),[])["grade"],"A")
    def test_safety_and_missing_product_cannot_be_overruled(self):
        r=report("corroborated","no_known_threat",92,3,True)
        r["product"]={"applicable":True,"listing":None}
        self.assertEqual(grades.assess(r,[])["grade"],"C")
        self.assertEqual(grades.assess(r,[{"signals":["verified_product_recall"]}])["grade"],"E")
    def test_marketplace_platform_rating_does_not_verify_item_seller(self):
        r=report("corroborated","no_known_threat",92,3,True)
        r["product"]={"applicable":True,"listing":{"listing_context":{"marketplace":True,"seller":"Seller A"}},"score":90,"sources":2}
        self.assertEqual(grades.assess(r,[])["grade"],"C")
    def test_ai_can_refine_only_approved_grade(self):
        base=grades.assess(report("corroborated","no_known_threat",85,2,True),[])
        self.assertEqual(grades.refine(base,{"grade":"B+"})["grade"],"B+")
        self.assertEqual(grades.refine(base,{"grade":"A+"})["grade"],"B")
        self.assertEqual(grades.refine(grades.assess(report(),[]),{"grade":"F"})["grade"],None)
    def test_forum_anecdotes_never_rate_without_corroboration(self):
        self.assertIsNone(grades.assess(report(),[{"source":"Public community discussion","facts":["Unverified experience."],"signals":[]}])["grade"])
    def test_grade_response_schema_rejects_arbitrary_grade(self):
        evidence=[{"id":"E1","facts":["fixture"]}]
        self.assertEqual(sources._validated_explanation('{"summary":"Read the buyer terms.","evidence_ids":["E1"],"grade":"B+"}',evidence,["B-","B","B+"])["grade"],"B+")
        self.assertIsNone(sources._validated_explanation('{"summary":"Shop is perfect.","evidence_ids":["E1"],"grade":"A+"}',evidence,["B-","B","B+"]))
        self.assertIsNone(sources._validated_explanation('{"summary":"This is definitely safe.","evidence_ids":["E1"],"grade":"B+"}',evidence,["B-","B","B+"]))
        self.assertIsNone(sources._validated_explanation('{"summary":"There is a 12% risk.","evidence_ids":["E1"],"grade":"B+"}',evidence,["B-","B","B+"]))

class CommunityResearchTests(unittest.TestCase):
    @patch.object(research.searx,"enabled",return_value=True)
    @patch.object(research,"normalise",side_effect=lambda url,*args:url)
    @patch.object(research,"query_links",return_value=[
        {"url":"https://www.reddit.com/r/shopping/comments/abc123/example_shop/","title":"Example shop","snippet":"shop.example"},
        {"url":"https://evil.example/r/shopping/comments/abc123/example_shop/","title":"shop.example","snippet":""}])
    @patch.object(research,"fetch",return_value=("https://www.reddit.com/r/shopping/comments/abc123/example_shop/",
        b'<html><title>Buying from shop.example</title><meta property="og:description" content="I had delivery trouble with shop.example. Contact me via person@example.net"></html>'))
    def test_forum_reads_only_public_exact_domain_discussion(self,fetch,query,norm,enabled):
        rows=research.collect_discussions("https://shop.example/",(),{})
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["source"],"Public community discussion")
        self.assertIn("delivery trouble"," ".join(rows[0]["facts"]))
        self.assertNotIn("person@example.net"," ".join(rows[0]["facts"]))
        self.assertFalse(rows[0].get("signals"))
        fetch.assert_called_once()
        self.assertEqual(query.call_args.args[0], '"shop.example" site:reddit.com/r/')

    def test_domain_discussion_lookup_on_refused_public_product_but_not_sensitive_or_private(self):
        from shopsleuth import investigate, merchant
        public="https://shop.example/products/example-kettle-matte-black"
        for url,private,expected in ((public,False,True),(public,True,False),
                                    ("https://shop.example/products/adult-example",False,False)):
            with self.subTest(url=url,private=private), patch.object(investigate,"site",side_effect=investigate.FetchFailure("HTTP 429")), \
                    patch.object(research,"collect",return_value=([],[],[],[],[])), \
                    patch.object(research,"discover_unconfirmed",return_value=([],None,[],[])), \
                    patch.object(merchant,"collect",return_value=[]), \
                    patch.object(research,"collect_discussions",return_value=[]) as discussions:
                options={"seal_intake":lambda:(None,True,False)} if private else {}
                investigate.investigate(url,(),settings={"SHOPSLEUTH_SEARXNG_ENABLED":"1"},**options)
                self.assertEqual(discussions.called,expected)

if __name__=="__main__": unittest.main()
