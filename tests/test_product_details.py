"""Owner-only product hints, safe queue behaviour and price history."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from shopsleuth import db, product_details, worker
from shopsleuth.web import create_app
from cryptography.fernet import Fernet


URL = "https://retailer.example/item"
SECRET = "s" * 40
HEADERS = {"X-CSRF-Token": "fixture"}


def fixture(price="50.00", currency="NZD", variant="Red", url=URL, condition="NewCondition"):
    return {
        "evidence": [{"source": "Retailer website", "url": url, "signals": []}],
        "shopping": {"product": {"listing": {"name": "Example Desk Lamp", "brand": "Example",
            "mpn": "LMP-1", "gtin": "4006381333931", "variants": {"color": variant},
            "condition": condition, "currency": currency, "price": price}}},
    }


class ProductDetailsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = str(Path(temp.name) / "test.db")
        self.key = Fernet.generate_key().decode()
        self.app = create_app({
            "TESTING": True, "DATABASE": self.path, "APP_URL": "https://shop.example",
            "OIDC_ISSUER": "https://auth.example/", "OIDC_CLIENT_ID": "test", "OIDC_CLIENT_SECRET": "test",
            "SECRET_KEY": SECRET, "ALLOWED_GROUPS": ("users",), "SHOPSLEUTH_SETTINGS_KEY": self.key,
        })
        self.alice = self.user("alice")
        self.bob = self.user("bob")
        self.guest = self.app.test_client()

    def user(self, owner):
        client = self.app.test_client()
        sid = owner[0] * 43
        with db.connection(self.path) as conn:
            conn.execute("INSERT INTO sessions VALUES (?,?,?)", (sid,
                json.dumps({"owner": owner, "csrf": "fixture"}), int(time.time()) + 300))
        client.set_cookie("__Host-shopsleuth", sid, secure=True)
        return client

    def test_hint_dedupe_encrypted_owner_scoped_and_never_shared(self):
        data = {"url": URL, "product_name": "Example Desk Lamp", "product_model": "LMP-1", "product_barcode": "4006381333931"}
        def submit(data):
            r = self.alice.post("/api/jobs", json=data, headers=HEADERS)
            self.assertEqual(r.status_code, 202, r.json)
            return r.json["id"]
        first = submit(data)
        self.assertEqual(submit(data), first)
        self.assertNotEqual(submit({**data, "product_model": "LMP-2"}), first)
        self.assertNotEqual(submit({"url": URL}), first)
        with db.connection(self.path) as conn:
            row = conn.execute("SELECT * FROM job_product_hint WHERE job_id=?", (first,)).fetchone()
            self.assertNotIn(b"Example Desk Lamp", row["payload"])
            self.assertNotIn(b"LMP-1", row["payload"])
            self.assertEqual(product_details.decode(SECRET, row["payload"], URL)["mpn"], "LMP-1")
            self.assertIsNone(product_details.decode("wrong" * 8, row["payload"], URL))
            self.assertIsNone(product_details.decode(SECRET, row["payload"],
                                                     "https://retailer.example/medical-device"))
            for table in ("community_eligibility", "share_candidates"):
                self.assertIsNone(conn.execute(f"SELECT * FROM {table} WHERE job_id=?", (first,)).fetchone())
        self.assertEqual(self.bob.get("/api/jobs/" + first).status_code, 404)
        self.assertEqual(self.guest.get("/api/jobs/" + first).status_code, 401)

    def test_invalid_hint_rejected(self):
        for data in [
            {"product_barcode": "4006381333932"}, {"product_name": "person@example.com"},
            {"product_name": "https://private.example"}, {"product_name": "Account password"},
            {"product_model": "Bearer" + "x" * 30}, {"product_model": ["x"]}, {"product_brand": "Example"},
            {"url": URL + "?token=private", "product_name": "Example lamp"},
            {"url": URL + "#private", "product_name": "Example lamp"},
            {"product_name": "Example lamp", "active_scans": ["checkphish"]},
        ]:
            with self.subTest(data=data):
                self.assertEqual(self.alice.post("/api/jobs", json={"url": URL, **data}, headers=HEADERS).status_code, 400)

    def test_sensitive_product_clues_rejected_before_enqueue(self):
        for data in (
            {"product_name": "Adult product"},
            {"product_name": "Example lamp", "product_brand": "Medical products"},
            {"product_name": "Example lamp", "product_model": "NSFW-1"},
            {"url": "https://retailer.example/medical-device", "product_name": "Example lamp"},
        ):
            with self.subTest(data=data):
                result = self.alice.post("/api/jobs", json={"url": URL, **data}, headers=HEADERS)
                self.assertEqual(result.status_code, 400, result.json)
                self.assertEqual(result.json["error"],
                                 "Do not enter sensitive product details. You can skip this question.")
        with db.connection(self.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)
        result = self.alice.post("/api/jobs", json={"url": URL, "product_name": "Example Desk Lamp"},
                                 headers=HEADERS)
        self.assertEqual(result.status_code, 202)
        # The optional-clue restriction does not block an ordinary URL check.
        result = self.alice.post("/api/jobs", json={"url": "https://retailer.example/medical-device"},
                                 headers=HEADERS)
        self.assertEqual(result.status_code, 202)

    def test_legacy_sensitive_hint_cannot_reach_research(self):
        import base64
        jid = self.alice.post("/api/jobs", json={"url": URL, "product_name": "Example lamp"},
                              headers=HEADERS).json["id"]
        payload = Fernet(base64.urlsafe_b64encode(product_details._key(SECRET, "encryption"))).encrypt(
            json.dumps({"name": "Adult product", "brand": "", "mpn": "", "gtin": "", "variants": {}}).encode())
        with db.connection(self.path) as conn:
            conn.execute("UPDATE job_product_hint SET payload=? WHERE job_id=?", (payload, jid))
        with patch.object(worker.Config, "DATABASE", self.path), patch.object(worker.Config, "SECRET_KEY", SECRET), \
             patch.object(worker.Config, "SHOPSLEUTH_SETTINGS_KEY", self.key), \
             patch.object(worker, "claim", side_effect=[db.claim(self.path), StopIteration]), \
             patch.object(worker, "investigate", return_value=fixture()) as investigate:
            with self.assertRaises(StopIteration):
                worker.run()
        self.assertNotIn("product_hint", investigate.call_args.kwargs)
        self.assertNotIn("research_cache", investigate.call_args.kwargs)
        self.assertNotIn("classify", investigate.call_args.kwargs)
        self.assertNotIn("Adult product", str(investigate.call_args))
    def test_worker_passes_only_opt_in_hint_and_not_private_notes(self):
        jid = self.alice.post("/api/jobs", json={"url": URL, "product_name": "Example Desk Lamp",
            "product_model": "LMP-1", "notes": "Sensitive owner note"}, headers=HEADERS).json["id"]
        with patch.object(worker.Config, "DATABASE", self.path), patch.object(worker.Config, "SECRET_KEY", SECRET), \
             patch.object(worker.Config, "SHOPSLEUTH_SETTINGS_KEY", self.key), \
             patch.object(worker, "claim", side_effect=[db.claim(self.path), StopIteration]), \
             patch.object(worker, "investigate", return_value=fixture()) as investigate:
            with self.assertRaises(StopIteration):
                worker.run()
        options = investigate.call_args.kwargs
        self.assertEqual(options["product_hint"]["mpn"], "LMP-1")
        self.assertNotIn("Sensitive owner note", str(options))
        self.assertNotIn("research_cache", options)
        self.assertNotIn("classify", options)
        self.assertNotIn("active_scans", options)
        self.assertEqual(db.get_job(self.path, "alice", jid)["status"], "done")

    def record(self, owner, report, *, url=URL, age=0):
        jid = db.enqueue(self.path, owner, url, refresh=True, jobs_per_hour=100)
        self.assertEqual(db.claim(self.path)["id"], jid)
        db.finish(self.path, jid, report)
        at = int(time.time()) - age
        with db.connection(self.path) as conn:
            conn.execute("UPDATE jobs SET created=?,started=?,finished=? WHERE id=?", (at, at, at, jid))
        return jid

    def test_history_only_exact_same_owner_listing_variant_currency(self):
        self.record("alice", fixture(price="99.00"), age=86400)
        self.record("bob", fixture(price="1.00"), age=86400)
        self.record("alice", fixture(price="20.00", variant="Blue"), age=86000)
        self.record("alice", fixture(price="22.00", currency="USD"), age=85000)
        self.record("alice", fixture(price="23.00", condition="UsedCondition"), age=84000)
        other = URL + "-alt"
        self.record("alice", fixture(price="24.00", url=other), url=other, age=83000)
        legacy = fixture(price="25.00")
        legacy["shopping"]["product"]["listing"].pop("variants")
        self.record("alice", legacy, age=82000)
        rendered = fixture(price="26.00")
        rendered["evidence"][0]["source"] = "Retailer website via renderer"
        self.record("alice", rendered, age=81000)
        current = self.record("alice", fixture(price="50.00"))
        api = self.alice.get("/api/jobs/" + current)
        self.assertEqual(api.status_code, 200)
        history = api.json["report"]["shopping"]["price_history"]
        self.assertEqual([item["price"] for item in history], ["99.00", "50.00"])
        self.assertTrue(all(item["kind"] == "listed price" and item["retailer"] == "retailer.example"
                            and item["currency"] == "NZD" for item in history))
        stored = db.get_job(self.path, "alice", current)
        self.assertNotIn("price_history", stored["report"]["shopping"])
        self.assertNotIn("price_history_summary", stored["report"]["shopping"])
        self.assertEqual(api.json["report"]["shopping"]["price_history_summary"]["direction"],"lower")
        self.assertEqual(api.json["report"]["shopping"]["price_history_summary"]["change"],"49.00")
        self.assertEqual(self.bob.get("/api/jobs/" + current).status_code, 404)
        self.assertEqual(self.guest.get("/api/jobs/" + current).status_code, 401)
