"""Synthetic paired fixtures: a shop's general marketplace policy is not item seller evidence."""
from unittest import TestCase
from bs4 import BeautifulSoup
from shopsleuth import merchant, trust

HTML = """
<footer><p>Marketplace sellers have different delivery terms.</p></footer>
<section><h2>Returns Policy</h2>
<p>There is a 60 day money back guarantee, provided purchase evidence is supplied. Conditions apply.</p></section>
<p>Eligible third-party products may have different terms.</p>
"""

class ListingDecisionQuality(TestCase):
    def test_generic_marketplace_copy_not_item_seller(self):
        soup = BeautifulSoup("<main><div><h1>Example massage tool</h1></div>"+HTML+"</main>", "html.parser")
        context = merchant.listing_context(soup, {"name":"Example massage tool"})
        self.assertEqual(context, {"return_days":60})

    def test_exact_seller_and_product_marketplace_declaration(self):
        soup = BeautifulSoup("<main><div><span>Sold by Example Retailer</span><h1>Example toaster</h1></div>"
                             "<p>This product is sold and shipped by one of our Marketplace sellers.</p>"+HTML+"</main>", "html.parser")
        context = merchant.listing_context(soup, {"name":"Example toaster"})
        self.assertEqual(context, {"seller":"Example Retailer", "marketplace":True, "return_days":60})

    def test_other_product_seller_is_not_attributed(self):
        soup = BeautifulSoup("<main><div><h1>Example massage tool</h1></div><aside><span>Sold by Other Shop</span></aside></main>", "html.parser")
        self.assertNotIn("seller", merchant.listing_context(soup, {"name":"Example massage tool"}))

    def test_structured_and_visible_seller_conflict(self):
        soup = BeautifulSoup("<main><div><span>Sold by Example Retailer</span><h1>Example toaster</h1></div></main>", "html.parser")
        context = merchant.listing_context(soup, {"name":"Example toaster", "offers":{"seller":{"name":"Other Retailer"}}})
        self.assertEqual(context, {"seller_conflict":True})

    def test_retailer_policy_beats_third_party_claim(self):
        evidence=[
            {"id":"E1","source":"External merchant disclosure","url":"https://external.example/terms","signals":["merchant_policies"]},
            {"id":"E2","source":"Retailer website","url":"https://shop.example/item","signals":["merchant_policies"]}]
        result=merchant.assessment(evidence)["policies"]
        self.assertEqual(result["source_level"],"retailer")
        self.assertEqual(result["evidence_ids"],["E2"])

    def test_low_single_publisher_rating_changes_advice_not_score_or_safety(self):
        shopping={"website":{"score":None,"sources":1}, "reviews":[{"kind":"website","rating":2.1,"count":292}],
                  "trust":{"identity":{"status":"corroborated"},"link_safety":{"status":"no_known_threat"}},
                  "product":{"listing":{"name":"Example"},"applicable":True}}
        self.assertTrue(trust.review_concern(shopping))
        self.assertIn("recent complaints",trust.next_step(shopping,set()))
        self.assertIsNone(shopping["website"]["score"])
        self.assertEqual(shopping["trust"]["link_safety"]["status"],"no_known_threat")

    def test_generic_marketplace_advice_not_applied_to_product(self):
        shopping={"website":{"score":None,"sources":0},"trust":{"identity":{"status":"corroborated"},"link_safety":{"status":"no_known_threat"}},
                  "mode":"product","merchant":{"marketplace":{"status":"reported"}},"product":{"listing":{"name":"Example"},"applicable":True}}
        self.assertNotIn("marketplace",trust.next_step(shopping,set()).lower())
        shopping["product"]["listing"]["listing_context"]={"marketplace":True}
        self.assertIn("named seller",trust.next_step(shopping,set()))
