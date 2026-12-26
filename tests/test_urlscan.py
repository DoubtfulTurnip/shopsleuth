"""Passive urlscan query must never submit a scan or return scan URLs."""
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from shopsleuth import urlscan

class UrlscanTests(unittest.TestCase):
    def test_only_exact_recent_public_sightings_are_counted(self):
        now=datetime.now(timezone.utc).isoformat()
        rows=[{"task":{"visibility":"public","url":"https://www.shop.com/a","time":now},"page":{"domain":"www.shop.com"}},
              {"task":{"visibility":"private","url":"https://www.shop.com/private","time":now},"page":{"domain":"www.shop.com"}},
              {"task":{"visibility":"unlisted","url":"https://www.shop.com/unlisted","time":now},"page":{"domain":"www.shop.com"}},
              {"task":{"url":"https://www.shop.com/missing-visibility","time":now},"page":{"domain":"www.shop.com"}},
              {"task":{"visibility":"public","url":"https://evil.com/","time":now},"page":{"domain":"www.shop.com"}}]
        with patch.object(urlscan,"provider_json",return_value={"results":rows}) as provider:
            evidence=urlscan.sightings("www.shop.com","opaque-test-key")
        self.assertEqual(provider.call_args.args[0],"https://urlscan.io/api/v1/search")
        self.assertEqual(provider.call_args.kwargs["params"],
                         {"q":"task.visibility:public AND page.domain.keyword:www.shop.com AND date:>now-30d","size":5})
        self.assertNotIn("body",provider.call_args.kwargs)
        self.assertIn("1 previous scan found",str(evidence))
        self.assertNotIn("www.shop.com/a",str(evidence))
        self.assertNotIn("opaque-test-key",str(evidence))
        self.assertNotIn("verified_threat",str(evidence))

    def test_history_sends_hostname_only_never_a_product_path(self):
        with patch.object(urlscan,"approved_domain",return_value="shop.com"), \
             patch.object(urlscan,"provider_json",return_value={"results":[]}) as provider:
            evidence=urlscan.lookup("https://www.shop.com/coffee-machine/sku-101",(),
                                    {"URLSCAN_API_KEY":"fixture-single-key"})
        provider.assert_called_once()
        self.assertEqual(provider.call_args.args[0], "https://urlscan.io/api/v1/search")
        self.assertEqual(provider.call_args.kwargs["params"],
                         {"q":"task.visibility:public AND page.domain.keyword:www.shop.com AND date:>now-30d","size":5})
        self.assertNotIn("body",provider.call_args.kwargs)
        self.assertNotIn("coffee-machine",str(provider.call_args))
        self.assertNotIn("fixture-single-key",str(evidence))
        self.assertIn("No new scan was requested",str(evidence))

    def test_query_bearing_or_private_input_not_sent(self):
        with patch.object(urlscan,"provider_json") as provider:
            self.assertEqual(urlscan.lookup("https://www.shop.com/path?token=secret",(),{"URLSCAN_API_KEY":"fake"}),[])
            self.assertEqual(urlscan.lookup("https://www.shop.com/account/token",(),{"URLSCAN_API_KEY":"fake"}),[])
        provider.assert_not_called()
