"""Shared urlscan credential, separate usage controls, and protected destinations."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from cryptography.fernet import Fernet
from shopsleuth import active_scans, db, profile, provider_probe, settings, sources, urlscan
from shopsleuth.fetch import UnsafeURL

KEY = "fixture-single-urlscan-key"
OTHER = "fixture-other-urlscan-key"
PUBLIC_HOST = "https://shop.example.com/product"
QUOTA = {"limits": {"private": {period: {"limit": 3, "remaining": 3, "used": 0}
                              for period in ("day", "hour", "minute")}}}


class SharedURLScanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = str(Path(temp.name) / "db.sqlite")
        self.key = Fernet.generate_key().decode()
        db.initialise(self.path)
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def save(self, providers):
        rev = settings.read_settings(self.path, self.key)["revision"]
        return settings.save_settings(self.path, self.key, {"revision": rev, "providers": providers})

    def legacy(self, values):
        with db.connection(self.path) as con:
            con.execute("INSERT INTO runtime_settings(id,revision,payload,updated_at) VALUES(1,1,?,0)",
                        (settings.cipher(self.key).encrypt(json.dumps(values).encode()),))

    def snapshot(self, owner=None):
        return settings.worker_settings(self.path, self.key, owner)[1]

    def check_key(self, key, owner=None):
        s = self.snapshot(owner)
        self.assertEqual(s["URLSCAN_API_KEY"], key)
        self.assertEqual(s["URLSCAN_PRIVATE_API_KEY"], key)

    def test_single_save_enables_both_operations_and_separate_caps(self):
        data = self.save({"urlscan": {"secret": KEY, "enabled": True, "request_limit": 8},
                          "urlscan_private": {"enabled": True, "daily_limit": 3, "scan_monthly_limit": 10}})
        self.assertNotIn(KEY, str(data))
        self.check_key(KEY)
        self.assertEqual(data["providers"]["urlscan"]["request_limit"], 8)
        self.assertEqual(data["providers"]["urlscan_private"]["daily_limit"], 3)
        with db.connection(self.path) as con:
            _, values = settings.load(con, settings.cipher(self.key))
        self.assertEqual(values["urlscan"]["secret"], KEY)
        self.assertNotIn("secret", values["urlscan_private"])
        self.save({"urlscan": {"enabled": False}})
        self.assertNotIn("URLSCAN_API_KEY", self.snapshot())
        self.assertEqual(self.snapshot()["URLSCAN_PRIVATE_API_KEY"], KEY)
        self.save({"urlscan": {"clear_secret": True}})
        self.assertNotIn("URLSCAN_PRIVATE_API_KEY", self.snapshot())

    def test_legacy_single_key_used_by_both_and_env_precedence(self):
        self.legacy({"urlscan": {"enabled": True}, "urlscan_private": {"enabled": True, "secret": KEY}})
        self.check_key(KEY)
        with patch.dict(os.environ, {"URLSCAN_PRIVATE_API_KEY": OTHER}):
            self.check_key(OTHER)
            data = settings.read_settings(self.path, self.key)
            self.assertEqual(data["providers"]["urlscan"]["locked"]["secret"], "URLSCAN_PRIVATE_API_KEY")
            with self.assertRaises(settings.InvalidSettings):
                self.save({"urlscan": {"secret": KEY}})
        with patch.dict(os.environ, {"URLSCAN_API_KEY": KEY, "URLSCAN_PRIVATE_API_KEY": OTHER}):
            self.assertNotIn("URLSCAN_API_KEY", self.snapshot())
            self.assertNotIn("URLSCAN_PRIVATE_API_KEY", self.snapshot())
            self.assertTrue(settings.read_settings(self.path, self.key)["providers"]["urlscan"]["credential_conflict"])

    def test_different_saved_keys_refuse_until_one_is_saved(self):
        self.legacy({"urlscan": {"enabled": True, "secret": KEY},
                     "urlscan_private": {"enabled": True, "secret": OTHER}})
        self.assertNotIn("URLSCAN_API_KEY", self.snapshot())
        self.assertNotIn("URLSCAN_PRIVATE_API_KEY", self.snapshot())
        data = settings.read_settings(self.path, self.key)
        self.assertTrue(data["providers"]["urlscan"]["credential_conflict"])
        self.assertNotIn(KEY, str(data))
        self.assertNotIn(OTHER, str(data))
        with self.assertRaises(settings.InvalidSettings):
            self.save({"urlscan": {"secret": KEY}, "urlscan_private": {"secret": OTHER}})
        self.save({"urlscan": {"secret": KEY}})
        self.check_key(KEY)

    def test_one_personal_key_for_both_owner_only(self):
        self.save({"urlscan": {"secret": KEY, "enabled": True}, "urlscan_private": {"enabled": True}})
        info = profile.save_profile(self.path, self.key, "owner", "fixture-session",
                                    {"revision": 0, "keys": {"urlscan": OTHER}})
        self.assertIn("urlscan", info["providers"])
        self.assertNotIn("urlscan_private", info["providers"])
        self.assertNotIn(OTHER, str(info))
        self.check_key(OTHER, "owner")
        self.check_key(KEY, "other-owner")
        profile.save_profile(self.path, self.key, "owner", "fixture-session",
                             {"revision": 1, "keys": {"urlscan": None}})
        self.check_key(KEY, "owner")

    def test_legacy_conflicting_personal_keys_cannot_fall_back_to_global(self):
        self.save({"urlscan": {"secret": KEY, "enabled": True}, "urlscan_private": {"enabled": True}})
        legacy = settings.cipher(self.key).encrypt(json.dumps({"owner": "owner",
            "keys": {"urlscan": OTHER, "urlscan_private": "fixture-third-key"}}).encode())
        with db.connection(self.path) as con:
            con.execute("INSERT INTO user_profiles(owner,revision,payload,updated_at) VALUES(?,1,?,0)", ("owner", legacy))
        self.assertTrue(profile.read_profile(self.path,self.key,"owner","fixture-session")["providers"]["urlscan"]["conflict"])
        self.assertNotIn("URLSCAN_API_KEY", self.snapshot("owner"))
        self.assertNotIn("URLSCAN_PRIVATE_API_KEY", self.snapshot("owner"))
        self.check_key(KEY, "other-owner")
        profile.save_profile(self.path,self.key,"owner","fixture-session",{"revision":1,"keys":{"urlscan":OTHER}})
        self.check_key(OTHER, "owner")

    def test_clear_requires_unlocked_enabled_checks(self):
        self.save({"urlscan": {"secret": KEY, "enabled": True}, "urlscan_private": {"enabled": True}})
        with patch.dict(os.environ, {"SHOPSLEUTH_URLSCAN_PRIVATE_ENABLED": "1"}):
            with self.assertRaises(settings.InvalidSettings):
                self.save({"urlscan": {"clear_secret": True}})
            self.check_key(KEY)

    def test_one_probe_tests_enabled_features_without_scan(self):
        self.save({"urlscan": {"secret": KEY, "enabled": True}, "urlscan_private": {"enabled": True}})
        with patch.object(urlscan, "provider_json", return_value={"results": []}) as search, \
             patch.object(active_scans, "provider_json", return_value=QUOTA) as quota:
            message = provider_probe.probe(self.path, self.key, "urlscan")
        self.assertIn("Previous scans:", message)
        self.assertIn("New scans:", message)
        search.assert_called_once()
        quota.assert_called_once()
        self.assertEqual(search.call_args.kwargs["headers"], {"API-Key": KEY})
        self.assertEqual(quota.call_args.kwargs["headers"], {"API-Key": KEY})
        self.assertTrue(quota.call_args.args[0].endswith("/quotas"))
        self.assertNotIn("body", quota.call_args.kwargs)


class ProtectedDestinationTests(unittest.TestCase):
    def test_private_and_mixed_dns_never_submitted(self):
        for address in ("127.0.0.1", "10.0.0.7", "100.64.0.2", "169.254.169.254", "::1", "fd00::1"):
            with self.subTest(address=address), patch("shopsleuth.fetch.socket.getaddrinfo", return_value=[
                (0,0,0,"",("93.184.216.34",443)), (0,0,0,"",(address,443))
            ]), patch.object(active_scans, "provider_json") as scan, patch.object(sources,"provider_json") as threat:
                for name in active_scans.LABELS:
                    with self.assertRaises(UnsafeURL):
                        active_scans.run_scan(name, KEY, PUBLIC_HOST)
                self.assertEqual(sources.threat(PUBLIC_HOST, settings={"WEB_RISK_API_KEY": KEY}), [])
                scan.assert_not_called()
                threat.assert_not_called()

    def test_previous_scan_search_rejects_private_resolved_domain(self):
        with patch("shopsleuth.fetch.socket.getaddrinfo", return_value=[(0,0,0,"",("10.0.0.8",443))]), \
             patch.object(urlscan,"provider_json") as api:
            self.assertEqual(urlscan.lookup("https://www.shop.com/product", (), {"URLSCAN_API_KEY": KEY}), [])
            api.assert_not_called()

    def test_literal_or_blocked_host_rejected_before_provider(self):
        with patch.object(active_scans, "provider_json") as scan, patch("shopsleuth.fetch.socket.getaddrinfo") as dns:
            for url in ("https://192.0.2.1/product", "https://shop.local/product", "https://shop.example.com/product"):
                with self.assertRaises(ValueError):
                    active_scans.run_scan("urlscan_private", KEY, url, ("example.com",))
            scan.assert_not_called()
            dns.assert_not_called()


if __name__ == "__main__":
    unittest.main()
