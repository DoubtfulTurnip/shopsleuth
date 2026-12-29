"""Specific evidence attribution without unverified ratings or wider egress."""
import json
import unittest
from unittest.mock import patch
from bs4 import BeautifulSoup
from shopsleuth import research, grades, findings, merchant, public_advisories

TARGET="shop.example"
REVIEW="https://nz.trustpilot.com/review/shop.example"
MARKET="https://www.trademe.co.nz/a/marketplace/stores/fixture-store"

def soup(data):
    return BeautifulSoup(data,"html.parser")

def structured(*rows):
    return soup('<script type="application/ld+json">'+json.dumps(list(rows))+'</script>')

def review_row(host=TARGET, score=2.5, count=70):
    return {"@type":"Organization","url":"https://"+host+"/","aggregateRating":{"ratingValue":score,"reviewCount":count}}

class QualityTests(unittest.TestCase):
    def test_identical_duplicate_structured_ratings_accepted_conflicting_rejected(self):
        self.assertEqual(research._merchant_rating(structured(review_row(),review_row()),TARGET)["rating"],2.5)
        self.assertIsNone(research._merchant_rating(structured(review_row(),review_row(score=4.6)),TARGET))
        self.assertIsNone(research._merchant_rating(structured(review_row(host="shop.example.other.example")),TARGET))

    def test_specific_summary_reports_observed_rating_and_limits(self):
        shopping={"mode":"merchant","website":{"sources":1},"product":{"applicable":False},
                  "trust":{"identity":{"status":"unknown"}},"reviews":[{"kind":"website","source_host":"nz.trustpilot.com","url":REVIEW,"rating":2.5,"count":70}]}
        summary=findings.summary(shopping,[],grades.assess(shopping,[]))
        self.assertIn("Trustpilot",summary)
        self.assertIn("2.5/5",summary)
        self.assertIn("70",summary)
        self.assertIn("operator",summary)
        self.assertNotIn("not enough to rate",summary)

    def test_unknown_product_does_not_get_its_candidate_count_but_website_keeps_rating(self):
        shopping={"mode":"product","website":{"sources":1},"product":{"applicable":True,"listing":None},
                  "trust":{"identity":{"status":"unknown"}},"reviews":[{"kind":"website","source_host":"nz.trustpilot.com","url":REVIEW,"rating":2.5,"count":70}],
                  "listings":[{"candidate":True,"name":"Similar lamp","price":"20.00"}]}
        summary=findings.summary(shopping,[],grades.assess(shopping,[]))
        self.assertIn("2.5/5",summary)
        self.assertIn("original product",summary.lower())
        self.assertNotIn("20.00",summary)

    def test_more_specific_negative_review_topics_from_exact_low_rated_reviews(self):
        row=review_row()
        row["review"]=[{"@type":"Review","reviewRating":{"ratingValue":1},"reviewBody":"Delivery was delayed and no refund."},
                       {"@type":"Review","reviewRating":{"ratingValue":5},"reviewBody":"Excellent delivery, quick refund."},
                       {"@type":"Review","reviewRating":{"ratingValue":2},"reviewBody":"No response from customer service. Contact person@example.net"}]
        result=research._merchant_rating(structured(row),TARGET)
        self.assertEqual(result["topics"],["delivery","refunds","customer service"])
        self.assertNotIn("person@example.net",str(result))

    def test_exact_observed_review_page_is_used_after_same_host_redirect(self):
        lead="https://reviews.example/old-path"
        actual="https://reviews.example/verified-shop"
        row={"url":lead,"title":"shop.example reviews","snippet":"shop.example"}
        raw=structured(review_row()).encode()
        with patch.object(research.searx,"enabled",return_value=True), patch.object(research,"query_links",return_value=[row]), patch.object(research,"fetch",return_value=(actual,raw)), patch.object(research,"normalise",side_effect=lambda url,*args:url):
            evidence,votes,*_=research.collect("https://shop.example/",None,(),{})
        self.assertEqual(votes[0]["url"],actual)
        self.assertEqual(evidence[0]["url"],actual)

    def test_targeted_review_discovery_only_for_keyless_search_and_same_bounded_reads(self):
        with patch.object(research.searx,"enabled",return_value=True),patch.object(research,"query_links",return_value=[]) as queries:
            research.collect("https://shop.example/",None,(),{})
        self.assertEqual(queries.call_count,2)
        self.assertIn("site:trustpilot.com/review",queries.call_args.args[0])
        self.assertNotIn("https://shop.example/",queries.call_args.args[0])
        with patch.object(research.searx,"enabled",return_value=False),patch.object(research,"query_links",return_value=[]) as queries:
            research.collect("https://shop.example/",None,(),{"BRAVE_SEARCH_API_KEY":"fixture"})
        self.assertEqual(queries.call_count,1)

    def test_official_historical_advisory_requires_exact_domain_and_explicit_action(self):
        notice="https://www.comcom.govt.nz/news-and-media/news-and-events/2024/fixture-warning/"
        html=b"<main><h1>Retailer warned over subscription billing</h1><p>Published 29 October 2024</p><p>The Commission issued a warning to the operator of shop.example after consumers received subscriptions they had not selected.</p><p>The business stopped using pre-selected fields.</p></main>"
        with patch.object(public_advisories,"fetch",return_value=(notice,html)),patch.object(public_advisories.research,"normalise",side_effect=lambda url,*args:url):
            result=public_advisories.read(notice,"shop.example",())
        self.assertEqual(result["consumer_advisory"]["date"],"2024-10-29")
        self.assertEqual(result["consumer_advisory"]["topic"],"subscription billing")
        self.assertIn("reported",result["facts"][1])
        with patch.object(public_advisories,"fetch",return_value=(notice,html.replace(b"shop.example",b"shop.example.evil.example"))),patch.object(public_advisories.research,"normalise",side_effect=lambda url,*args:url):
            self.assertIsNone(public_advisories.read(notice,"shop.example",()))
        self.assertIsNone(public_advisories.read("https://comcom.govt.nz.evil.example/news-and-media/news-and-events/2024/fixture-warning/","shop.example",()))

    def test_marketplace_context_requires_explicit_own_sale_relationship(self):
        html=f'<p>Our returns policy covers purchases from our online store and <a href="{MARKET}">our Trade Me store</a>.</p>'
        self.assertEqual(merchant.marketplace_links(soup(html),"https://shop.example/returns"),[MARKET])
        for wrong in (f'<p>Compare products at <a href="{MARKET}">Trade Me store</a>.</p>',
                      f'<footer><p>Our <a href="{MARKET}">Trade Me store</a></p></footer>',
                      '<p>Our <a href="https://www.trademe.co.nz.evil.example/a/marketplace/stores/fixture-store">Trade Me store</a></p>'):
            self.assertEqual(merchant.marketplace_links(soup(wrong),"https://shop.example/returns"),[])

    def test_marketplace_is_not_a_website_star_rating(self):
        html=b'<main><h1>Fixture store</h1><p>You have 97.5% positive feedback</p><p>Your rating is 106165</p></main>'
        with patch.object(research,"fetch",return_value=(MARKET,html)),patch.object(research,"normalise",side_effect=lambda url,*args:url):
            result=research.marketplace_feedback([{"url":"https://shop.example/returns","_marketplace_links":[MARKET]}],TARGET,())
        self.assertEqual(result[0]["marketplace_feedback"],{"provider":"Trade Me","positive_percent":97.5})
        self.assertNotIn("106165",str(result))
        shopping={"mode":"merchant","website":{},"product":{"applicable":False},"reviews":[]}
        self.assertIsNone(grades.assess(shopping,result)["website"]["grade"])
        self.assertIn("97.5%",findings.summary(shopping,result,grades.assess(shopping,result)))

if __name__=="__main__": unittest.main()
