"""Optional passive public-domain evidence; never retain raw provider records."""
from datetime import date, datetime, timezone
import json
import re
import time
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import urllib3

from .fetch import normalise, pinned_ip, HOST
from .sources import provider_json

NAMES = {"dns_context": "Public DNS context", "rdap_context": "Domain registration (RDAP)", "archive_context":"Archived website observation"}
# Versioned official snapshots, no runtime bootstrap URL supplied by a shopper.
DATA = Path(__file__).parent / "data"


@lru_cache(maxsize=1)
def suffix_rules():
    icann, private = set(), set()
    current = icann
    for line in (DATA / "public_suffix_list.dat").read_text(encoding="utf-8").splitlines():
        if "BEGIN PRIVATE DOMAINS" in line:
            current = private
        if not line or line.startswith("//"):
            continue
        prefix = "!" if line.startswith("!") else "*." if line.startswith("*.") else ""
        current.add(prefix + line[len(prefix):].encode("idna").decode().lower())
    return frozenset(icann), frozenset(private)


def suffix_length(domain, rules):
    """PSL longest matching rule, including wildcard and exception rules."""
    labels = domain.split(".")
    matched = 0
    for i in range(len(labels)):
        suffix = ".".join(labels[i:])
        if "!" + suffix in rules:
            return len(labels) - i - 1
        if suffix in rules:
            matched = max(matched, len(labels) - i)
        if i and "*." + suffix in rules:
            matched = max(matched, len(labels) - i + 1)
    return matched


@lru_cache(maxsize=1)
def registry_endpoints():
    data = json.loads((DATA / "rdap-dns.json").read_text(encoding="utf-8"))
    endpoints = {}
    for suffixes, urls in data["services"]:
        for base in urls:
            try:
                parts = urlsplit(base)
                if (parts.scheme != "https" or parts.port not in (None, 443)
                    or parts.username is not None or parts.password is not None
                    or parts.query or parts.fragment or not HOST.fullmatch(parts.hostname or "")
                    or not base.endswith("/") or normalise(base) != base):
                    continue
            except ValueError:
                continue
            for suffix in suffixes:
                endpoints.setdefault(suffix.lower(), base)
            break
    return endpoints


def registry_json(url):
    """Pinned TLS connection; never follow registry redirects or referrals."""
    url = normalise(url)
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.query:
        raise ValueError("Unsupported registry endpoint.")
    ip = pinned_ip(parts.hostname, 443)
    pool = urllib3.HTTPSConnectionPool(
        ip, 443, timeout=urllib3.Timeout(connect=3, read=4, total=6),
        assert_hostname=parts.hostname, server_hostname=parts.hostname,
        cert_reqs="CERT_REQUIRED",
    )
    response = None
    deadline = time.monotonic() + 6
    try:
        response = pool.request("GET", parts.path, headers={
            "Host": parts.hostname, "Accept": "application/rdap+json",
            "Accept-Encoding": "identity", "User-Agent": "ShopSleuth",
        }, redirect=False, retries=False, preload_content=False, decode_content=False)
        if response.status != 200 or response.headers.get("Content-Encoding", "identity").lower() != "identity":
            return {}
        content = bytearray()
        maximum = 1024 * 1024
        while time.monotonic() < deadline:
            chunk = response.read1(min(8192, maximum + 1 - len(content)), decode_content=False)
            if time.monotonic() >= deadline:
                break
            if not chunk:
                data = json.loads(content)
                return data if isinstance(data, dict) else {}
            content.extend(chunk)
            if len(content) > maximum:
                break
        return {}
    except (urllib3.exceptions.HTTPError, OSError, ValueError):
        return {}
    finally:
        if response is not None:
            response.close()
        pool.close()


def approved_domain(url, blocked):
    try:
        original = urlsplit(url)
        if original.query or original.fragment:
            return None
        host = urlsplit(normalise(url, blocked)).hostname
        # Match only an explicit base domain or its conventional www host.
        candidate = host.removeprefix("www.") if host.count(".") >= 2 else host
        icann, private = suffix_rules()
        size = suffix_length(candidate, icann)
        # Do not treat hosted storefront tenants as domain registrants.
        if not size or len(candidate.split(".")) != size + 1 or suffix_length(candidate, private):
            return None
        if candidate.split(".")[0] in ("www", "example", "test", "invalid", "localhost"):
            return None
        normalise("https://" + candidate, blocked)
        pinned_ip(host, 443)
        if host != candidate:
            pinned_ip(candidate, 443)
        return candidate
    except (ValueError, OSError):
        return None


def dns(domain):
    data = provider_json("https://dns.google/resolve", params={"name": domain + ".", "type": "NS",
                        "edns_client_subnet": "0.0.0.0/0"}, deadline=4)
    if data.get("Status") != 0 or data.get("TC") is not False:
        return []
    questions = data.get("Question")
    if not isinstance(questions, list) or len(questions) != 1 or questions[0] != {"name": domain + ".", "type": 2}:
        return []
    rows = data.get("Answer")
    if not isinstance(rows, list):
        return []
    servers = {r["data"].rstrip(".").lower() for r in rows[:32] if isinstance(r, dict)
               and r.get("name", "") == domain + "." and r.get("type") == 2
               and isinstance(r.get("data"), str) and HOST.fullmatch(r["data"].rstrip(".").lower())}
    if not servers:
        return []
    facts = ["Public DNS returned nameserver records for " + domain + ".",
             "DNS delegation alone does not establish the identity or reliability of a retailer."]
    if data.get("AD") is True:
        facts.insert(1, "The resolver reported DNSSEC-validated data for this response.")
    return [{"source": NAMES["dns_context"], "url": "https://developers.google.com/speed/public-dns",
             "facts": facts}]


def corporate_registrant(data):
    """Only an explicit corporate registrant, never names of individuals or contacts."""
    from . import business_registry
    names=set()
    entries=data.get("entities",[])
    if not isinstance(entries,list):
        return None
    for entry in entries[:20]:
        if not isinstance(entry,dict) or entry.get("roles")!=["registrant"]:
            continue
        vcard=entry.get("vcardArray")
        if not isinstance(vcard,list) or len(vcard)!=2 or vcard[0]!="vcard" or not isinstance(vcard[1],list):
            continue
        props=[prop for prop in vcard[1][:32] if isinstance(prop,list) and len(prop)==4]
        if not any(prop[0]=="kind" and prop[3]=="org" for prop in props):
            continue
        for prop in props:
            value=prop[3]
            if prop[0]=="org" and isinstance(value,str) and business_registry.corporate_name(value):
                names.add(value.strip())
    return next(iter(names)) if len(names)==1 else None


def corporate_comparison(evidence,merchant):
    """Compare explicit public company names, with no inference of fraud."""
    from . import business_registry
    own_names={business_registry.normal_name(name) for row in evidence
               if row.get("source","").startswith(("Retailer website","Merchant website disclosure"))
               for name in row.get("merchant_names",[]) if business_registry.corporate_name(name)}
    for row in evidence:
        org=row.pop("_corporate_registrant",None)
        if org and len(own_names)==1 and business_registry.normal_name(org) not in own_names:
            row["facts"].append("The registry publishes a corporate domain registrant different from the retailer's declared company. A parent company or domain service may own a domain; verify the actual seller.")
def rdap(domain):
    base = registry_endpoints().get(domain.rsplit(".", 1)[-1])
    if not base:
        return []
    endpoint = base + "domain/" + domain
    data = registry_json(endpoint)
    if data.get("objectClassName") != "domain" or str(data.get("ldhName", "")).lower() != domain:
        return []
    org=corporate_registrant(data)
    metadata={"_corporate_registrant":org} if org else {}
    events = data.get("events")
    # Some registries confirm a domain exists but deliberately omit its
    # creation date (for example .au). Do not invent a date or age.
    if not isinstance(events, list):
        events = []
    dates = set()
    for event in events[:32]:
        if not isinstance(event, dict) or event.get("eventAction") != "registration":
            continue
        value = event.get("eventDate")
        if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})", value):
            continue
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).date()
            if date(1985, 1, 1) <= parsed <= datetime.now(timezone.utc).date():
                dates.add(parsed.isoformat())
        except ValueError:
            continue
    if len(dates) != 1:
        return [{"source": NAMES["rdap_context"], "url": endpoint, "signals": [], **metadata,
                 "facts": ["The domain registry returned a matching registration record for " + domain + ".",
                           "The registry did not provide a single usable registration date. Domain age and current ownership are not confirmed."]}]
    registered=dates.pop()
    signals=["recent_domain"] if (datetime.now(timezone.utc).date()-date.fromisoformat(registered)).days<90 else []
    return [{"source": NAMES["rdap_context"], "url": endpoint, "signals":signals, **metadata,
             "facts": ["Registry-reported registration date for " + domain + ": " + registered + ".",
                       "Registration age does not verify current ownership, trading history, or retailer reliability."]}]


def archive_observation(domain):
    """One public existing homepage capture, never a new scan or oldest date."""
    if not HOST.fullmatch(domain):
        return []
    year=max(1996,datetime.now(timezone.utc).year-5)
    try:
        data=provider_json("https://archive.org/wayback/available",
                           params={"url":domain,"timestamp":f"{year}0101"},
                           deadline=3,maximum=64*1024,strict_deadline=True)
        closest=data.get("archived_snapshots",{}).get("closest",{})
        if (closest.get("available") is not True or str(closest.get("status"))!="200"
                or not isinstance(closest.get("timestamp"),str) or not re.fullmatch(r"\d{14}",closest["timestamp"])):
            return []
        stamp=closest["timestamp"]
        observed=datetime.strptime(stamp,"%Y%m%d%H%M%S").date()
        if not date(1996,1,1)<=observed<=datetime.now(timezone.utc).date():
            return []
        returned=closest.get("url")
        if not isinstance(returned,str) or len(returned)>500:
            return []
        outer=urlsplit(returned)
        prefix="/web/"+stamp+"/"
        if (outer.scheme not in ("http","https") or outer.hostname!="web.archive.org"
                or outer.username or outer.password or outer.port not in (None,80,443)
                or outer.query or outer.fragment or not outer.path.startswith(prefix)):
            return []
        target=urlsplit(outer.path[len(prefix):])
        if (target.scheme not in ("http","https") or target.hostname not in (domain,"www."+domain)
                or target.username or target.password or target.query or target.fragment
                or target.port not in (None,80 if target.scheme=="http" else 443) or target.path not in ("","/")):
            return []
        endpoint="https://web.archive.org"+outer.path
        return [{"source":NAMES["archive_context"],"url":endpoint,
                 "facts":[f"Internet Archive lists an existing homepage capture dated {observed.isoformat()} for this domain.",
                          "This is an archive observation, not a registration date, proof of continuous operation, current ownership or shopping safety."]}]
    except (ValueError,TypeError,AttributeError,OSError):
        return []


def manual_registration_reference(url,blocked):
    domain=approved_domain(url,blocked)
    if domain and domain.endswith(".nz") and not registry_endpoints().get("nz"):
        return {"source":"Official domain lookup (manual)","url":"https://dnc.org.nz/",
                "facts":["The .nz registry does not publish an RDAP endpoint in the official IANA registry. The Domain Name Commission provides an interactive lookup with a security step; this was not automated.",
                         "Registration date and registrant remain unconfirmed."]}
    return None


def lookup(name, url, blocked):
    domain = approved_domain(url, blocked)
    if not domain:
        return []
    return {"dns_context":dns,"rdap_context":rdap,"archive_context":archive_observation}[name](domain)
