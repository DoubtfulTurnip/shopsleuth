import unittest
from unittest.mock import patch
from shopsleuth import domain_context, settings
from shopsleuth.investigate import investigate


class DomainContextTests(unittest.TestCase):
    @patch("shopsleuth.domain_context.pinned_ip")
    @patch("shopsleuth.domain_context.provider_json")
    def test_dns_sends_only_domain_and_reduces_response(self, provider, pin):
        provider.return_value = {"Status": 0, "TC": False, "AD": True, "Question": [{"name": "fixture.co.nz.", "type": 2}],
                                 "Answer": [{"name": "fixture.co.nz.", "type": 2, "data": "ns1.private-data.example."}]}
        result = domain_context.lookup("dns_context", "https://www.fixture.co.nz/secret-product", ())
        self.assertEqual(provider.call_args.kwargs["params"], {"name": "fixture.co.nz.", "type": "NS", "edns_client_subnet": "0.0.0.0/0"})
        self.assertNotIn("private-data", str(result))
        self.assertNotIn("secret-product", str(result))
        self.assertIn("DNSSEC", str(result))

    @patch("shopsleuth.domain_context.pinned_ip")
    @patch("shopsleuth.domain_context.registry_json")
    def test_rdap_fixed_endpoint_and_only_registration_date(self, provider, pin):
        provider.return_value = {"objectClassName":"domain", "ldhName":"fixture.com", "events":[{"eventAction":"registration", "eventDate":"2015-05-05T00:00:00Z"}], "entities":[{"vcardArray":["private-contact"]}], "links":[{"href":"http://127.0.0.1"}]}
        result = domain_context.lookup("rdap_context", "https://fixture.com/product", ())
        self.assertEqual(provider.call_args.args[0], "https://rdap.verisign.com/com/v1/domain/fixture.com")
        self.assertIn("2015-05-05", str(result))
        self.assertNotIn("private-contact", str(result))
        self.assertNotIn("127.0.0.1", str(result))
        provider.return_value["ldhName"] = "other.com"
        self.assertEqual(domain_context.lookup("rdap_context", "https://fixture.com/product", ()), [])

    @patch("shopsleuth.domain_context.pinned_ip")
    @patch("shopsleuth.domain_context.registry_json")
    def test_private_query_subdomains_and_unknown_rdap_skipped(self, provider, pin):
        for url in ("https://127.0.0.1/", "https://fixture.com/item?token=secret", "https://private.fixture.com/", "https://fixture.local/", "https://user:pass@fixture.com/", "https://fixture.co.nz/"):
            self.assertEqual(domain_context.lookup("rdap_context", url, ()), [])
        self.assertEqual(domain_context.lookup("dns_context", "https://fixture.co.nz/", ("fixture.co.nz",)), [])
        pin.side_effect = OSError()
        self.assertEqual(domain_context.lookup("dns_context", "https://fixture.com/", ()), [])
        provider.assert_not_called()

    @patch("shopsleuth.domain_context.pinned_ip")
    @patch("shopsleuth.domain_context.registry_json")
    def test_international_registries_and_unsupported(self, provider, pin):
        for domain, endpoint in (
            ("fixture.co.uk", "https://rdap.nominet.uk/uk/domain/"),
            ("fixture.com.au", "https://rdap.cctld.au/rdap/domain/"),
            ("fixture.fr", "https://rdap.nic.fr/domain/"),
        ):
            provider.return_value = {"objectClassName": "domain", "ldhName": domain,
                "events": [{"eventAction": "registration", "eventDate": "2015-05-05T12:00:00+02:00"}]}
            result = domain_context.lookup("rdap_context", "https://www." + domain + "/product", ())
            self.assertIn("2015-05-05", str(result))
            self.assertEqual(provider.call_args.args[0], endpoint + domain)
        provider.reset_mock()
        for host in ("fixture.blogspot.com", "fixture.github.io", "private.fixture.co.uk", "fixture.local", "fixture.co.nz", "fixture.invalid"):
            self.assertEqual(domain_context.lookup("rdap_context", "https://" + host, ()), [])
        provider.assert_not_called()

    @patch("shopsleuth.domain_context.registry_json")
    def test_registration_without_public_creation_date(self, provider):
        provider.return_value = {"objectClassName": "domain", "ldhName": "fixture.com.au",
            "events": [{"eventAction": "last changed", "eventDate": "2020-01-01T00:00:00Z"}]}
        row = domain_context.rdap("fixture.com.au")[0]
        self.assertIn("matching registration record", row["facts"][0])
        self.assertIn("did not provide", row["facts"][1])
        self.assertEqual(row["signals"], [])
        self.assertNotIn("2020", str(row))

    def test_psl_wildcard_exception_and_unknown(self):
        rules = frozenset({"jp", "*.kawasaki.jp", "!city.kawasaki.jp"})
        self.assertEqual(domain_context.suffix_length("fixture.city.kawasaki.jp", rules), 2)
        self.assertEqual(domain_context.suffix_length("fixture.foo.kawasaki.jp", rules), 3)
        self.assertEqual(domain_context.suffix_length("fixture.invalid", rules), 0)

    @patch("shopsleuth.domain_context.pinned_ip", return_value="93.184.216.34")
    @patch("shopsleuth.domain_context.urllib3.HTTPSConnectionPool")
    def test_registry_uses_pinned_tls_and_does_not_follow_redirect(self, pool, pin):
        response = pool.return_value.request.return_value
        response.status = 302
        response.headers = {"Location": "http://127.0.0.1/"}
        self.assertEqual(domain_context.registry_json("https://rdap.nic.fr/domain/fixture.fr"), {})
        pin.assert_called_once_with("rdap.nic.fr", 443)
        self.assertEqual(pool.call_args.args[0], "93.184.216.34")
        self.assertEqual(pool.call_args.kwargs["server_hostname"], "rdap.nic.fr")
        self.assertEqual(pool.call_args.kwargs["assert_hostname"], "rdap.nic.fr")
        self.assertEqual(pool.call_args.kwargs["cert_reqs"], "CERT_REQUIRED")
        self.assertFalse(pool.return_value.request.call_args.kwargs["redirect"])
        self.assertEqual(pool.return_value.request.call_count, 1)

    @patch("shopsleuth.investigate.site", return_value=[])
    @patch("shopsleuth.domain_context.lookup", side_effect=ValueError("provider error"))
    def test_lookup_failure_is_inconclusive(self, lookup, site):
        report = investigate("https://fixture.com/", (), settings={"dns_context": True})
        self.assertEqual(report["recommendation"], "Insufficient information")
        self.assertTrue(any("Public DNS context" in gap for gap in report["limitations"]))
        lookup.assert_called_once()

    def test_keyless_provider_enables_and_locks(self):
        with patch.dict("os.environ", {"SHOPSLEUTH_DNS_CONTEXT_ENABLED":"0"}):
            self.assertFalse(settings.is_enabled("dns_context", {"enabled": True}))
            with self.assertRaises(settings.InvalidSettings):
                settings.update_provider("dns_context", {}, {"enabled":True})
        self.assertEqual(settings.update_provider("rdap_context", {}, {"enabled": True}), {"enabled": True})
        with self.assertRaises(settings.InvalidSettings):
            settings.update_provider("rdap_context", {}, {"secret":"not-needed"})
