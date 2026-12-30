"""Shopper entry convenience must not weaken strict fetch validation."""
import unittest
import tempfile
import time
import json
from pathlib import Path
from cryptography.fernet import Fernet
from shopsleuth.web import create_app
from shopsleuth.db import connection
from shopsleuth.fetch import normalise, normalise_shopper_url, UnsafeURL

class ShopperEntryTests(unittest.TestCase):
    def test_bare_domain_and_path(self):
        for raw, expected in [
            ("example.co.nz", "https://example.co.nz/"),
            (" WWW.example.com/product?q=item ", "https://www.example.com/product?q=item"),
            ("http://example.com", "http://example.com/"),
        ]:
            self.assertEqual(normalise_shopper_url(raw), expected)
        with self.assertRaises(UnsafeURL):
            normalise("example.co.nz")

    def test_invalid_entry(self):
        for raw in ("localhost","127.0.0.1","192.168.1.1","foo.internal",
                    "foo.home.arpa", "file:///example.com", "example.com:8080",
                    "https://user:password@example.com", "user@example.com",
                    "//example.com", "example.com\\foo", "ftp://example.com"):
            with self.subTest(raw=raw), self.assertRaises(UnsafeURL):
                normalise_shopper_url(raw)
        with self.assertRaises(UnsafeURL):
            normalise_shopper_url("shop.example.com", ("example.com",))

    def test_signed_out_entry_has_no_example_report(self):
        with tempfile.TemporaryDirectory() as temp:
            app = create_app(dict(TESTING=True, DATABASE=str(Path(temp) / "db"),
                APP_URL="https://shop.example", OIDC_ISSUER="https://auth.example/application/o/shop/",
                OIDC_CLIENT_ID="fixture", OIDC_CLIENT_SECRET="fixture", SECRET_KEY="x"*40,
                ALLOWED_GROUPS=("users",), OIDC_ADMIN_GROUPS=("admins",),
                SHOPSLEUTH_SETTINGS_KEY=Fernet.generate_key().decode()))
            response = app.test_client().get("/")
            self.assertEqual(response.status_code, 200)
            self.assertIn("Sign in to check a link", response.get_data(as_text=True))
            self.assertNotIn("sample-report", response.get_data(as_text=True))
            self.assertNotIn("Illustrative example only", response.get_data(as_text=True))
            self.assertEqual(app.test_client().get("/api/jobs").status_code,401)

    def test_authenticated_entry_uses_same_queue_boundary(self):
        with tempfile.TemporaryDirectory() as temp:
            db = str(Path(temp) / "db")
            app = create_app(dict(TESTING=True, DATABASE=db, APP_URL="https://shop.example",
                OIDC_ISSUER="https://auth.example/application/o/shop/", OIDC_CLIENT_ID="fixture",
                OIDC_CLIENT_SECRET="fixture", SECRET_KEY="x"*40, ALLOWED_GROUPS=("users",),
                OIDC_ADMIN_GROUPS=("admins",), SHOPSLEUTH_SETTINGS_KEY=Fernet.generate_key().decode()))
            sid = "a"*43
            with connection(db) as conn:
                conn.execute("INSERT INTO sessions VALUES (?, ?, ?)", (sid,json.dumps({"owner":"alice","csrf":"fixture"}),int(time.time())+300))
            client = app.test_client()
            client.set_cookie("__Host-shopsleuth",sid,secure=True)
            headers = {"X-CSRF-Token":"fixture"}
            response = client.post("/api/jobs",json={"url":"example.co.nz"},headers=headers)
            self.assertEqual(response.status_code,202)
            with connection(db) as conn:
                row = conn.execute("SELECT url FROM jobs WHERE id=?",(response.json["id"],)).fetchone()
                self.assertEqual(row["url"],"https://example.co.nz/")
            for url in ("127.0.0.1", "example.internal", "example.com:8080"):
                self.assertEqual(client.post("/api/jobs",json={"url":url},headers=headers).status_code,400)
