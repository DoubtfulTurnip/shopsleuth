import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet
from shopsleuth import db, nzbn, profile, provider_probe, settings
from shopsleuth.sources import ProviderHTTPError

KEY = "fixture-nzbn-key"
NUMBER = nzbn.FIXTURE


def entity(**updates):
    return {"nzbn": NUMBER, "entityTypeCode": "LTD", "entityName": "Example Retail Limited",
            "entityStatusCode": "50", "websites": [{"url": "https://www.example.co.nz"}],
            "addresses": [{"address1": "PRIVATE HOME ADDRESS"}],
            "directors": [{"name": "PRIVATE DIRECTOR"}],
            "emailAddresses": [{"emailAddress": "private@example.org"}], **updates}


class NZBNTests(unittest.TestCase):
    @patch("shopsleuth.nzbn.provider_json")
    def test_exact_verified_identifier_and_domain(self, call):
        call.return_value = entity()
        result = nzbn.lookup(NUMBER, "example.co.nz", KEY)
        self.assertEqual(call.call_args.args, (nzbn.API + NUMBER,))
        self.assertEqual(call.call_args.kwargs["headers"],
                         {"Accept": "application/json", "Ocp-Apim-Subscription-Key": KEY})
        self.assertNotIn("body", call.call_args.kwargs)
        self.assertIn("registry_domain_match", result["signals"])
        self.assertIn("Example Retail Limited", str(result))
        self.assertIn("Registered", str(result))
        self.assertNotIn(KEY, str(result))
        self.assertNotIn("PRIVATE", str(result))
        self.assertNotIn("private@example.org", str(result))
        self.assertNotIn("https://www.example.co.nz", str(result))

    @patch("shopsleuth.nzbn.provider_json")
    def test_lookalikes_ended_or_missing_websites_do_not_corroborate(self, call):
        for row in ([], [{"url":"https://example.co.nz.evil.org"}],
                    [{"url":"https://community.example.co.nz"}],
                    [{"url":"https://evil.org@example.co.nz"}],
                    [{"url":"https://example.co.nz", "endDate":"2020-01-01"}],
                    [{"url":"https://example.co.nz", "isPublic":False}],
                    [{"otherField":"https://example.co.nz"}],
                    [{"websiteUrl":"https://example.co.nz"}],
                    [{"url":"https://example.co.nz", "startDate":"2999-01-01T00:00:00Z"}]):
            with self.subTest(row=row):
                call.return_value = entity(websites=row)
                result = nzbn.lookup(NUMBER, "example.co.nz", KEY)
                self.assertEqual(result["signals"], [])
                self.assertNotIn("Example Retail Limited", str(result))

    @patch("shopsleuth.nzbn.provider_json")
    def test_non_corporate_or_unsafe_response_suppressed(self, call):
        for updates in ({"entityTypeCode":"Sole_Trader", "entityName":"PRIVATE PERSON"},
                        {"entityTypeCode":"Trading_Trust", "entityName":"PRIVATE PERSON"},
                        {"entityTypeCode":"UNKNOWN"}, {"privacySettings":{"namePrivateInformation":True}}, {"entityName":"<script>alert()</script>"},
                        {"entityName":KEY}, {"entityStatusCode":"unknown"}):
            with self.subTest(updates=updates):
                call.return_value = entity(**updates)
                result = nzbn.lookup(NUMBER, "example.co.nz", KEY)
                self.assertEqual(result["signals"], [])
                self.assertNotIn("PRIVATE", str(result))
                self.assertNotIn(KEY, str(result))
                self.assertNotIn("<script>", str(result))
        call.return_value = entity(nzbn="0000000000000")
        with self.assertRaises(ValueError):
            nzbn.lookup(NUMBER, "example.co.nz", KEY)

    @patch("shopsleuth.nzbn.provider_json")
    def test_valid_codified_liquidation_only_on_domain_match(self, call):
        call.return_value = entity(entityStatusCode="60")
        result = nzbn.lookup(NUMBER, "example.co.nz", KEY)
        self.assertIn("registry_registration_concern", result["signals"])
        self.assertIn("In liquidation", str(result))
        result = nzbn.lookup(NUMBER, "other.co.nz", KEY)
        self.assertEqual(result["signals"], [])
        self.assertNotIn("In liquidation", str(result))

    @patch("shopsleuth.nzbn.provider_json")
    def test_invalid_number_no_requests(self, call):
        self.assertTrue(nzbn.valid_number(NUMBER))
        for invalid in (None, 9429000106078, "../../entities", "0123456789012", "9429000106079"):
            self.assertIsNone(nzbn.lookup(invalid, "example.co.nz", KEY))
        self.assertIsNone(nzbn.lookup(NUMBER, "http://user@example.co.nz", KEY))
        self.assertIsNone(nzbn.lookup(NUMBER, "file://example.co.nz", KEY))
        call.assert_not_called()

    def test_settings_off_shared_only_environment_locks_and_redaction(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {}, clear=True):
            path = str(Path(temp) / "test.sqlite3")
            key = Fernet.generate_key().decode()
            db.initialise(path)
            self.assertFalse(settings.read_settings(path,key)["providers"]["nzbn"]["active"])
            self.assertNotIn("NZBN_API_KEY",settings.worker_settings(path,key)[1])
            settings.save_settings(path,key,{"revision":0,"providers":{"nzbn":{"secret":KEY,"enabled":True}}})
            self.assertNotIn(KEY,str(settings.read_settings(path,key)))
            self.assertEqual(settings.worker_settings(path,key)[1]["NZBN_API_KEY"],KEY)
            self.assertNotIn("nzbn",profile.read_profile(path,key,"test","session-key")["providers"])
            with self.assertRaises(settings.InvalidSettings):
                profile.save_profile(path,key,"test","session-key",{"revision":0,"keys":{"nzbn":"override-secret"}})
            with patch.dict(os.environ,{"NZBN_API_KEY":"","SHOPSLEUTH_NZBN_ENABLED":"1"}):
                view=settings.read_settings(path,key)["providers"]["nzbn"]
                self.assertFalse(view["active"])
                self.assertEqual(view["field_sources"]["secret"],"env")
                self.assertEqual(view["locked"]["secret"],"NZBN_API_KEY")
                self.assertNotIn("NZBN_API_KEY",settings.worker_settings(path,key)[1])

    @patch("shopsleuth.nzbn.provider_json")
    def test_admin_probe_fixed_read_and_actionable_errors(self, call):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ,{},clear=True):
            path=str(Path(temp)/"test.sqlite3"); key=Fernet.generate_key().decode()
            db.initialise(path)
            with self.assertRaises(provider_probe.ProbeConfiguration):
                provider_probe.probe(path,key,"nzbn")
            call.assert_not_called()
            settings.save_settings(path,key,{"revision":0,"providers":{"nzbn":{"secret":KEY}}})
            call.return_value=entity()
            self.assertIn("No shopper data was sent",provider_probe.probe(path,key,"nzbn"))
            self.assertEqual(call.call_args.args,(nzbn.API+nzbn.FIXTURE,))
            call.side_effect=ProviderHTTPError(401)
            with self.assertRaisesRegex(provider_probe.ProbeConfiguration,"subscription key"):
                provider_probe.probe(path,key,"nzbn")
            call.side_effect=ProviderHTTPError(429)
            with self.assertRaisesRegex(provider_probe.ProbeUnavailable,"request limit"):
                provider_probe.probe(path,key,"nzbn")
