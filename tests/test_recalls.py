"""Official product recall retrieval: no production HTTP or customer data in tests."""
import json
import unittest
from unittest.mock import patch

from shopsleuth import recalls

NZ_URL = "https://www.productsafety.govt.nz/recalls/a-very-long-product-name-for-an-office-chair-with-an-adjustable-footrest-sold-in-several-markets-and-by-several-retailers"
CPSC_URL = "https://www.cpsc.gov/Recalls/2026/Example-recall"
PRODUCT = {"brand": "Example", "mpn": "MODEL-1234", "gtin": "012345678905"}
SETTINGS = {"SHOPSLEUTH_SEARXNG_ENABLED": "1"}


def html(identifiers, heading="Example MODEL-1234 office chair", suffix=""):
    return ("<h1>" + heading + "</h1><div><h4>Product Identifiers</h4><p>" +
            identifiers + "</p><h4>Supplier Contact</h4><p>012345678905</p></div>"
            "<h2>The Hazard!</h2><p>Example</p>" + suffix).encode()


class OfficialRecalls(unittest.TestCase):
    def test_no_unverified_loose_product_or_other_region(self):
        with patch.object(recalls.searx, "_lookup") as search, patch.object(recalls, "fetch") as fetch:
            self.assertEqual(recalls.lookup({"name": "Example chair"}, (), settings=SETTINGS), [])
            self.assertEqual(recalls.lookup(PRODUCT, (), settings=SETTINGS, region="GB"), [])
            self.assertEqual(recalls.lookup({"gtin": "00000000"}, (), settings=SETTINGS), [])
            self.assertEqual(recalls.lookup({"brand": "Example", "mpn": "AB"}, (), settings=SETTINGS), [])
            search.assert_not_called()
            fetch.assert_not_called()

    def test_reject_unapproved_urls(self):
        for url in (
            "http://www.productsafety.govt.nz/recalls/example",
            "https://productsafety.govt.nz.evil.example/recalls/example",
            "https://www.productsafety.govt.nz/recalls",
            "https://www.productsafety.govt.nz/recalls/example?token=xyz",
            "https://www.productsafety.govt.nz:123/recalls/example",
            "https://other.example/recalls/example",
        ):
            self.assertEqual(recalls._official_url(url, (), recalls.NZ), "", url)
        self.assertEqual(recalls._official_url(NZ_URL, (), recalls.NZ), NZ_URL)
        self.assertEqual(recalls._official_url("https://www.cpsc.gov/Recalls/../private", (), recalls.US), "")
        self.assertEqual(recalls._official_url("https://other.example/Recalls/Goods", (), recalls.US), "")

    @patch.object(recalls.searx, "endpoint", return_value="http://approved.example/search")
    @patch.object(recalls.searx, "_lookup")
    @patch.object(recalls, "fetch")
    def test_nz_exact_barcode_and_bounded_official_reads(self, fetch, search, endpoint):
        search.return_value = [
            {"url": "https://bad.example/recalls/item", "content": "012345678905"},
            {"url": NZ_URL, "content": "untrusted search snippet"},
            {"url": "https://www.productsafety.govt.nz/recalls/other"},
            {"url": "https://www.productsafety.govt.nz/recalls/third"},
        ]
        fetch.side_effect = [(NZ_URL, html("012345678905")),
                             ("https://www.productsafety.govt.nz/recalls/other", html("042100005264", heading="Different product"))]
        result = recalls.lookup(PRODUCT, (), settings=SETTINGS, region="NZ")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["signals"], ["verified_product_recall"])
        self.assertIn("batch", " ".join(result[0]["facts"]))
        self.assertIn("individual unit is affected is unknown", " ".join(result[0]["facts"]))
        self.assertNotIn("untrusted search", str(result))
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(search.call_count, 1)
        self.assertIn('site:productsafety.govt.nz/recalls', search.call_args.args[1])
        self.assertNotIn("bad.example", " ".join(str(c) for c in fetch.call_args_list))

    @patch.object(recalls, "fetch")
    def test_nz_model_possible_barcode_conflict_and_unrelated_sections(self, fetch):
        ident = recalls._identifier(PRODUCT, {})
        fetch.return_value = (NZ_URL, html("Example MODEL-1234"))
        self.assertEqual(recalls._nz_notice(NZ_URL, ident, ())["signals"], ["possible_product_recall"])
        fetch.return_value = (NZ_URL, html("Example MODEL-1234 042100005264"))
        self.assertIsNone(recalls._nz_notice(NZ_URL, ident, ()))
        fetch.return_value = (NZ_URL, html("Other product", suffix="<div>012345678905</div>"))
        self.assertIsNone(recalls._nz_notice(NZ_URL, ident, ()))
        fetch.return_value = ("https://other.example/recall", html("012345678905"))
        self.assertIsNone(recalls._nz_notice(NZ_URL, ident, ()))

    @patch.object(recalls, "fetch")
    def test_us_api_exact_and_conflicting_product_identifiers(self, fetch):
        row = {"URL": CPSC_URL, "Title": "Example recall",
               "Products": [{"Name": "Example chair", "Model": "MODEL-1234"}],
               "ProductUPCs": [{"UPC": "012345678905"}],
               "ConsumerContact": "Do not retain this field"}
        def response(url, *args, **kwargs):
            return url, json.dumps([{"URL": "https://bad.example/Recalls/x", **{k:v for k,v in row.items() if k!="URL"}}, row]).encode()
        fetch.side_effect = response
        result = recalls.lookup(PRODUCT, (), settings={}, region="US")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["signals"], ["verified_product_recall"])
        self.assertIn("US recall", " ".join(result[0]["facts"]))
        self.assertNotIn("ConsumerContact", str(result))
        self.assertIn("UPC=12345678905", fetch.call_args.args[0])
        row["ProductUPCs"] = [{"UPC": "042100005264"}]
        result = recalls.lookup(PRODUCT, (), settings={}, region="US")
        self.assertEqual(result[0]["signals"], ["recall_lookup_completed"])
        self.assertIn("does not rule out", " ".join(result[0]["facts"]))

    @patch.object(recalls, "fetch")
    def test_barcode_warning_discloses_us_scope_and_unit_uncertainty(self, fetch):
        row={"URL":CPSC_URL,"Title":"Example recall","Products":[],"ProductUPCs":[{"UPC":"012345678905"}]}
        fetch.side_effect=lambda url,*a,**k:(url,json.dumps([row]).encode())
        fact=" ".join(recalls.lookup(PRODUCT,(),region="US")[0]["facts"])
        self.assertIn("individual unit is affected is unknown",fact)
        self.assertIn("may not apply to products sold in other countries",fact)
    @patch.object(recalls, "fetch")
    def test_us_model_match_is_not_exact_and_redirect_fails_closed(self, fetch):
        row = {"URL": CPSC_URL, "Title": "Example recall",
               "Products": [{"Name": "Example chair", "Model": "MODEL-1234"}],
               "ProductUPCs": []}
        fetch.side_effect = lambda u, *a, **k: (u, json.dumps([row]).encode())
        result = recalls.lookup({"brand":"Example","mpn":"MODEL-1234"}, (), settings={}, region="US")
        self.assertEqual(result[0]["signals"], ["possible_product_recall"])
        fetch.return_value = ("https://other.example/response", b"[]")
        fetch.side_effect = None
        self.assertEqual(recalls.lookup(PRODUCT, (), settings={}, region="US")[0]["signals"], ["recall_lookup_unavailable"])

    def test_no_paid_fallback_or_credentials_in_queries(self):
        with patch.object(recalls.searx, "_lookup") as search, patch.object(recalls, "fetch") as fetch:
            result = recalls.lookup(PRODUCT, (), settings={"BRAVE_SEARCH_API_KEY": "fake-key"}, region="NZ")
            self.assertEqual(result[0]["signals"], ["recall_lookup_unavailable"])
            search.assert_not_called()
            fetch.assert_not_called()
            result = recalls.lookup({"brand": "Example", "mpn": "SENSITIVEVALUE"}, (), settings={"BRAVE_SEARCH_API_KEY": "SENSITIVEVALUE"}, region="WORLD")
            self.assertEqual(result, [])
            search.assert_not_called()
            fetch.assert_not_called()

    @patch.object(recalls.searx, "endpoint", return_value="http://approved.example/search")
    @patch.object(recalls.searx, "_lookup", return_value=[])
    @patch.object(recalls, "fetch")
    def test_empty_search_does_not_claim_safe(self, fetch, search, endpoint):
        result = recalls.lookup(PRODUCT, (), settings=SETTINGS, region="NZ")
        self.assertEqual(result[0]["signals"], ["recall_lookup_completed"])
        self.assertIn("No matching official NZ recall notice was verified", result[0]["facts"][0])
        self.assertIn("does not rule out", result[0]["facts"][1])
        fetch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
