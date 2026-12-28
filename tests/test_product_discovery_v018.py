"""Bounded discovery and price-reference regression tests (all offline fixtures)."""
import json
import unittest
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup

from shopsleuth import research, product_discovery
from shopsleuth.fetch import FetchFailure, UnsafeURL

TARGET="https://shopfixture.co.nz/products/blink-mini-2k-security-camera-black-2-pack"
BUN="https://gardenfixture.co.nz/products/blink-mini-2k-camera-black-2-pack"
PB="https://techfixture.co.nz/product/CP10000/blink-mini-2k-black-2-pack"
AU="https://retailerfixture.com.au/products/blink-mini-2k-camera-black-2-pack"
WHITE="https://badvariant.example/products/blink-mini-2k-camera-white-2-pack"
ONE="https://single.example/products/blink-mini-2k-camera-black-1-pack"
SUPPORT="https://maker.example/support/specifications"
REDIRECT="https://redirectfixture.example/products/blink-mini-2k-black-2-pack"
SETTINGS={"SHOPSLEUTH_SEARXNG_ENABLED":"1"}


def fixture_product(name="Blink Mini 2K+ Security Camera (Black) [2 Pack]", price="49.99", currency="NZD", **kwargs):
    return {"@type":"Product","name":name,"brand":"Blink","mpn":"BCM00800U","gtin13":"9312432032506",
            "color":"Black","offers":{"priceCurrency":currency,"price":price,
                                      "availability":"https://schema.org/InStock","itemCondition":"https://schema.org/NewCondition"},
            **kwargs}


def html(record):
    return ("<html><head><title>"+record["name"]+"</title><script type='application/ld+json'>"
            + json.dumps(record)+"</script></head><body><h1>"+record["name"]+"</h1></body></html>").encode()


def row(url,title="Blink Mini 2K+ Security Camera (Black) [2 Pack]",snippet=""):
    return {"url":url,"title":title,"snippet":snippet}


def extract(record):
    return research.product(BeautifulSoup(html(record),"html.parser"))


class DiscoveryTests(unittest.TestCase):
    def test_refused_origin_discovers_two_directly_read_candidates_and_not_original(self):
        rows=[row(TARGET),row("https://shopfixture.co.nz.lookalike.example/products/blink-black-2-pack"),
              row(BUN),row(PB,"Blink Mini 2K+ Wireless Camera Black - 2 Pack"),
              row(WHITE,"Blink Mini 2K+ Security Camera White 2 Pack"),
              row(ONE,"Blink Mini 2K+ Security Camera Black 1 Pack"),
              row(SUPPORT,"Blink Mini 2K Technical Specifications","Camera specifications and model details")]
        def fetch(url,blocked,**kwargs):
            self.assertIn("shopfixture.co.nz",blocked)
            self.assertNotIn(url,(TARGET,WHITE,ONE))
            if url==SUPPORT:
                return url,b"<title>Blink Mini 2K+ camera technical specifications</title><h1>Blink Mini 2K+ camera specifications</h1>"
            return url,html(fixture_product(price="45.00" if url==BUN else "99.00"))
        with patch.object(research,"query_links",return_value=rows) as search, patch.object(research,"fetch",side_effect=fetch) as read:
            evidence,lead,possible,listings=research.discover_unconfirmed(TARGET,(),SETTINGS,region="AUTO")
        self.assertEqual(lead["basis"],"public_url_slug")
        self.assertEqual(lead["market_hint"],"NZ")
        self.assertEqual(evidence[0]["source"],"Unverified product discovery lead")
        self.assertEqual({x["url"] for x in listings},{BUN,PB})
        self.assertEqual({x["price"] for x in listings},{"45.00","99.00"})
        self.assertTrue(all(x["candidate"] and x["listed_saving"] is None for x in listings))
        self.assertTrue(all(x["pack_count"]==2 and x["seller_country"]=="" and x["region"]=="local"
                            and x["listing_market"]=="New Zealand" for x in listings))
        self.assertIn(SUPPORT,[x["url"] for x in possible])
        self.assertNotIn(WHITE,str(evidence))
        self.assertNotIn(ONE,str(evidence))
        self.assertLessEqual(search.call_count,2)
        self.assertLessEqual(read.call_count,3)
        queries=[call.args[0] for call in search.call_args_list]
        self.assertTrue(any("New Zealand" in query and "site:.nz" in query for query in queries))
        self.assertTrue(any("site:.nz" not in query for query in queries))
        self.assertFalse(any(TARGET in query or "shopfixture.co.nz" in query for query in queries))
        # The original product remains unidentified, no synthetic vote or saving.
        report=research.assessment(evidence,None,[],[],possible,listings,"NZ",region_source="candidate_domain")
        self.assertIsNone(report["product"]["listing"])
        self.assertIsNone(report["product"]["score"])
        self.assertFalse(report["coverage"]["product_identified"])
        self.assertEqual(report["offers"],[])

    def test_title_only_mismatch_is_rechecked_against_real_variant(self):
        def fetch(url,blocked,**kw):
            return url,html(fixture_product(name="Blink Mini 2K+ Security Camera White - 2 Pack",color="White"))
        with patch.object(research,"query_links",return_value=[row(BUN)]),patch.object(research,"fetch",side_effect=fetch):
            evidence,lead,possible,listings=research.discover_unconfirmed(TARGET,(),SETTINGS)
        self.assertTrue(lead)
        self.assertFalse(possible)
        self.assertFalse(listings)
        self.assertEqual(len(evidence),1)
        # One pack must not be treated as the same product either.
        with patch.object(research,"query_links",return_value=[row(BUN)]),patch.object(research,"fetch",return_value=(BUN,html(
                fixture_product(name="Blink Mini 2K+ Security Camera Black 1 Pack")))):
            self.assertFalse(research.discover_unconfirmed(TARGET,(),SETTINGS)[3])

    def test_missing_variant_or_pack_remains_possible_no_candidate_price(self):
        with patch.object(research,"query_links",return_value=[row(BUN)]),patch.object(research,"fetch",return_value=(BUN,html(
                fixture_product(name="Blink Mini 2K+ Security Camera Black")))):
            _,_,possible,listings=research.discover_unconfirmed(TARGET,(),SETTINGS)
        self.assertFalse(listings)
        self.assertTrue(possible[0]["reference_checked"])
        self.assertNotIn("price",possible[0])

    def test_explicit_same_gtin_shared_but_conflicting_variant_never_exact(self):
        a=extract(fixture_product())
        self.assertTrue(a)
        for b in (extract(fixture_product(name="Blink Mini 2K+ Security Camera White 2 Pack",color="White")),
                  extract(fixture_product(name="Blink Mini 2K+ Security Camera Black 1 Pack")),
                  extract(fixture_product(name="Blink Mini 2K+ Security Camera Black"))):
            self.assertNotEqual(research.match(a,b),"exact")
            self.assertIsNone(research.comparable_offer(a,b,BUN))
        same=extract(fixture_product(name="Blink Mini 2K+ Security Camera Black 2-Pack",price="29.00"))
        self.assertEqual(research.match(a,same),"exact")
        self.assertEqual(research.comparable_offer(a,same,BUN)["saving"],"20.99")

    def test_exact_index_title_only_for_clear_public_catalogue(self):
        title="Acme Espresso Coffee Machine Black 2 Pack | Fixture Shop"
        url="https://shopfixture.co.nz/products/12345678"
        with patch.object(research,"query_links",return_value=[]) as search:
            evidence,lead,possible,listings=research.discover_unconfirmed(url,(),SETTINGS,index_title=title)
        self.assertEqual(lead["basis"],"search_index")
        self.assertEqual(lead["title"],"Acme Espresso Coffee Machine Black 2 Pack")
        self.assertTrue(search.called)
        self.assertEqual(evidence[0]["facts"][0],"Search index title: Acme Espresso Coffee Machine Black 2 Pack")

    def test_private_sensitive_opaque_or_nonpublic_links_never_search(self):
        cases=[TARGET+"?token=secret",TARGET+"#tracking","http://shopfixture.co.nz/products/blink-mini-2k-security-camera",
               "https://127.0.0.1/products/blink-mini-2k-security-camera-black-2-pack",
               "https://router.local/products/blink-mini-2k-security-camera-black-2-pack",
               "https://user:password@shopfixture.co.nz/products/acme-coffee-machine",
               "https://shopfixture.co.nz/account/products/blink-mini-2k-security-camera",
               "https://shopfixture.co.nz/products/secret-blink-mini-2k-security-camera",
               "https://shopfixture.co.nz/products/blink-hidden-camera-black-2-pack",
               "https://shopfixture.co.nz/products/health-coffee-machine",
               "https://shopfixture.co.nz/products/blink-mini-2k-security-camera-012345678901",
               "https://shopfixture.co.nz/products/893257019472364019253412",
               "https://shopfixture.co.nz/about/blink-mini-2k-security-camera",
               "https://shopfixture.co.nz/products/acme-personalised-name-desk-lamp",
               "https://shopfixture.co.nz/products/blink%20mini%20security%20camera"]
        with patch.object(research,"query_links") as search,patch.object(research,"fetch") as read:
            for url in cases:
                with self.subTest(url=url):
                    self.assertEqual(research.discover_unconfirmed(url,(),SETTINGS),([],None,[],[]))
            self.assertEqual(research.discover_unconfirmed(TARGET,("shopfixture.co.nz",),SETTINGS),([],None,[],[]))
            self.assertEqual(research.discover_unconfirmed(TARGET,(),{**SETTINGS,"WEB_RISK_API_KEY":"blink-mini"}),([],None,[],[]))
            self.assertEqual(research.discover_unconfirmed(TARGET,(),{"BRAVE_SEARCH_API_KEY":"example"}),([],None,[],[]))
        search.assert_not_called()
        read.assert_not_called()

    def test_redirects_into_refused_target_and_ssrf_are_prevented(self):
        malicious=[row("https://127.0.0.1/products/blink-mini-2k-security-camera-black-2-pack"),
                   row("https://thing.local/products/blink-mini-2k-security-camera-black-2-pack"),
                   row(REDIRECT),row("https://assets.shopfixture.co.nz/products/blink-mini-2k-security-camera-black-2-pack")]
        def fetch(url,blocked,**kw):
            self.assertEqual(url,REDIRECT)
            self.assertIn("shopfixture.co.nz",blocked)
            self.assertRaises(UnsafeURL,research.normalise,TARGET,blocked)
            self.assertRaises(UnsafeURL,research.normalise,"https://assets.shopfixture.co.nz/product",blocked)
            # The direct transport uses blocked suffixes on every hop.
            raise FetchFailure("Refused redirect")
        with patch.object(research,"query_links",return_value=malicious),patch.object(research,"fetch",side_effect=fetch) as read:
            _,lead,possible,listings=research.discover_unconfirmed(TARGET,(),SETTINGS)
        read.assert_called_once()
        self.assertTrue(lead)
        self.assertFalse(listings)
        self.assertEqual(len(possible),1)
        self.assertFalse(possible[0]["reference_checked"])
        with patch.object(research,"fetch",side_effect=fetch) as read:
            self.assertIsNone(research._verify(row(REDIRECT),None,"shopfixture.co.nz",(),"domain"))
            read.assert_called_once()

    def test_local_worldwide_grouping_and_focus_never_arbitrary_query(self):
        def fetch(url,blocked,**kw):
            return url,html(fixture_product(currency="AUD" if url==AU else "NZD"))
        with patch.object(research,"query_links",return_value=[row(BUN),row(AU)]) as search,patch.object(research,"fetch",side_effect=fetch):
            _,_,_,listings=research.discover_unconfirmed(TARGET,(),SETTINGS,region="AUTO",focus=["reviews","arbitrary malicious query"])
        self.assertEqual({r["url"]:r["region"] for r in listings},{BUN:"local",AU:"worldwide"})
        self.assertIn("independent reviews",str(search.call_args_list))
        self.assertNotIn("arbitrary malicious query",str(search.call_args_list))
        with patch.object(research,"query_links",return_value=[row(BUN),row(AU)]) as search,patch.object(research,"fetch",side_effect=fetch):
            _,_,_,listings=research.discover_unconfirmed(TARGET,(),SETTINGS,region="WORLD")
        self.assertTrue(all(r["region"]=="worldwide" for r in listings))
        self.assertNotIn("New Zealand",str(search.call_args_list))

    def test_searcher_never_exceeds_caps_and_existing_sources_skipped(self):
        rows=[row(f"https://seller{i}.example/products/blink-mini-2k-camera-black-2-pack") for i in range(20)]
        existing=[{"url":rows[0]["url"]}]
        with patch.object(research,"query_links",return_value=rows) as search,patch.object(research,"fetch",side_effect=FetchFailure("Refused")) as read:
            refs,lead,possible,listings=research.discover_unconfirmed(TARGET,(),SETTINGS,existing=existing)
        self.assertEqual(search.call_count,2)
        self.assertLessEqual(read.call_count,3)
        self.assertNotIn(rows[0]["url"],[x["url"] for x in possible])
        self.assertLessEqual(len(possible),5)
        self.assertFalse(listings)

    def test_confirmed_followup_fixed_query_no_duplicate_reads(self):
        p=extract(fixture_product(price="69.99"))
        rows=[row(BUN,"Blink Mini 2K+ 9312432032506"),row(PB,"Blink Mini 2K+ 9312432032506"),
              row(AU,"Blink Mini 2K+ 9312432032506")]
        with patch.object(research,"query_links",return_value=rows) as search,patch.object(research,"fetch",side_effect=lambda url,*a,**kw:(url,html(fixture_product()))) as read:
            evidence,reviews,offers,possible,listings=research.followup_identified(TARGET,p,(),SETTINGS,
                region="NZ",focus=["alternatives","unsafe arbitrary URL"],existing=[{"url":BUN}])
        search.assert_called_once()
        self.assertLessEqual(read.call_count,2)
        self.assertNotIn("unsafe arbitrary URL",str(search.call_args_list))
        self.assertEqual({r["url"] for r in offers},{PB,AU})
        self.assertNotIn(BUN,[r["url"] for r in evidence])
        with patch.object(research,"query_links") as search:
            self.assertEqual(research.followup_identified(TARGET,p,(),SETTINGS,focus=["bad"]),([],[],[],[],[]))
        search.assert_not_called()


if __name__=="__main__":
    unittest.main()
