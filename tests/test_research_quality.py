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

    def test_price_summary_requires_exact_comparable_lower_offer(self):
        original={"name":"Fixture lamp","currency":"NZD","price":"100.00","condition":"NewCondition"}
        alt={"name":"Fixture lamp","url":"https://other.example/lamp","currency":"NZD","price":"80.00",
             "stock":"InStock","condition":"NewCondition","listed_saving":"20.00","region":"worldwide"}
        offer={"url":alt["url"],"currency":"NZD","price":"80.00","saving":"20.00"}
        def result(row,proposed,listing=original):
            shopping={"mode":"product","website":{},"product":{"applicable":True,"listing":listing},
                      "reviews":[],"listings":[row],"offers":[proposed]}
            return findings.summary(shopping,[],grades.assess(shopping,[]))
        self.assertIn("lower listed item price",result(alt,offer))
        self.assertIn("delivered cost",result(alt,offer))
        self.assertIn("lower listed item price",result({**alt,"region":"unknown"},offer))
        for row,proposed,listing in (
                ({**alt,"candidate":True},offer,original),
                ({**alt,"price":None},offer,original),
                ({**alt,"currency":"USD"},{**offer,"currency":"USD"},original),
                ({**alt,"price":"100.00","listed_saving":"0.00"},{**offer,"price":"100.00","saving":"0.00"},original),
                ({**alt,"price":"110.00","listed_saving":"-10.00"},{**offer,"price":"110.00","saving":"-10.00"},original),
                ({**alt,"condition":"UsedCondition"},offer,original),
                ({**alt,"stock":"OutOfStock"},offer,original),
                ({**alt,"url":"https://nonmatching.example/lamp"},offer,original),
                (alt,{**offer,"saving":"100.00"},original),
                (alt,offer,{**original,"price":None}),
                (alt,offer,None)):
            self.assertNotIn("lower listed item price",result(row,proposed,listing))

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
        self.assertIn("site:reviews.io/company-reviews/store",queries.call_args.args[0])
        self.assertNotIn("https://shop.example/",queries.call_args.args[0])
        with patch.object(research.searx,"enabled",return_value=False),patch.object(research,"query_links",return_value=[]) as queries:
            research.collect("https://shop.example/",None,(),{"BRAVE_SEARCH_API_KEY":"fixture"})
        self.assertEqual(queries.call_count,1)

    def test_no_optional_keys_and_manual_only_source(self):
        row={"url":REVIEW,"title":"shop.example reviews","snippet":"shop.example"}
        with patch.object(research,"fetch") as reads, patch.object(research.searx,"enabled",return_value=True), patch.object(research,"query_links",return_value=[row]),patch.object(research,"normalise",side_effect=lambda url,*args:url):
            evidence,votes,*_=research.collect("https://shop.example/",None,(),{})
            self.assertFalse(votes)
            reads.assert_not_called()
            self.assertTrue(evidence)

    def test_tiny_second_sample_does_not_create_consensus(self):
        votes=[{"kind":"website","source_host":"reviews.example","url":"https://reviews.example/r","rating":1,"count":2},
               {"kind":"website","source_host":"other.example","url":"https://other.example/r","rating":4.5,"count":500}]
        scored=research._rating(votes,"website")
        self.assertEqual(scored["sources"],1)
        self.assertIsNone(scored["score"])

    def test_sample_separates_high_and_low_mention_dates(self):
        from datetime import date,timedelta
        def one(body,stars,days):
            return {"@type":"Review","reviewBody":body,"reviewRating":{"ratingValue":stars},"datePublished":(date.today()-timedelta(days=days)).isoformat()}
        rows=[one("Delivery was delayed",1,20),one("Delivery excellent",5,20),one("Fast delivery",4,500)]
        sample=research.review_sample(rows)
        self.assertEqual(sample["topics"],["delivery"])
        self.assertEqual(sample["recurring_higher_rated_topics"],["delivery"])
        self.assertEqual(sample["recent_higher_rated_topics"],["delivery"])
        self.assertEqual(sample["recent_low_rated_topics"],["delivery"])
        self.assertNotIn("Fast delivery",str(sample))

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
        with patch.object(public_advisories,"fetch",return_value=(notice,html.replace(b"shop.example",b"www.shop.example"))),patch.object(public_advisories.research,"normalise",side_effect=lambda url,*args:url):
            self.assertIsNotNone(public_advisories.read(notice,"shop.example",()))
            self.assertIsNotNone(public_advisories.read(notice,"www.shop.example",()))
        unrelated=b"<main><h1>Other company warned over subscription billing</h1><p>Published 29 October 2024</p><p>The Commission issued a warning to another merchant.</p><p>Related information: shop.example</p></main>"
        with patch.object(public_advisories,"fetch",return_value=(notice,unrelated)),patch.object(public_advisories.research,"normalise",side_effect=lambda url,*args:url):
            self.assertIsNone(public_advisories.read(notice,"shop.example",()))


    def test_regulator_similarly_named_brand_is_not_exact_subject(self):
        url="https://www.comcom.govt.nz/news-and-media/news-and-events/2024/other-warning/"
        unrelated=b"<main><h1>Shopfixtureplus warned over subscription billing</h1><p>Published 29 October 2024</p><p>The Commission issued a warning to another operator.</p><p>Related information: shopfixture.example</p></main>"
        with patch.object(public_advisories,"fetch",return_value=(url,unrelated)),patch.object(public_advisories.research,"normalise",side_effect=lambda url,*args:url):
            self.assertIsNone(public_advisories.read(url,"shopfixture.example",()))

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
