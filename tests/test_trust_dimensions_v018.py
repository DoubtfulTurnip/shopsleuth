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

    def test_advice_danger_overrides_alternatives_and_reviews(self):
        shopping={"trust":{"link_safety":{"status":"known_threat"}}, "listings":[{"price":"10"}], "website":{"score":99}}
        self.assertIn("Do not open",trust.next_step(shopping,{"verified_product_recall"}))

    def test_advice_unverified_product_points_to_matching_listing(self):
        shopping={"trust":{"identity":{"status":"unknown"},"link_safety":{"status":"no_known_threat"}},
                  "product":{"applicable":True,"listing":None},"listings":[{"price":"36.90"}]}
        advice=trust.next_step(shopping,set())
        self.assertIn("possible matches",advice)
        self.assertIn("exact model",advice)
        self.assertNotIn("cheaper",advice)

    def test_advice_mixed_reviews_points_to_specific_buying_protection(self):
        shopping={"trust":{"identity":{"status":"corroborated"},"link_safety":{"status":"no_known_threat"}},
                  "website":{"score":51},"product":{"listing":{"name":"Example"}}}
        self.assertIn("published complaints",trust.next_step(shopping,set()))
        self.assertIn("refund",trust.next_step(shopping,set()))

    def test_advice_unknown_operator_never_concludes_legitimacy(self):
        shopping={"trust":{"identity":{"status":"unknown"},"link_safety":{"status":"no_known_threat"}},"website":{"sources":1},"mode":"merchant"}
        self.assertIn("verify who runs",trust.next_step(shopping,set()))

    def test_advice_recall_and_transport_have_priority(self):
        shopping={"trust":{"identity":{"status":"corroborated"},"link_safety":{"status":"no_known_threat"}},"website":{"score":99}}
        self.assertIn("recall",trust.next_step(shopping,{"verified_product_recall"}))
        self.assertIn("Do not enter",trust.next_step(shopping,{"unencrypted_page"}))

    def test_legal_terms_lead_does_not_confirm_identity(self):
        r=trust.assessment([{"id":"E2","source":"Unverified merchant legal terms lead","signals":[]}],{}, {})
        self.assertEqual(r["identity"]["status"],"unknown")
        self.assertEqual(r["identity"]["evidence_ids"],["E2"])
        self.assertIn("not confirmed",r["identity"]["label"])
