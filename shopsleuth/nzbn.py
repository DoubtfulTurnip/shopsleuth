"""Opt-in MBIE NZBN v5 public company lookup; never retain registry payloads.

Endpoint, subscription-key method and documented fixture:
https://portal.api.business.govt.nz/api/nzbn
Entity response schema: https://portal.api.business.govt.nz/api-details#api=nzbn&operation=EntitiesByNzbnGet
Entity type/status code table: MBIE NZBN reference workbook linked from that page.
Website evidence is optional and never fetched.
"""
from datetime import datetime, timezone
import re
from urllib.parse import urlsplit

from .fetch import HOST
from .sources import provider_json

LABEL = "NZBN official register"
REGISTER = "https://www.nzbn.govt.nz/"
API = "https://api.business.govt.nz/gateway/nzbn/v5/entities/"
# MBIE's own documented conditional-GET example, not a shopper's business.
FIXTURE = "9429000106078"
# Incorporated companies only: avoid sole-trader, partnership, trust and
# unknown business names which may expose personal identity.
COMPANY_TYPES = {"LTD", "ULTD", "COOP", "ASIC", "NON_ASIC"}
# Official code table; do not copy a freely supplied status or guess a code.
STATUSES = {
    "50": "Registered", "55": "Voluntary administration",
    "56": "Voluntary administration and receivership",
    "57": "Receivership and voluntary administration",
    "60": "In liquidation", "61": "Receivership and liquidation",
    "62": "Removed and in liquidation",
    "63": "Receivership, liquidation and voluntary administration",
    "64": "Liquidation, receivership and voluntary administration",
    "65": "Voluntary administration and liquidation",
    "66": "Liquidation, voluntary administration and receivership",
    "70": "In receivership", "71": "Receivership and liquidation",
    "72": "In statutory administration", "80": "Removed",
}


def valid_number(number):
    """An NZBN is a 13-digit GS1 GLN with a modulo-ten check digit."""
    return (isinstance(number, str) and bool(re.fullmatch(r"94[0-9]{11}", number))
            and sum(int(digit) * (3 if index % 2 else 1)
                    for index, digit in enumerate(number)) % 10 == 0)


def _domain(value):
    """Compare exact public host with www equivalence; never fetch this value."""
    if not isinstance(value, str) or len(value) > 256 or not value.strip() or any(c.isspace() or c == "\\" for c in value):
        return None
    try:
        parts = urlsplit(value if "://" in value else "https://" + value)
        if parts.scheme not in ("https", "http") or parts.username is not None or parts.password is not None or parts.query or parts.fragment:
            return None
        if parts.port not in (None, 443 if parts.scheme == "https" else 80):
            return None
        host = (parts.hostname or "").rstrip(".").encode("idna").decode().lower()
    except (ValueError, UnicodeError):
        return None
    if not HOST.fullmatch(host):
        return None
    return host.removeprefix("www.")


def _website_matches(data, expected):
    """Check only an explicit website collection, never contact/address fields.

    Ignore absent, ended or unfamiliar records. Website values are never
    returned or visited, including unmatched register websites.
    """
    websites = data.get("websites")
    if not isinstance(websites, list):
        return False
    for row in websites[:32]:
        if not isinstance(row, dict) or row.get("endDate") or row.get("isPublic") is False:
            continue
        # V5 Website schema explicitly names the `url` field. Do not
        # accept arbitrary aliases or interpret another field as a website.
        start = row.get("startDate")
        if start is not None:
            try:
                when = datetime.fromisoformat(start.replace("Z", "+00:00"))
                if when.tzinfo is None or when > datetime.now(timezone.utc):
                    continue
            except (ValueError, TypeError, AttributeError):
                continue
        if _domain(row.get("url")) == expected:
            return True
    return False


def _read_entity(number, key):
    if not valid_number(number) or not isinstance(key, str) or not re.fullmatch(r"[!-~]{8,512}", key):
        raise ValueError("A valid NZBN and approved subscription key are required.")
    entity = provider_json(API + number,
                           headers={"Accept": "application/json", "Ocp-Apim-Subscription-Key": key},
                           deadline=5, maximum=256 * 1024)
    if not isinstance(entity, dict) or entity.get("nzbn") != number:
        raise ValueError("NZBN response did not identify the requested business.")
    return entity


def probe_connection(key):
    """Test a single documented read and expose no returned register data."""
    _read_entity(FIXTURE, key)


def lookup(number, expected_domain, key, reserve_security=None):
    """One exact identifier, caller has verified its association to the site.

    A copied NZBN alone is NOT evidence of identity. Only output a corporate
    entity's name/status when its public register website corroborates the
    submitted domain. No names or statuses from unincorporated entities and no
    raw response/contact/address/director details are retained.
    """
    expected = _domain(expected_domain)
    if not expected or not valid_number(number):
        return None
    if reserve_security is not None and not reserve_security("nzbn"):
        from .db import SecurityAllowance
        raise SecurityAllowance()
    data = _read_entity(number, key)
    if data.get("entityTypeCode") not in COMPANY_TYPES:
        return {"source": LABEL, "url": REGISTER,
                "facts": ["The advertised NZBN matched a register entry, but public corporate identity could not be confirmed."],
                "signals": []}
    if data.get("privacySettings") is not None or not _website_matches(data, expected):
        return {"source": LABEL, "url": REGISTER,
                "facts": ["The advertised NZBN exists in the company register, but the register did not corroborate this shop's website. A copied or unrelated business number does not verify the seller."],
                "signals": []}
    name = data.get("entityName")
    status = STATUSES.get(data.get("entityStatusCode"))
    # Registry entity name only, no other provider strings. Bound and reject
    # unexpected markup/controls/credentials, retaining no personal fields.
    if (not isinstance(name, str) or not 1 <= len(name) <= 128
            or not all(c.isalpha() or c.isdigit() or c in " .,&'()-" for c in name)
            or not status or key in name):
        return {"source": LABEL, "url": REGISTER,
                "facts": ["The register returned a matching website, but the company details could not be safely verified."],
                "signals": []}
    return {"source": LABEL, "url": REGISTER,
            "facts": [f"The NZBN register lists this website for {name} (NZBN {number}), status: {status}.",
                      "Business registration is an identity cross-check, not proof of safety, ownership, fulfilment or product quality."],
            "signals": ["registry_domain_match"] + (["registry_registration_concern"] if status != "Registered" else [])}
