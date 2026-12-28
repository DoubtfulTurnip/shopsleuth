"""Question-led intake: immutable snapshots, privacy and actual research use."""
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet

from shopsleuth import community, db, intake, investigate, product_details, settings
from shopsleuth.web import create_app

URL = "https://retailer.example/item"
SECRET = "s" * 40
HEADERS = {"X-CSRF-Token": "fixture"}
ORDER = ["product_name", "product_brand", "product_model", "source", "notes", "product_barcode"]


class IntakeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "app.db")
        self.key = Fernet.generate_key().decode()
        self.app = create_app({
            "TESTING": True, "DATABASE": self.path, "APP_URL": "https://shop.example",
            "OIDC_ISSUER": "https://auth.example/", "OIDC_CLIENT_ID": "test", "OIDC_CLIENT_SECRET": "test",
            "SECRET_KEY": SECRET, "ALLOWED_GROUPS": ("users",), "SHOPSLEUTH_SETTINGS_KEY": self.key,
        })
        self.alice = self.user("alice")
        self.bob = self.user("bob")

    def user(self, owner):
        client = self.app.test_client()
        sid = owner[0] * 43
        with db.connection(self.path) as conn:
            conn.execute("INSERT INTO sessions VALUES (?,?,?)", (sid,
                json.dumps({"owner": owner, "csrf": "fixture"}), int(time.time()) + 300))
        client.set_cookie("__Host-shopsleuth", sid, secure=True)
        return client

    def create(self, **options):
        result = self.alice.post("/api/jobs", json={"url": URL, "intake": True, **options}, headers=HEADERS)
        self.assertEqual(result.status_code, 202, result.json)
        return result.json["id"]

    def order(self, job_id, order=ORDER):
        with db.connection(self.path) as conn:
            conn.execute("UPDATE job_intake SET questions=? WHERE job_id=?", (json.dumps(order), job_id))

    def post(self, job_id, field, value="", action="answer", client=None, headers=HEADERS):
        client = client or self.alice
        return client.post("/api/jobs/"+job_id+"/intake", json={"field":field,"value":value,"action":action}, headers=headers)

    def test_new_jobs_only_ask_private_optional_context(self):
        jid=self.create()
        with db.connection(self.path) as conn:
            fields=json.loads(conn.execute("SELECT questions FROM job_intake WHERE job_id=?",(jid,)).fetchone()[0])
        self.assertEqual(fields, ["source"])
        self.assertEqual(self.alice.get("/api/jobs/"+jid).json["intake"]["question"], "source")
        self.assertEqual(self.post(jid,"notes","Unexpected note").status_code,409)
        self.assertEqual(self.post(jid,"source","instagram").status_code,200)
        self.assertFalse(self.alice.get("/api/jobs/"+jid).json["intake"]["open"])

    def test_prefilled_source_or_product_details_are_private_and_not_scan_consent(self):
        for idx,details in enumerate(({"source":"instagram"}, {"product_name":"Example lamp"}, {"notes":"Private reminder"})):
            with self.subTest(details=details):
                jid=self.create(url=URL+str(idx), intake=False, **details)
                self.assertNotIn("intake", self.alice.get("/api/jobs/"+jid).json)
                self.assertEqual(self.bob.get("/api/jobs/"+jid).status_code,404)
                with db.connection(self.path) as conn:
                    for table in ("community_eligibility","share_candidates","job_active_scans"):
                        self.assertIsNone(conn.execute(f"SELECT 1 FROM {table} WHERE job_id=?", (jid,)).fetchone())
        settings.save_settings(self.path,self.key,{"revision":0,"providers":{"checkphish":{"secret":"fixture-key","daily_limit":2,"enabled":True}}})
        response=self.alice.post("/api/jobs", json={"url":URL+"-scan","source":"instagram","active_scans":["checkphish"]},headers=HEADERS)
        self.assertEqual(response.status_code,400)

    def test_prefilled_private_details_do_not_reuse_legacy_statistical_candidate(self):
        jid=self.create(intake=False,source="instagram")
        self.assertEqual(db.claim(self.path)["id"],jid)
        revision,snapshot=settings.worker_settings(self.path,self.key,owner="alice")
        scope=settings.evidence_scope(self.key,revision,snapshot,self.app.config["BLOCKED_SUFFIXES"],"alice")
        db.finish(self.path,jid,{"evidence":[]},evidence_scope=scope)
        # Older direct source-only submissions could have retained a candidate.
        with db.connection(self.path) as conn:
            conn.execute("INSERT INTO community_eligibility VALUES (?,1)",(jid,))
        new=self.create(intake=False,source="instagram")
        self.assertNotEqual(jid,new)
        with db.connection(self.path) as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM community_eligibility WHERE job_id=?",(new,)).fetchone())
            self.assertIsNotNone(conn.execute("SELECT 1 FROM community_eligibility WHERE job_id=?",(jid,)).fetchone())

    def test_order_and_owner_scope_csrf_duplicate_and_skips(self):
        jid = self.create()
        state = self.alice.get("/api/jobs/"+jid).json["intake"]
        self.assertTrue(state["open"])
        self.assertEqual(state, self.alice.get("/api/jobs/"+jid).json["intake"])
        self.assertEqual(jid, self.create())  # no duplicate job on retry
        self.assertEqual(self.bob.get("/api/jobs/"+jid).status_code, 404)
        self.assertEqual(self.post(jid, state["question"], "X", client=self.bob).status_code,404)
        self.assertEqual(self.post(jid, state["question"], "X",headers={}).status_code,403)
        self.order(jid)
        self.assertEqual(self.post(jid,"product_model","X-1").status_code,409)
        skipped=self.post(jid,"product_name",action="skip")
        self.assertEqual(skipped.status_code,200)
        self.assertEqual(skipped.json["intake"]["question"],"product_model") # no standalone brand
        self.assertEqual(self.post(jid,"product_name",action="skip").json, skipped.json)
        self.assertEqual(self.post(jid,"product_name","Late name").status_code,409)
        self.assertEqual(self.post(jid,"product_model",action="finish").status_code,200)
        self.assertFalse(self.alice.get("/api/jobs/"+jid).json["intake"]["open"])
        # No answer: eligibility and share candidacy are not changed.
        with db.connection(self.path) as conn:
            for table in ("community_eligibility","share_candidates"):
                self.assertIsNotNone(conn.execute(f"SELECT 1 FROM {table} WHERE job_id=?", (jid,)).fetchone())
        self.assertEqual(db.claim(self.path)["id"], jid)
        self.assertEqual(intake.seal(self.path,"alice",SECRET,jid),(None,False,True))

    def test_encrypted_answers_and_duplicate_ack_after_seal(self):
        jid=self.create()
        self.order(jid)
        values={"product_name":"Example Desk Lamp","product_brand":"Example","product_model":"LMP-1",
                "source":"instagram","notes":"Private reminder","product_barcode":"4006381333931"}
        self.assertEqual(db.claim(self.path)["id"],jid)
        for field in ORDER:
            answer=self.post(jid,field,values[field])
            self.assertEqual(answer.status_code,200,answer.json)
        hint,private,allowed=intake.seal(self.path,"alice",SECRET,jid)
        self.assertEqual(hint["mpn"],"LMP-1")
        self.assertEqual(hint["brand"],"Example")
        self.assertTrue(private)
        self.assertFalse(allowed)
        self.assertEqual(self.post(jid,"product_model","LMP-1").status_code,200)
        self.assertEqual(self.post(jid,"product_model","LMP-2").status_code,409)
        with db.connection(self.path) as conn:
            for table in ("share_candidates","community_eligibility","job_active_scans"):
                self.assertIsNone(conn.execute(f"SELECT 1 FROM {table} WHERE job_id=?", (jid,)).fetchone())
            payload=conn.execute("SELECT payload FROM job_product_hint WHERE job_id=?", (jid,)).fetchone()[0]
            context=conn.execute("SELECT payload FROM job_context WHERE job_id=?", (jid,)).fetchone()[0]
            self.assertNotIn(b"Example Desk Lamp",payload)
            self.assertNotIn(b"Private reminder",context)
        db.finish(self.path,jid,{"evidence":[]},community_eligible=True,share_projection={"category":"Lamp"})
        result=self.alice.get("/api/jobs/"+jid).json
        self.assertEqual(result["context"],{"source":"Instagram","notes":"Private reminder","product_clues":"not_used"})
        self.assertFalse(result["intake"]["open"])
        self.assertEqual(self.bob.get("/api/jobs/"+jid).status_code,404)
        self.assertNotEqual(self.alice.post("/api/history/"+jid+"/share",json={},headers={**HEADERS,"X-Confirm-Destructive":"yes"}).status_code,200)
        with db.connection(self.path) as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM community_eligibility WHERE job_id=?", (jid,)).fetchone())

    def test_expired_closed_invalid_sensitive_and_legacy_consent(self):
        jid=self.create()
        self.order(jid)
        for value in ("my password", "person@example.com", "https://private.example", "Adult product"):
            self.assertEqual(self.post(jid,"product_name",value).status_code,400)
        rejected = self.post(jid, "product_name", "Adult product")
        self.assertEqual(rejected.json["error"], "Do not enter sensitive product details. You can skip this question.")
        self.assertEqual(self.post(jid,"product_name","Example lamp").status_code,200)
        with db.connection(self.path) as conn:
            conn.execute("UPDATE job_intake SET deadline=? WHERE job_id=?", (int(time.time())-1,jid))
        self.assertFalse(self.alice.get("/api/jobs/"+jid).json["intake"]["open"])
        self.assertEqual(self.post(jid,"product_brand","Example").status_code,409)
        private_url=self.create(url=URL+"?token=abc")
        self.assertNotIn("intake",self.alice.get("/api/jobs/"+private_url).json)
        sensitive_url = self.create(url="https://retailer.example/medical-device")
        self.assertNotIn("intake", self.alice.get("/api/jobs/"+sensitive_url).json)
        settings.save_settings(self.path,self.key,{"revision":0,"providers":{"checkphish":{"secret":"fixture-key","daily_limit":2,"enabled":True}}})
        scan=self.create(active_scans=["checkphish"])
        self.assertNotIn("intake",self.alice.get("/api/jobs/"+scan).json)
        self.assertEqual(self.post(scan,"product_name","Lamp").status_code,409)
        with db.connection(self.path) as conn:
            self.assertEqual(json.loads(conn.execute("SELECT providers FROM job_active_scans WHERE job_id=?",(scan,)).fetchone()[0]),["checkphish"])

    def test_seal_racing_answer_has_exactly_one_outcome(self):
        jid=self.create()
        self.order(jid)
        db.claim(self.path)
        barrier=threading.Barrier(2)
        def answer():
            barrier.wait()
            try:
                intake.answer(self.path,"alice",SECRET,jid,{"field":"product_name","action":"answer","value":"Example Lamp"})
                return True
            except intake.IntakeClosed:
                return False
        def seal():
            barrier.wait()
            return intake.seal(self.path,"alice",SECRET,jid)
        with ThreadPoolExecutor(2) as pool:
            answer_future=pool.submit(answer)
            snapshot_future=pool.submit(seal)
            accepted=answer_future.result()
            hint,private,eligible=snapshot_future.result()
        self.assertEqual(bool(hint),accepted)
        self.assertEqual(private,accepted)
        self.assertEqual(eligible,not accepted)

    def test_actual_public_preflight_uses_new_snapshot_not_old_cache_or_notes(self):
        jid=self.create()
        self.order(jid)
        db.claim(self.path)
        class Cache:
            def get(self,*args): raise AssertionError("Private cache read")
            def put(self,*args): raise AssertionError("Private cache write")
        def preflight(*args, **kwargs):
            self.assertEqual(self.post(jid,"product_name","Example Lamp").status_code,200)
            self.assertEqual(self.post(jid,"product_brand",action="skip").status_code,200)
            self.assertEqual(self.post(jid,"product_model","LMP-1").status_code,200)
            self.assertEqual(self.post(jid,"source","instagram").status_code,200)
            self.assertEqual(self.post(jid,"notes","Private reminder").status_code,200)
            raise investigate.FetchFailure("HTTP 403")
        with patch.object(investigate,"site",side_effect=preflight), \
             patch.object(investigate.research,"collect",return_value=([],[],[],[],[])) as collect, \
             patch.object(investigate,"threat",return_value=[]), \
             patch.object(investigate.sources,"synthesis",return_value=None):
            report=investigate.investigate(URL,(),settings={},research_cache=Cache(),
                    seal_intake=lambda:intake.seal(self.path,"alice",SECRET,jid))
        product=collect.call_args.args[1]
        self.assertEqual(product["name"],"Example Lamp")
        self.assertEqual(product["mpn"],"LMP-1")
        self.assertTrue(product["hint_only"])
        self.assertIsNone(collect.call_args.kwargs["cache"])
        self.assertNotIn("Private reminder",str(collect.call_args))
        self.assertNotIn("instagram",str(collect.call_args))
        self.assertEqual(report["shopping"]["product"]["hint"]["name"],"Example Lamp")
        self.assertEqual(self.post(jid,"product_barcode","4006381333931").status_code,409)

    def test_opt_out_cannot_recreate_old_candidate(self):
        jid=self.create()
        self.order(jid)
        db.claim(self.path)
        community.set_sharing(self.path,"alice",False)
        community.set_sharing(self.path,"alice",True)
        self.assertEqual(intake.seal(self.path,"alice",SECRET,jid),(None,False,False))
        db.finish(self.path,jid,{"evidence":[]},community_eligible=True)
        with db.connection(self.path) as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM community_eligibility WHERE job_id=?",(jid,)).fetchone())


if __name__ == "__main__":
    unittest.main()
