"""Conservative commerce and evidence provenance regression tests."""
import unittest
from datetime import date,timedelta
from unittest.mock import patch
from bs4 import BeautifulSoup
from shopsleuth import commerce,research,product_details,public_advisories

def offer(rate="5.00",country="NZ",**extra):
    return {"shippingDetails":{"@type":"OfferShippingDetails","shippingDestination":{"@type":"DefinedRegion","addressCountry":country},"shippingRate":{"@type":"MonetaryAmount","value":rate,"currency":"NZD"},**extra}}

def listing(price,shipping,seller="NZ"):
    return {"name":"Fixture kettle 1.7L","brand":"Fixture","gtin":"0123456789012","mpn":"FK12","variants":{},"currency":"NZD","price":price,"stock":"InStock","condition":"NewCondition","seller_country":seller,"shipping_rates":shipping}

class DeliveryTests(unittest.TestCase):
    def test_country_wide_fixed_rate_only(self):
        self.assertEqual(commerce.shipping_rates(offer("0"),"NZD"),{"NZ":"0.00"})
        self.assertEqual(commerce.shipping_rates(offer(),"NZD"),{"NZ":"5.00"})
        self.assertEqual(commerce.shipping_rates(offer(doesNotShip=True),"NZD"),{})
        rule=offer();rule["shippingDetails"]["shippingDestination"]["postalCode"]="6011"
        self.assertEqual(commerce.shipping_rates(rule,"NZD"),{})
        rule=offer();rule["shippingDetails"]["shippingRate"]["currency"]="USD"
        self.assertEqual(commerce.shipping_rates(rule,"NZD"),{})
        rule=offer();rule["shippingDetails"]=[rule["shippingDetails"],offer("8")["shippingDetails"]]
        self.assertEqual(commerce.shipping_rates(rule,"NZD"),{})
        rule=offer();rule["shippingDetails"]["validForMemberTier"]="member"
        self.assertEqual(commerce.shipping_rates(rule,"NZD"),{})
    def test_returns_specific_country_and_unqualified_window(self):
        rule={"hasMerchantReturnPolicy":{"applicableCountry":"NZ","returnPolicyCategory":"MerchantReturnFiniteReturnWindow","merchantReturnDays":30}}
        self.assertEqual(commerce.published_return_days(rule,"NZ"),30)
        self.assertIsNone(commerce.published_return_days(rule,"AU"))
        rule["hasMerchantReturnPolicy"]["validForMemberTier"]="member"
        self.assertIsNone(commerce.published_return_days(rule,"NZ"))
    def test_seasonal_return_override_never_claims_base_window(self):
        rule={"hasMerchantReturnPolicy":{"applicableCountry":"NZ","returnPolicyCategory":"MerchantReturnFiniteReturnWindow","merchantReturnDays":30,
              "returnPolicySeasonalOverride":{"@type":"MerchantReturnPolicySeasonalOverride","merchantReturnDays":14}}}
        self.assertIsNone(commerce.published_return_days(rule,"NZ"))

    def test_same_country_exact_totals_reverse_listed_saving(self):
        current=listing("100.00",{"NZ":"0.00"})
        other=listing("95.00",{"NZ":"10.00"})
        record=research.listing_record(current,other,"https://alt.example/kettle","NZ")
        self.assertEqual(record["listed_saving"],"5.00")
        self.assertEqual(record["listed_delivery_total"],"105.00")
        self.assertEqual(record["delivery_comparison"],"higher")
        self.assertIsNone(record["delivery_saving"])
        record=research.listing_record(current,listing("85.00",{"NZ":"10.00"}),"https://alt.example/kettle","NZ")
        self.assertEqual(record["delivery_saving"],"5.00")
        self.assertIn("item plus delivery subtotal",str(research.delivery_facts(record)))
        self.assertEqual(record["delivery_comparison"],"lower")
        self.assertNotIn("delivery_comparison",research.listing_record(current,listing("85.00",{"NZ":"10.00"},seller="AU"),"https://alt.example/kettle","NZ"))
    def test_history_uses_observed_points_never_invents_sale(self):
        points=[{"price":"100.00","currency":"NZD","observed_at":100},{"price":"90.00","currency":"NZD","observed_at":200}]
        summary=product_details.history_summary(points)
        self.assertEqual(summary["change"],"10.00")
        self.assertEqual(summary["direction"],"lower")
        self.assertEqual(summary["count"],2)
        self.assertIsNone(product_details.history_summary(points[:1]))

class ReviewTests(unittest.TestCase):
    def test_dates_and_duplicate_excerpt_are_separate_from_aggregate(self):
        today=date.today()
        body="Delivery was delayed; refund request ignored; person@example.net"
        recent=(today-timedelta(days=20)).isoformat()
        old=(today-timedelta(days=500)).isoformat()
        def row(body,stamp):
            return {"@type":"Review","reviewRating":{"ratingValue":1},"reviewBody":body,"datePublished":stamp,"author":{"name":"Personal Name"}}
        data=[row(body,recent),row(body,recent),row("Delivery was missing",old),
              row("Refund delayed","2099-01-01")]
        result=research.review_sample(data)
        self.assertEqual(result["sample_count"],3)
        self.assertEqual(result["dated_count"],2)
        self.assertEqual(result["recent_count"],1)
        self.assertIn("delivery",result["recurring_topics"])
        self.assertIn("refunds",result["recurring_topics"])
        self.assertNotIn("person@example.net",str(result))
        self.assertNotIn("Personal Name",str(result))
        self.assertEqual(result["newest_date"],recent)
        vote,facts=research.published_review({"kind":"website","source_host":"trustpilot.com","url":"https://trustpilot.com/review/fixture.example","rating":2.5,"count":80,"count_kind":"reviews",**result})
        self.assertEqual(vote["source_kind"],"review_publisher")
        self.assertIn("not the aggregate sample",str(facts))
        self.assertIn("Repeated issues",str(facts))
    def test_rating_count_not_review_count(self):
        self.assertEqual(research.rating({"aggregateRating":{"ratingValue":4,"ratingCount":20}})["count_kind"],"ratings")
        self.assertEqual(research.rating({"aggregateRating":{"ratingValue":4,"reviewCount":20}})["count_kind"],"reviews")
    def test_regional_help_uses_market_not_user_location(self):
        self.assertEqual(public_advisories.consumer_help("NZ")["url"].split("/")[2],"www.consumerprotection.govt.nz")
        self.assertIsNone(public_advisories.consumer_help("WORLD"))

    def test_regulator_date_only_explicit_published_and_bounded_second_read(self):
        page=BeautifulSoup('<main><time itemprop="datePublished" datetime="2024-10-29">29 October 2024</time><time itemprop="dateModified" datetime="2025-10-29">Updated</time></main>',"html.parser")
        self.assertEqual(public_advisories.publication_date(page,""),"2024-10-29")
        self.assertIsNone(public_advisories.publication_date(page,"Published 30 October 2024"))
        first="https://www.accc.gov.au/media-release/unrelated-warning"
        second="https://www.accc.gov.au/media-release/shop-warning"
        with patch.object(research.searx,"enabled",return_value=True),patch.object(research,"query_links",return_value=[{"url":first},{"url":second}]),patch.object(public_advisories,"read",side_effect=[None,{"source":"Official notice"}]) as read:
            result=public_advisories.collect("https://shop.example/",(),{},"AU")
        self.assertEqual(result,[{"source":"Official notice"}])
        self.assertEqual(read.call_count,2)
if __name__=="__main__": unittest.main()
