"""Optional, encrypted OIDC refresh-token group synchronisation.

The normal app session remains the sign-in boundary. No refresh token is
required. Keep refresh tokens away from the browser and session JSON; a
cross-process SQLite lease prevents concurrent rotation of the same token.
"""
import hashlib
import hmac
import json
import secrets
import time
from urllib.parse import urlsplit

import requests

from .db import connection
from .settings import cipher

INTERVAL = 20 * 60
RETRY = 5 * 60
LEASE = 60
MAX_TOKEN = 16384


class Revoked(ValueError):
    """The provider definitively revoked the refresh grant."""


def _valid_token(value):
    return isinstance(value, str) and 0 < len(value) <= MAX_TOKEN and all(33 <= ord(c) <= 126 for c in value)


def binding(config, state_binding, credentials):
    identity = json.dumps([config["OIDC_ISSUER"], state_binding, credentials["client_id"], credentials["client_secret"]])
    return hmac.new(config["SECRET_KEY"].encode(), identity.encode(), hashlib.sha256).hexdigest()


def _pack(key, sid, owner, fingerprint, token):
    if not _valid_token(token):
        raise ValueError("Invalid refresh token")
    return cipher(key).encrypt(json.dumps([sid, owner, fingerprint, token]).encode())


def unpack(key, sid, owner, fingerprint, payload):
    stored = json.loads(cipher(key).decrypt(payload))
    if not isinstance(stored, list) or len(stored) != 4 or stored[:3] != [sid, owner, fingerprint] or not _valid_token(stored[3]):
        raise ValueError("Refresh context changed")
    return stored[3]


def save(path, key, sid, owner, fingerprint, token, group, *, new=False):
    # Scope is opt-in. Never persist a raw token, including when the
    # settings encryption key is unavailable.
    payload = None
    if _valid_token(token):
        try:
            payload = _pack(key, sid, owner, fingerprint, token)
        except Exception:
            pass
    with connection(path) as db:
        if not new and not db.execute("SELECT 1 FROM sessions WHERE id=? AND expires>?", (sid, int(time.time()))).fetchone():
            return
        db.execute("INSERT OR REPLACE INTO session_oidc_refresh (sid,payload,admin_group,next_check,lease,lease_until) VALUES (?,?,?,?,NULL,0)",
                   (sid, payload, group, int(time.time()) + INTERVAL))


def role(path, sid):
    with connection(path) as db:
        return db.execute("SELECT admin_group,next_check,payload IS NOT NULL AS enabled FROM session_oidc_refresh WHERE sid=?", (sid,)).fetchone()


def acquire(path, sid):
    now = int(time.time())
    lease = secrets.token_urlsafe(24)
    with connection(path) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT payload FROM session_oidc_refresh WHERE sid=? AND payload IS NOT NULL AND next_check<=? AND lease_until<=? AND EXISTS(SELECT 1 FROM sessions WHERE id=? AND expires>?)",
                         (sid, now, now, sid, now)).fetchone()
        if row is None:
            return None
        db.execute("UPDATE session_oidc_refresh SET lease=?,lease_until=? WHERE sid=?", (lease, now + LEASE, sid))
        return lease, row["payload"]


def complete(path, key, sid, owner, fingerprint, lease, token, group):
    payload = _pack(key, sid, owner, fingerprint, token)
    with connection(path) as db:
        return db.execute("UPDATE session_oidc_refresh SET payload=?,admin_group=?,next_check=?,lease=NULL,lease_until=0 WHERE sid=? AND lease=? AND EXISTS(SELECT 1 FROM sessions WHERE id=? AND expires>?)",
                          (payload, group, int(time.time()) + INTERVAL, sid, lease, sid, int(time.time()))).rowcount == 1


def retry(path, sid, lease, payload=None):
    with connection(path) as db:
        # Token might have been rotated before a network failure; retry the
        # old grant only once the backoff elapses. Never extend the app session.
        db.execute("UPDATE session_oidc_refresh SET payload=COALESCE(?,payload),next_check=?,lease=NULL,lease_until=0 WHERE sid=? AND lease=?",
                   (payload, int(time.time()) + RETRY, sid, lease))


def disable(path, sid, lease):
    with connection(path) as db:
        db.execute("UPDATE session_oidc_refresh SET payload=NULL,lease=NULL,lease_until=0 WHERE sid=? AND lease=?", (sid, lease))


def invalidate(path, sid, lease):
    with connection(path) as db:
        changed = db.execute("UPDATE session_oidc_refresh SET payload=NULL,admin_group=NULL,lease=NULL,lease_until=0 WHERE sid=? AND lease=?", (sid, lease)).rowcount
        if changed:
            db.execute("DELETE FROM sessions WHERE id=?", (sid,))
        return bool(changed)


class RetryWithToken(ValueError):
    """The token rotated but UserInfo was unavailable; keep the grant privately."""
    def __init__(self, token):
        super().__init__("OIDC UserInfo unavailable")
        self.token = token


def _origin(url):
    target = urlsplit(url)
    if (target.scheme != "https" or not target.hostname or target.username or target.password
            or target.query or target.fragment or len(url) > 2048 or any(ord(c) < 32 for c in url)):
        raise ValueError("Invalid provider endpoint")
    return target.hostname, target.port or 443


def _json(response):
    deadline = time.monotonic() + 5
    raw = bytearray()
    for chunk in response.iter_content(4096):
        raw += chunk
        if len(raw) > 131072 or time.monotonic() > deadline:
            raise ValueError("Invalid provider response")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("Invalid provider response")
    return result


def exchange(config, credentials, owner, refresh_token):
    """Use a new access token against same-issuer UserInfo; do not trust
    unsigned or stale ID-token claims from a refresh-token response.
    """
    issuer, subject = json.loads(owner)
    if issuer != config["OIDC_ISSUER"] or not isinstance(subject, str) or not subject:
        raise ValueError("Refresh identity changed")
    approved = _origin(issuer)
    kwargs = {"timeout": (3, 3), "stream": True, "allow_redirects": False}
    with requests.Session() as client:
        client.trust_env = False
        with client.get(issuer + ".well-known/openid-configuration", **kwargs) as response:
            if response.status_code != 200:
                raise ValueError("OIDC discovery unavailable")
            metadata = _json(response)
        token_endpoint, userinfo = metadata.get("token_endpoint", ""), metadata.get("userinfo_endpoint", "")
        if metadata.get("issuer") != issuer or _origin(token_endpoint) != approved or _origin(userinfo) != approved:
            raise ValueError("OIDC endpoint mismatch")
        methods = metadata.get("token_endpoint_auth_methods_supported", ["client_secret_basic"])
        form = {"grant_type": "refresh_token", "refresh_token": refresh_token}
        auth = None
        if isinstance(methods, list) and "client_secret_basic" in methods:
            auth = (credentials["client_id"], credentials["client_secret"])
        elif isinstance(methods, list) and "client_secret_post" in methods:
            form.update(client_id=credentials["client_id"], client_secret=credentials["client_secret"])
        else:
            raise ValueError("Unsupported refresh client authentication")
        with client.post(token_endpoint, data=form, auth=auth, **kwargs) as response:
            if response.status_code == 400 and _json(response).get("error") == "invalid_grant":
                raise Revoked("OIDC refresh grant revoked")
            if response.status_code != 200:
                raise ValueError("OIDC refresh unavailable")
            result = _json(response)
        access_token, rotated = result.get("access_token"), result.get("refresh_token", refresh_token)
        if str(result.get("token_type", "")).lower() != "bearer" or not _valid_token(access_token) or not _valid_token(rotated):
            raise ValueError("Invalid refreshed token")
        try:
            with client.get(userinfo, headers={"Authorization": "Bearer " + access_token}, **kwargs) as response:
                if response.status_code != 200:
                    raise ValueError("OIDC UserInfo unavailable")
                claim = _json(response)
        except Exception:
            raise RetryWithToken(rotated) from None
        groups = claim.get("groups")
        if claim.get("sub") != subject or claim.get("iss", issuer) != issuer:
            raise Revoked("OIDC refresh identity mismatch")
        if not isinstance(groups, list) or not all(isinstance(x, str) for x in groups):
            raise RetryWithToken(rotated) from None
        # Only the provider's freshly returned, authenticated same-subject
        # group claims determine roles. Never persist access/ID tokens.
        return {name: claim[name] for name in ("name", "preferred_username", "picture") if name in claim} | {"sub": subject, "iss": issuer, "groups": groups}, rotated
