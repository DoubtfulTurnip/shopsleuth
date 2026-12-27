import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from cryptography.fernet import Fernet
from shopsleuth import db, settings, sources, urlscan, threat_feeds, provider_probe, nzbn

KEY = "fixture-key-only"
URL = "https://example.com/products/kettle"

class SecurityUsageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = str(Path(temp.name) / "db.sqlite")
        self.key = Fernet.generate_key().decode()
        db.initialise(self.path)
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def save(self,name,fields):
        return settings.save_settings(self.path,self.key,{"revision":settings.read_settings(self.path,self.key)["revision"],"providers":{name:fields}})

    def reserve(self,name):
        return settings.reserve_security(self.path,self.key,name)

    def usage(self,name):
        return settings.read_settings(self.path,self.key)["providers"][name]["usage"]

    def test_atomic_cap_shared_by_concurrent_workers_and_keys(self):
        self.save("web_risk",{"secret":KEY,"request_limit":3})
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(lambda _:self.reserve("web_risk"),range(12))),3)
        self.assertEqual(self.usage("web_risk")["count"],3)
        self.save("web_risk",{"secret":"different-fixture-key"})
        self.assertFalse(self.reserve("web_risk"))
        self.assertNotIn(KEY,str(self.usage("web_risk")))
        # A new UTC period has its own allowance.
        with patch("shopsleuth.settings.security_period",return_value="2099-01"):
            self.assertTrue(self.reserve("web_risk"))

    def test_failed_probe_consumes_same_cap_as_lookup_and_never_retries(self):
        self.save("web_risk",{"secret":KEY,"request_limit":1})
        with patch("shopsleuth.provider_probe.provider_json",side_effect=ValueError("fixture failure")) as remote:
            with self.assertRaises(ValueError):
                provider_probe.probe(self.path,self.key,"web_risk")
            remote.assert_called_once()
            with self.assertRaisesRegex(provider_probe.ProbeUnavailable,"no request was sent"):
                provider_probe.probe(self.path,self.key,"web_risk")
            remote.assert_called_once()
        with patch("shopsleuth.sources.provider_json") as remote, patch("shopsleuth.sources.pinned_ip", return_value="93.184.216.34"):
            with self.assertRaises(db.SecurityAllowance):
                sources.threat(URL,settings={"WEB_RISK_API_KEY":"personal-fixture"},reserve_security=self.reserve)
            remote.assert_not_called()
            self.assertEqual(sources.threat(URL+"?private=1",settings={"WEB_RISK_API_KEY":KEY},reserve_security=self.reserve),[])
        self.assertEqual(self.usage("web_risk")["count"],1)

    def test_local_feed_matches_cost_nothing_and_failed_refresh_counts(self):
        self.save("phishtank",{"secret":KEY,"request_limit":1})
        with patch("shopsleuth.threat_feeds.download",return_value={threat_feeds.indicator(URL)}) as download:
            for now in (1000,1200):
                threat_feeds.lookup(self.path,self.key,"phishtank",KEY,URL,now=now,reserve_security=self.reserve)
            download.assert_called_once()
            self.assertEqual(self.usage("phishtank")["count"],1)
            with self.assertRaises(db.SecurityAllowance):
                threat_feeds.lookup(self.path,self.key,"phishtank",KEY,URL,now=5000,reserve_security=self.reserve)
            download.assert_called_once()
        self.save("urlhaus",{"secret":KEY,"request_limit":1})
        with patch("shopsleuth.threat_feeds.download",side_effect=threat_feeds.FeedUnavailable()):
            with self.assertRaises(threat_feeds.FeedUnavailable):
                threat_feeds.snapshot(self.path,self.key,"urlhaus",KEY,now=5000,reserve_security=self.reserve)
        self.assertEqual(self.usage("urlhaus")["count"],1)

    def test_urlscan_and_registry_no_eligible_address_no_request(self):
        for name in ("urlscan","nzbn"):
            self.save(name,{"secret":KEY,"request_limit":0})
        with patch("shopsleuth.urlscan.approved_domain",return_value=True),patch("shopsleuth.urlscan.sightings") as upstream:
            with self.assertRaises(db.SecurityAllowance):
                urlscan.lookup(URL,(),{"URLSCAN_API_KEY":KEY},reserve_security=self.reserve)
            upstream.assert_not_called()
        with patch("shopsleuth.nzbn.provider_json") as upstream:
            with patch("shopsleuth.nzbn.valid_number",return_value=True):
                with self.assertRaises(db.SecurityAllowance):
                    nzbn.lookup("1234567890123","example.com",KEY,reserve_security=self.reserve)
            self.assertIsNone(nzbn.lookup("invalid","example.com",KEY,reserve_security=self.reserve))
            upstream.assert_not_called()

    def test_environment_locks_and_invalid_values_fail_closed(self):
        self.save("urlscan",{"request_limit":2})
        with patch.dict(os.environ,{"SHOPSLEUTH_URLSCAN_REQUEST_LIMIT":"invalid"}):
            record=settings.read_settings(self.path,self.key)["providers"]["urlscan"]
            self.assertEqual(record["request_limit"],0)
            self.assertEqual(record["field_sources"]["request_limit"],"env")
            self.assertFalse(self.reserve("urlscan"))
            with self.assertRaises(settings.InvalidSettings):
                self.save("urlscan",{"request_limit":3})
        for bad in (-1,10001,True,"3"):
            with self.assertRaises(settings.InvalidSettings): self.save("urlscan",{"request_limit":bad})

    def test_active_monthly_cap_and_current_lowered_cap(self):
        self.save("checkphish",{"secret":KEY,"daily_limit":3,"scan_monthly_limit":1})
        self.assertTrue(settings.reserve_scan(self.path,self.key,"checkphish",3,1))
        with db.connection(self.path) as con:
            con.execute("UPDATE active_scan_usage SET last_started=0")
        self.assertFalse(settings.reserve_scan(self.path,self.key,"checkphish",3,1))
        self.assertEqual(self.usage("checkphish")["monthly_count"],1)
        self.save("checkphish",{"scan_monthly_limit":0})
        self.assertFalse(settings.reserve_scan(self.path,self.key,"checkphish",3,775))
        with patch("shopsleuth.active_scans.run_scan") as scan:
            with self.assertRaisesRegex(provider_probe.ProbeConfiguration,"no request was sent"):
                provider_probe.probe(self.path,self.key,"checkphish")
            scan.assert_not_called()
