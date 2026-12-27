from unittest import TestCase
from shopsleuth import trust

class TrustDimensionsTests(TestCase):
    def test_missing_registration_and_mixed_reviews_do_not_imply_threat(self):
        rows=[{"id":"E1","source":"Google Web Risk","signals":[]}]
        merchant={"identity":{"status":"unknown","evidence_ids":[]},"registration":{"status":"no_eligible_details"}}
        report=trust.assessment(rows,merchant,{"score":51,"sources":2,"label":"Mixed"})
        self.assertEqual(report["identity"]["status"],"unknown")
        self.assertEqual(report["link_safety"]["status"],"no_known_threat")
        self.assertEqual(report["customer_experience"]["score"],51)
        self.assertIn("not evidence of a scam",report["identity"]["detail"])

    def test_corroboration_and_threat_remain_distinct(self):
        rows=[{"id":"E1","signals":["registry_domain_match"]},{"id":"E2","signals":["verified_threat"]}]
        report=trust.assessment(rows,{"identity":{"status":"reported","evidence_ids":["E1"]}},{"score":99})
        self.assertEqual(report["identity"]["status"],"corroborated")
        self.assertEqual(report["link_safety"]["status"],"known_threat")
        self.assertIn("does not guarantee",report["identity"]["detail"])

    def test_conflicts_override_registry_and_bare_history_is_not_corroboration(self):
        rows=[{"id":"E1","signals":["registry_domain_match"]}]
        merchant={"identity":{"status":"conflicting","evidence_ids":["E2"]}}
        self.assertEqual(trust.assessment(rows,merchant,{} )["identity"]["status"],"conflicting")
        merchant={"identity":{"status":"unknown"},"history":{"status":"reported","evidence_ids":["E3"]}}
        r=trust.assessment([],merchant,{})
        self.assertEqual(r["identity"]["status"],"unknown")
        self.assertEqual(r["link_safety"]["status"],"unavailable")
        self.assertEqual(r["identity"]["evidence_ids"],["E3"])

    def test_unverified_history_urlscan_dns_not_safety_evidence(self):
        rows=[{"id":"E1","source":"urlscan.io previous scan records","signals":[]},
              {"id":"E2","source":"Public DNS context","signals":[]}]
        self.assertEqual(trust.assessment(rows,{},{} )["link_safety"]["status"],"unavailable")

    def test_indexed_operator_is_useful_but_never_identity_confirmation(self):
        rows=[{"id":"E4","source":"Unverified merchant identity lead","signals":[],
               "facts":["A search index suggests a possible relationship with operator.example. The underlying page was not verified."]}]
        r=trust.assessment(rows,{"identity":{"status":"unknown"}},{})
        self.assertEqual(r["identity"]["status"],"unknown")
        self.assertEqual(r["identity"]["label"],"Possible business connection")
        self.assertIn("operator.example",r["identity"]["detail"])
        self.assertIn("not independently confirm",r["identity"]["detail"])
        self.assertEqual(r["identity"]["evidence_ids"],["E4"])
