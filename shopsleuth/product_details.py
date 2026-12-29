"""Private, opt-in product identifiers and owner-only listing-price observations."""
import base64
import hashlib
import hmac
import json
import re
import time
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken

from . import research
from .classification import SENSITIVE

FIELDS = {"product_name": "name", "product_brand": "brand", "product_model": "mpn", "product_barcode": "gtin"}
# Reject credentials, emails/URLs, long token-like material and accidental
# order/account context. These fields are intended only for public identifiers.
TOKEN = re.compile(r"[A-Za-z0-9]{28,}|[A-Fa-f0-9]{24,}|(?:https?|www[.])", re.I)


def _key(secret, purpose):
    return hmac.digest(secret.encode(), ("shopsleuth-product-hint:" + purpose).encode(), hashlib.sha256)


SENSITIVE_ERROR = "Do not enter sensitive product details. You can skip this question."


def validate_hint_url(url):
    if not research.safe_public_url(url):
        raise ValueError("Product details require a public link without private information.")
    if SENSITIVE.search(urlsplit(url).path):
        raise ValueError(SENSITIVE_ERROR)


def _validate(hint, url):
    from .investigate import _gtin
    validate_hint_url(url)
    if not isinstance(hint, dict) or set(hint) != {"name", "brand", "mpn", "gtin", "variants"} or hint["variants"] != {}:
        raise ValueError("Enter only public product details.")
    for field in ("name", "brand", "mpn", "gtin"):
        value = hint[field]
        if not isinstance(value, str):
            raise ValueError("Enter product details as text.")
        if value != value.strip():
            raise ValueError("Enter only public product details.")
        if value and SENSITIVE.search(value):
            raise ValueError(SENSITIVE_ERROR)
        if value and (TOKEN.search(value) or research.PRIVATE.search(value)):
            raise ValueError("Do not enter private details or links in product fields.")
    for field, limit in (("name", 120), ("brand", 60)):
        value = hint[field]
        if value and research.clean(value, limit) != value:
            raise ValueError("Enter a short public product name or brand.")
    if hint["mpn"] and not research.IDENTIFIER.fullmatch(hint["mpn"]):
        raise ValueError("Enter a valid public model number.")
    if hint["gtin"] and _gtin(hint["gtin"]) != hint["gtin"]:
        raise ValueError("Enter a valid 8, 12, 13 or 14 digit product barcode.")
    if not any(hint[k] for k in ("name", "mpn", "gtin")):
        raise ValueError("Enter a product name, model number or barcode, not just a brand.")
    return hint


def prepare(secret, owner, url, body):
    values = {}
    for field, key in FIELDS.items():
        value = body.get(field, "")
        if not isinstance(value, str) or len(value) > 120 or any(ord(ch) < 32 for ch in value):
            raise ValueError("Enter only short public product details.")
        values[key] = " ".join(value.split())
    if not any(values.values()):
        return None
    # A private or signed original URL cannot become a search lead via hints.
    original = urlsplit(body.get("url", url).strip())
    if original.query or original.fragment:
        raise ValueError("Product details require a public link without private information.")
    data = json.dumps(_validate({**values, "variants": {}}, url), separators=(",", ":")).encode()
    fingerprint = hmac.new(_key(secret, "fingerprint"), owner.encode() + b"\0" + data, hashlib.sha256).hexdigest()
    payload = Fernet(base64.urlsafe_b64encode(_key(secret, "encryption"))).encrypt(data)
    return fingerprint, payload


def decode(secret, payload, url):
    if not isinstance(secret, str) or not payload:
        return None
    try:
        return _validate(json.loads(Fernet(base64.urlsafe_b64encode(_key(secret, "encryption"))).decrypt(payload)), url)
    except (ValueError, TypeError, InvalidToken):
        return None


def _identity(report, url):
    """Require a new, directly observed exact product identity, never a hint."""
    from .investigate import _gtin
    if not isinstance(report, dict) or not research.safe_public_url(url):
        return None
    shopping = report.get("shopping")
    if not isinstance(shopping, dict):
        return None
    product = shopping.get("product")
    listing = product.get("listing") if isinstance(product, dict) else None
    if not isinstance(listing, dict) or not isinstance(listing.get("variants"), dict):
        return None
    # Legacy rows omitted variants; do not infer them. Exact direct evidence
    # also avoids prices from search snippets, cached references and renderers.
    if not any(isinstance(item, dict) and item.get("source") == "Retailer website"
               and item.get("url") == url and not any(signal in ("redirected_host", "verified_threat")
               for signal in item.get("signals", [])) for item in report.get("evidence", [])):
        return None
    name, brand, mpn, gtin = (listing.get(key, "") for key in ("name", "brand", "mpn", "gtin"))
    if not all(isinstance(s, str) for s in (name, brand, mpn, gtin)) or not name:
        return None
    if gtin and _gtin(gtin) != gtin:
        return None
    if not gtin and not (name and brand and mpn):
        return None
    variants = listing["variants"]
    if not all(key in ("color", "size", "material", "model", "pack_size") and isinstance(value, str)
               for key, value in variants.items()):
        return None
    currency, condition = listing.get("currency"), listing.get("condition")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency) or condition != "NewCondition":
        return None
    price = listing.get("price")
    if not isinstance(price, str) or not re.fullmatch(r"[0-9]{1,9}(?:[.][0-9]{1,4})?", price):
        return None
    try:
        if Decimal(price) <= 0:
            return None
    except InvalidOperation:
        return None
    # Keep retailer, currency, declared variants, and new condition separate;
    # a price for a different shop, variant or used item is not a price change.
    identity = (research.hostname(url), currency, condition, name.casefold(), brand.casefold(),
                mpn.casefold(), gtin.zfill(14) if gtin else "", tuple(sorted(variants.items())), url)
    return identity, price


def price_history(path, owner, job_id, report, now=None):
    """Read only the owner's recent completed observations; no tracking calls."""
    from .db import connection
    now = int(time.time()) if now is None else now
    with connection(path) as db:
        current = db.execute("SELECT url FROM jobs WHERE id=? AND owner=? AND status='done' AND created>=?",
                             (job_id, owner, now - 7 * 86400)).fetchone()
        if not current:
            return []
        target = _identity(report, current["url"])
        if target is None:
            return []
        rows = db.execute("SELECT url, result, finished FROM jobs WHERE owner=? AND status='done' "
                          "AND created>=? AND finished IS NOT NULL AND result IS NOT NULL "
                          "ORDER BY finished DESC,id DESC LIMIT 100", (owner, now - 7 * 86400)).fetchall()
    observations = []
    seen = set()
    for row in rows:
        try:
            observation = _identity(json.loads(row["result"]), row["url"])
        except (TypeError, ValueError):
            continue
        if observation is None or observation[0] != target[0]:
            continue
        price = observation[1]
        event = (int(row["finished"]), price)
        if event in seen or observations and observations[-1]["price"]==price and observations[-1]["observed_at"]-event[0]<3600:
            continue
        seen.add(event)
        observations.append({"price": price, "currency": target[0][1], "observed_at": event[0],
                             "retailer": target[0][0], "kind": "listed price"})
        if len(observations) >= 30:
            break
    return list(reversed(observations))

def history_summary(points):
    """Summarise actual owner-only repeated observations, not retailer sale claims."""
    if len(points)<2:return None
    try:
        first,last=points[0],points[-1]
        if first["currency"]!=last["currency"] or first["observed_at"]==last["observed_at"]:return None
        if any(x["currency"]!=last["currency"] for x in points):return None
        prices=[Decimal(x["price"]) for x in points]
        if any(not x.is_finite() or x<=0 for x in prices):return None
        change=prices[-1]-prices[0]
        return {"count":len(points),"currency":last["currency"],"direction":"lower" if change<0 else "higher" if change>0 else "same",
                "change":format(abs(change),".2f"),"minimum":format(min(prices),".2f"),"maximum":format(max(prices),".2f")}
    except (InvalidOperation,TypeError,ValueError,KeyError):return None
