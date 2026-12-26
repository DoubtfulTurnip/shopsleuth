import json
import time
import unittest
from unittest.mock import patch, MagicMock
from flask import redirect
from shopsleuth import db, oidc_refresh
from shopsleuth.web import create_app
import test_identity_admin as fixture
from test_identity_admin import MOCK_AUTH, MOCK_TOKEN, ISSUER, BASE

TOKEN = "synthetic-refresh-token"
ROTATED = "synthetic-rotated-token"
CLIENT = {"client_id":"fixture","client_secret":"test-secret"}

class AutomaticGroupTests(unittest.TestCase):
    setUp = fixture.IdentityTests.setUp

    def login_with_token(self, groups=("shoppers","admins"), enabled=True):
        self.app = create_app(self.config | {"OIDC_SCOPE": "openid profile offline_access" if enabled else "openid profile"})
        self.client = self.app.test_client()
        with patch(MOCK_AUTH, return_value=redirect(ISSUER+"authorize")):
            self.assertEqual(self.client.get("/login").status_code,302)
        with patch(MOCK_TOKEN, return_value={"userinfo":{"iss":ISSUER,"sub":"subject","groups":list(groups)},"refresh_token":TOKEN}):
            self.assertEqual(self.client.get("/oauth/callback").status_code,302)
        self.sid = self.client.get_cookie("__Host-shopsleuth").value

    def row(self):
        with db.connection(self.path) as con:
            return con.execute("SELECT * FROM session_oidc_refresh WHERE sid=?",(self.sid,)).fetchone()

    def due(self):
        with db.connection(self.path) as con:
            con.execute("UPDATE session_oidc_refresh SET next_check=0 WHERE sid=?",(self.sid,))

    def fresh(self, groups):
        return {"iss":ISSUER,"sub":"subject","groups":groups},ROTATED

    def test_encrypted_grant_and_no_admin_timeout(self):
        self.login_with_token()
        with db.connection(self.path) as con:
            session=con.execute("SELECT data,expires FROM sessions WHERE id=?",(self.sid,)).fetchone()
        original=self.row()
        self.assertNotIn(TOKEN,session["data"])
        self.assertNotIn(TOKEN.encode(),original["payload"])
        self.due()
        with patch("shopsleuth.oidc_refresh.exchange", return_value=self.fresh(["shoppers","admins"])) as call:
            self.assertEqual(self.client.get(BASE).status_code,200)
            self.assertEqual(self.client.get(BASE).status_code,200)
            self.assertEqual(call.call_count,1)
            self.assertEqual(call.call_args.args[3],TOKEN)
        self.assertNotEqual(self.row()["payload"],original["payload"])
        self.assertNotIn(ROTATED.encode(),self.row()["payload"])
        with db.connection(self.path) as con:
            expires=con.execute("SELECT expires FROM sessions WHERE id=?",(self.sid,)).fetchone()[0]
        self.assertEqual(expires,session["expires"])
        self.assertEqual(self.client.get_cookie("__Host-shopsleuth").value,self.sid)
        self.due()
        with patch("shopsleuth.oidc_refresh.exchange", return_value=self.fresh(["shoppers"])) as call:
            self.assertEqual(self.client.get(BASE).status_code,403)
            self.assertEqual(call.call_args.args[3],ROTATED)
        self.assertEqual(self.client.get("/profile").status_code,200)

    def test_auto_promotion_and_revocation(self):
        self.login_with_token(groups=("shoppers",))
        self.assertEqual(self.client.get(BASE).status_code,403)
        self.due()
        with patch("shopsleuth.oidc_refresh.exchange",return_value=self.fresh(["shoppers","admins"])):
            self.assertEqual(self.client.get(BASE).status_code,200)
        self.due()
        with patch("shopsleuth.oidc_refresh.exchange",return_value=self.fresh([])):
            self.assertEqual(self.client.get(BASE).status_code,403)
        self.assertEqual(self.client.get("/api/profile").status_code,401)
        self.assertIsNone(self.row()["payload"])

    def test_transient_failure_keeps_normal_session_and_backoff(self):
        self.login_with_token()
        self.due()
        with patch("shopsleuth.oidc_refresh.exchange",side_effect=ValueError) as call:
            self.assertEqual(self.client.get(BASE).status_code,200)
            self.assertEqual(self.client.get(BASE).status_code,200)
            self.assertEqual(call.call_count,1)
        self.assertGreater(self.row()["next_check"],int(time.time()))
        self.due()
        with patch("shopsleuth.oidc_refresh.exchange",side_effect=oidc_refresh.Revoked):
            self.assertEqual(self.client.get(BASE).status_code,401)
        self.assertEqual(self.client.get("/api/profile").status_code,401)

    def test_explicit_logout_removes_grant_and_stale_lease_cannot_revive(self):
        self.login_with_token()
        self.due()
        lease,payload=oidc_refresh.acquire(self.path,self.sid)
        with db.connection(self.path) as con:
            record=con.execute("SELECT data FROM sessions WHERE id=?",(self.sid,)).fetchone()
        owner=json.loads(record["data"])["owner"]
        csrf=json.loads(record["data"])["csrf"]
        self.assertEqual(self.client.post("/logout",headers={"X-CSRF-Token":csrf}).status_code,204)
        self.assertIsNone(self.row())
        self.assertFalse(oidc_refresh.complete(self.path,self.config["SHOPSLEUTH_SETTINGS_KEY"],self.sid,owner,"old-context",lease,ROTATED,"admins"))
        self.assertIsNone(self.row())
        self.assertEqual(self.client.get(BASE).status_code,401)

    def test_stale_session_json_cannot_restore_removed_group(self):
        self.login_with_token()
        self.due()
        with patch("shopsleuth.oidc_refresh.exchange",return_value=self.fresh(["shoppers"])):
            self.assertEqual(self.client.get(BASE).status_code,403)
        with db.connection(self.path) as con:
            record=con.execute("SELECT data FROM sessions WHERE id=?",(self.sid,)).fetchone()
            data=json.loads(record["data"])
            data["admin_group"]="admins"
            con.execute("UPDATE sessions SET data=? WHERE id=?",(json.dumps(data),self.sid))
        self.assertEqual(self.client.get(BASE).status_code,403)
        self.assertEqual(self.client.get("/profile").status_code,200)

    def test_rotation_survives_transient_userinfo_failure(self):
        self.login_with_token()
        self.due()
        with patch("shopsleuth.oidc_refresh.exchange",side_effect=oidc_refresh.RetryWithToken(ROTATED)):
            self.assertEqual(self.client.get(BASE).status_code,200)
        self.due()
        with patch("shopsleuth.oidc_refresh.exchange",return_value=self.fresh(["shoppers","admins"])) as call:
            self.assertEqual(self.client.get(BASE).status_code,200)
            self.assertEqual(call.call_args.args[3],ROTATED)

    def test_opt_in_and_lease_binding(self):
        self.login_with_token(enabled=False)
        self.assertIsNone(self.row()["payload"])
        self.due()
        with patch("shopsleuth.oidc_refresh.exchange") as call:
            self.assertEqual(self.client.get(BASE).status_code,200)
            call.assert_not_called()
        self.login_with_token()
        self.due()
        self.assertIsNotNone(oidc_refresh.acquire(self.path,self.sid))
        self.assertIsNone(oidc_refresh.acquire(self.path,self.sid))
        with self.assertRaises(Exception):
            oidc_refresh.unpack(self.config["SHOPSLEUTH_SETTINGS_KEY"],"other","subject","different",self.row()["payload"])

class RefreshExchangeTests(unittest.TestCase):
    def response(self,payload,status=200):
        mock=MagicMock()
        mock.__enter__.return_value=mock
        mock.status_code=status
        mock.iter_content.return_value=[json.dumps(payload).encode()]
        return mock

    def test_endpoint_subject_and_token_rotation(self):
        metadata={"issuer":ISSUER,"token_endpoint":ISSUER+"token","userinfo_endpoint":ISSUER+"userinfo"}
        with patch("shopsleuth.oidc_refresh.requests.Session") as manager:
            client=manager.return_value.__enter__.return_value
            client.get.side_effect=[self.response(metadata),self.response({"sub":"subject","groups":["shoppers","admins"]})]
            client.post.return_value=self.response({"token_type":"Bearer","access_token":"fixture","refresh_token":ROTATED})
            claim,token=oidc_refresh.exchange({"OIDC_ISSUER":ISSUER},CLIENT,json.dumps([ISSUER,"subject"]),TOKEN)
            self.assertEqual(token,ROTATED)
            self.assertEqual(claim["groups"],["shoppers","admins"])
            self.assertFalse(client.post.call_args.kwargs["allow_redirects"])
            self.assertFalse(client.get.call_args.kwargs["allow_redirects"])
            self.assertEqual(client.post.call_args.kwargs["auth"],("fixture","test-secret"))
        with patch("shopsleuth.oidc_refresh.requests.Session") as manager:
            client=manager.return_value.__enter__.return_value
            client.get.return_value=self.response(metadata | {"token_endpoint":"https://other.example/token"})
            with self.assertRaises(ValueError):
                oidc_refresh.exchange({"OIDC_ISSUER":ISSUER},CLIENT,json.dumps([ISSUER,"subject"]),TOKEN)
            client.post.assert_not_called()
        with patch("shopsleuth.oidc_refresh.requests.Session") as manager:
            client=manager.return_value.__enter__.return_value
            client.get.side_effect=[self.response(metadata),self.response({"sub":"wrong","groups":["admins"]})]
            client.post.return_value=self.response({"token_type":"Bearer","access_token":"fixture"})
            with self.assertRaises(oidc_refresh.Revoked):
                oidc_refresh.exchange({"OIDC_ISSUER":ISSUER},CLIENT,json.dumps([ISSUER,"subject"]),TOKEN)

if __name__=="__main__":
    unittest.main()
