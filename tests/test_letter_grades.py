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
    def test_no_reputation_evidence_is_unrated_even_when_identity_corroborated(self):
        for identity in ("unknown","corroborated"):
            found=grades.assess(report(identity,"no_known_threat",None,0,True),[])
            self.assertIsNone(found["website"]["grade"])
            self.assertIsNone(found["product"])

    def test_single_rating_measures_reputation_not_coverage(self):
        for stars,expected in ((4.5,"A"),(2.1,"D")):
            data=report(count=1)
            data["reviews"]=[{"kind":"website","rating":stars,"count":100,"source_host":"review.example"}]
            rated=grades.assess(data,[])["website"]
            self.assertEqual(rated["grade"],expected)
            self.assertEqual(rated["confidence"],"Low")
            self.assertEqual(rated["sources"],1)

    def test_product_and_website_grades_are_independent(self):
        data=report("corroborated","no_known_threat",92,3,True)
        data["product"]={"applicable":True,"listing":{"name":"Test lamp"},"score":42,"sources":2,"confidence":"Moderate"}
        grades_found=grades.assess(data,[])
        self.assertEqual(grades_found["website"]["grade"],"A")
        self.assertEqual(grades_found["product"]["grade"],"D")
        data["product"]["listing"]=None
        self.assertIsNone(grades.assess(data,[])["product"]["grade"])

    def test_single_identified_product_rating_does_not_grade_website(self):
        data=report()
        data["product"]={"applicable":True,"listing":{"name":"Test lamp"},"sources":1}
        data["reviews"]=[{"kind":"product","rating":4.5,"count":30,"source_host":"review.example"}]
        result=grades.assess(data,[])
        self.assertIsNone(result["website"]["grade"])
        self.assertEqual(result["product"]["grade"],"A")
        self.assertEqual(result["product"]["confidence"],"Low")

    def test_product_review_bar_does_not_rate_unconfirmed_original(self):
        data=report()
        data["product"]={"applicable":True,"listing":None,"score":90,"sources":2}
        result={r["name"]:r for r in grades.breakdown(data,[])}
        self.assertEqual(result["Product reviews"]["level"],"unknown")

    def test_non_reputation_signals_never_rate_a_shop(self):
        data=report("corroborated","no_known_threat",None,0,True)
        self.assertIsNone(grades.assess(data,[{"signals":["recent_domain","merchant_directory_match","registry_domain_match"]}])["website"]["grade"])

    def test_known_danger_does_not_rate_unidentified_product(self):
        data=report("corroborated","known_threat",96,3,True)
        data["product"]={"applicable":True,"listing":None,"score":90,"sources":2}
        result=grades.assess(data,[{"signals":["verified_threat"]}])
        self.assertEqual(result["website"]["grade"],"F")
        self.assertIsNone(result["product"]["grade"])

    def test_exact_recall_affects_product_only(self):
        data=report("corroborated","no_known_threat",92,3,True)
        data["product"]={"applicable":True,"listing":{"name":"Test lamp"},"score":90,"sources":2}
        result=grades.assess(data,[{"signals":["verified_product_recall"]}])
        self.assertEqual(result["website"]["grade"],"A")
        self.assertEqual(result["product"]["grade"],"E")
        self.assertEqual(result["product"]["allowed"],["E"])
        self.assertIn("applicability is not established", result["product"]["meaning"])

    def test_barcode_warning_is_fixed_and_does_not_implicate_website(self):
        data=report("corroborated","no_known_threat",92,3,True)
        data["product"]={"applicable":True,"listing":{"name":"Test lamp"}}
        evidence=[{"signals":["verified_product_recall"]}]
        base=grades.assess(data,evidence)
        refined=grades.refine(base,{"product_grade":"F"})
        self.assertEqual(refined["product"]["grade"],"E")
        self.assertEqual(refined["website"]["grade"],"A")
    def test_unknown_product_cannot_borrow_candidate_reputation_or_recall(self):
        data=report()
        data["product"]={"applicable":True,"listing":None,"score":95,"sources":2}
        data["listings"]=[{"candidate":True,"name":"Other lamp"}]
        self.assertIsNone(grades.assess(data,[{"signals":["verified_product_recall"]}])["product"]["grade"])

    def test_conflicting_identity_warning_not_proof_of_fraud(self):
        data=report("conflicting","no_known_threat",92,3,True)
        grade=grades.assess(data,[])["website"]
        self.assertEqual(grade["grade"],"D")
        self.assertNotIn("scam", grade["meaning"].lower())
        self.assertEqual(grade["allowed"],["D"])

    def test_ai_can_refine_only_each_approved_grade(self):
        data=report(score=85,count=2)
        data["product"]={"applicable":True,"listing":{"name":"Test lamp"},"score":60,"sources":2}
        base=grades.assess(data,[])
        result=grades.refine(base,{"website_grade":"B+","product_grade":"C-"})
        self.assertEqual(result["website"]["grade"],"B+")
        self.assertEqual(result["product"]["grade"],"C-")
        rejected=grades.refine(base,{"website_grade":"A+","product_grade":"F"})
        self.assertEqual(rejected["website"]["grade"],"B")
        self.assertEqual(rejected["product"]["grade"],"C")
        self.assertIsNone(grades.refine(grades.assess(report(),[]),{"website_grade":"F"})["website"]["grade"])

    def test_forum_anecdotes_never_rate_without_corroboration(self):
        self.assertIsNone(grades.assess(report(),[{"source":"Public community discussion","facts":["Unverified experience."],"signals":[]}])["website"]["grade"])

    def test_grade_response_schema_rejects_arbitrary_or_missing_grade(self):
        evidence=[{"id":"E1","facts":["fixture"]}]
        allowed={"website_grade":["B-","B","B+"],"product_grade":["unrated"]}
        good='{"summary":"Read the buyer terms.","evidence_ids":["E1"],"website_grade":"B+","product_grade":"unrated"}'
        self.assertEqual(sources._validated_explanation(good,evidence,allowed)["website_grade"],"B+")
        self.assertIsNone(sources._validated_explanation(good.replace("B+","A+"),evidence,allowed))
        self.assertIsNone(sources._validated_explanation(good.replace("unrated","F"),evidence,allowed))
        self.assertIsNone(sources._validated_explanation(good.replace(',"product_grade":"unrated"',''),evidence,allowed))
        self.assertIsNone(sources._validated_explanation(good.replace("Read the buyer terms.","This is definitely safe."),evidence,allowed))
        self.assertIsNone(sources._validated_explanation(good.replace("Read the buyer terms.","There is a 12% risk."),evidence,allowed))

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
