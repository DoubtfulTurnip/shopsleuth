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

    def test_recommendation_inside_product_wrapper_is_not_a_seller(self):
        html = ("<main><div class='product-page'><div><h1>Example toaster</h1></div>"
                "<aside><span>Sold by Other Shop</span></aside></div></main>")
        soup = BeautifulSoup(html, "html.parser")
        self.assertEqual(merchant.listing_context(soup, {"name":"Example toaster"}), {})
        self.assertEqual(merchant.listing_context(soup, {"name":"Example toaster",
            "offers":{"seller":{"name":"Selected Shop"}}}), {"seller":"Selected Shop"})

    def test_recommendations_in_heading_parent_are_not_attributed(self):
        html = ("<main><div><h1>Example toaster</h1><p>Sold by <a>Selected Shop</a></p>"
                "<div class='related-products'><span>Sold by Other Shop</span>"
                "<p>This product is sold by a marketplace seller.</p></div></div></main>")
        soup = BeautifulSoup(html, "html.parser")
        self.assertEqual(merchant.listing_context(soup, {"name":"Example toaster"}), {"seller":"Selected Shop"})

    def test_selected_article_and_unmarked_nested_product_card(self):
        html = ("<main><article><h1>Example toaster</h1><span>Sold by Selected Shop</span>"
                "<article><h2>Other toaster</h2><span>Sold by Other Shop</span></article>"
                "<div><h2>Another toaster</h2><span>Sold by Another Shop</span></div>"
                "</article></main>")
        soup = BeautifulSoup(html, "html.parser")
        self.assertEqual(merchant.listing_context(soup, {"name":"Example toaster"}), {"seller":"Selected Shop"})

    def test_item_scoped_list_declaration_preserves_marketplace(self):
        html = ("<main><div><h1>Example toaster</h1><ul>"
                "<li>This product is sold by a third-party marketplace seller.</li></ul></div></main>")
        soup = BeautifulSoup(html, "html.parser")
        self.assertEqual(merchant.listing_context(soup, {"name":"Example toaster"}), {"marketplace":True})

    def test_recommendation_list_declaration_not_marketplace(self):
        html = ("<main><div><h1>Example toaster</h1><aside><ul>"
                "<li>This product is sold by a third-party marketplace seller.</li></ul></aside></div></main>")
        soup = BeautifulSoup(html, "html.parser")
        self.assertEqual(merchant.listing_context(soup, {"name":"Example toaster"}), {})

    def test_short_form_return_window(self):
        for rule in ("30-day returns", "30-day return", "30-day returns on unused items"):
            with self.subTest(rule=rule):
                html = ("<h1>Example toaster</h1><section><h2>Returns Policy</h2>"
                        f"<p>{rule}</p></section>")
                soup = BeautifulSoup(html, "html.parser")
                self.assertEqual(merchant.listing_context(soup, {"name":"Example toaster"}), {"return_days":30})

    def test_negative_and_processing_short_form_no_entitlement(self):
        for rule in ("No 30-day returns.", "30-day returns processing time.",
                     "We do not offer a 30-day return policy.",
                     "We don't have 30-day returns.",
                     "We refund you within 30 days of receiving an item."):
            with self.subTest(rule=rule):
                html = ("<h1>Example toaster</h1><section><h2>Returns Policy</h2>"
                        f"<p>{rule}</p></section>")
                soup = BeautifulSoup(html, "html.parser")
                self.assertNotIn("return_days", merchant.listing_context(soup, {"name":"Example toaster"}))

    def test_imperative_return_deadlines(self):
        for rule,days in (("Return your item within 30 days of delivery.",30),
                          ("Please return the product within 14 days.",14),
                          ("Contact us first. Return items within 21 days.",21),
                          ("Request a return within 28 days.",28),
                          ("Return within 30 days.",30),
                          ("You can return within 30 days.",30),
                          ("You have 14 days to return.",14),
                          ("Products must be returned to us within 14 days.",14),
                          ("Returns are accepted within 30 days.",30),
                          ("Return your item to our store within 30 days.",30)):
            with self.subTest(rule=rule):
                html=(f"<h1>Example toaster</h1><section><h2>Returns Policy</h2><p>{rule}</p></section>")
                soup=BeautifulSoup(html,"html.parser")
                self.assertEqual(merchant.listing_context(soup,{"name":"Example toaster"}),{"return_days":days})

    def test_policy_subheading_is_not_an_unrelated_product_heading(self):
        html=("<h1>Example toaster</h1><section><h2>Returns Policy</h2>"
              "<div><h3>Change of mind</h3><p>You can return your item within 30 days.</p>"
              "<aside><p>You can return your item within 90 days.</p></aside></div></section>")
        soup=BeautifulSoup(html,"html.parser")
        self.assertEqual(merchant.listing_context(soup,{"name":"Example toaster"}),{"return_days":30})

    def test_direct_main_heading_adjacent_item_marketplace(self):
        html=("<main><h1>Example toaster</h1>"
              "<p>This product is sold by a third-party marketplace seller.</p>"
              "<aside><span>Sold by Unrelated Shop</span></aside></main>")
        soup=BeautifulSoup(html,"html.parser")
        self.assertEqual(merchant.listing_context(soup,{"name":"Example toaster"}),{"marketplace":True})

    def test_refund_processing_deadline_is_not_return_window(self):
        html = ("<h1>Example toaster</h1><section><h2>Returns Policy</h2>"
                "<p>We refund cancelled orders within 14 days.</p>"
                "<p>Refunds will be processed within 7 days after receiving your return.</p></section>")
        soup = BeautifulSoup(html, "html.parser")
        self.assertNotIn("return_days", merchant.listing_context(soup, {"name":"Example toaster"}))

    def test_explicit_return_deadline_is_distinct_from_refund_processing(self):
        for rule in (
            "You can return your item within 30 days of delivery.",
            "You can return your item for a refund within 30 days of delivery.",
            "Items may be returned for a full refund within 30 days.",
            "Please return your item for an exchange within 30 days.",
            "If you are not satisfied you can return your item within 30 days.",
            "No hassle 30-day returns.",
            "No-hassle 30-day returns.",
            "Returns within 30 days.",
            "Returns accepted within 30 days.",
            "We accept returns within 30 days.",
            "Items may be returned within 30 days of purchase.",
            "You may request a return within 30 days.",
            "You have 30 days to return your item.",
            "We have a 30-day returns period.",
        ):
            with self.subTest(rule=rule):
                html = ("<h1>Example toaster</h1><section><h2>Returns Policy</h2>"
                        f"<p>{rule}</p><p>We refund cancelled orders within 14 days.</p></section>")
                soup = BeautifulSoup(html, "html.parser")
                self.assertEqual(merchant.listing_context(soup, {"name":"Example toaster"}), {"return_days":30})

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
        self.assertIn("published complaints",trust.next_step(shopping,set()))
        self.assertIsNone(shopping["website"]["score"])
        self.assertEqual(shopping["trust"]["link_safety"]["status"],"no_known_threat")

    def test_generic_marketplace_advice_not_applied_to_product(self):
        shopping={"website":{"score":None,"sources":0},"trust":{"identity":{"status":"corroborated"},"link_safety":{"status":"no_known_threat"}},
                  "mode":"product","merchant":{"marketplace":{"status":"reported"}},"product":{"listing":{"name":"Example"},"applicable":True}}
        self.assertNotIn("marketplace",trust.next_step(shopping,set()).lower())
        shopping["product"]["listing"]["listing_context"]={"marketplace":True}
        self.assertIn("named seller",trust.next_step(shopping,set()))
