"""Bounded, product-specific recall checks against official public sources.

Only invoke for an ordinary public product with independently extracted identifiers.
No consumer identifiers, page URLs, free-form notes, or personal keys are sent.
A recall notice match does not establish that the listed unit is in an affected batch.
"""
import json
import re
from urllib.parse import urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from . import research, renderers, searx
from .fetch import fetch, normalise
from .redaction import redact_credentials

NZ = "Product Safety New Zealand (MBIE)"
NZ_LIST = "https://www.productsafety.govt.nz/recalls"
NZ_HOST = "www.productsafety.govt.nz"
US = "US Consumer Product Safety Commission (CPSC)"
US_LIST = "https://www.cpsc.gov/Recalls"
US_API = "https://www.saferproducts.gov/RestWebServices/Recall"
MAX_NZ_NOTICES = 2
MAX_US_ROWS = 25
NOT_EVIDENCE_OF_SAFETY = "This limited lookup does not rule out other recalls or establish product safety."


def _gtin(value):
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return ""
    digits = str(value).strip()
    if not re.fullmatch(r"[0-9]+", digits) or len(digits) not in (8, 12, 13, 14) or not digits.strip("0"):
        return ""
    weighted = sum(int(digit) * (3 if index % 2 == 0 else 1)
                   for index, digit in enumerate(reversed(digits[:-1])))
    return digits.zfill(14) if (-weighted % 10) == int(digits[-1]) else ""


def _identifier(product, settings):
    if not isinstance(product, dict):
        return None
    # Revalidate even though product normally passed through research.product;
    # free-text user-supplied hints must never be passed to this function.
    brand = research.clean(product.get("brand"), 60)
    model = product.get("mpn")
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{4,47}", model) or research.PRIVATE.search(model):
        model = ""
    barcode = _gtin(product.get("gtin"))
    keys = {"brand": brand, "model": model, "barcode": barcode, "barcode_query": str(product.get("gtin")).strip() if barcode else ""}
    if redact_credentials(keys, settings) != keys:
        return None
    return keys if barcode or (brand and model) else None


def _contains(text, value):
    return bool(value and re.search(r"(?<![A-Za-z0-9])" + re.escape(value) + r"(?![A-Za-z0-9])", text, re.I))


def _official_url(raw, blocked, source):
    if not isinstance(raw, str):
        return ""
    try:
        parts = urlsplit(raw)
        if parts.query or parts.fragment or parts.username or parts.password:
            return ""
        if source == NZ:
            if parts.scheme != "https" or parts.hostname != NZ_HOST or not re.fullmatch(r"/recalls/[A-Za-z0-9-]{1,300}/?", parts.path):
                return ""
        else:
            # Historic CPSC records can use http URLs; link to their HTTPS
            # equivalent, never external retailer URLs from the API.
            if parts.scheme not in ("http", "https") or parts.hostname not in ("www.cpsc.gov", "cpsc.gov") or not re.fullmatch(r"/(?:en/)?Recalls/[A-Za-z0-9._/-]{1,350}", parts.path):
                return ""
        if parts.port not in (None, 443 if parts.scheme == "https" else 80):
            return ""
        url = normalise(urlunsplit(("https", parts.hostname, parts.path, "", "")), blocked)
        return url if not any(part in (".", "..") for part in parts.path.split("/")) else ""
    except (ValueError, TypeError):
        return ""


def _notice(source, url, match, title):
    # A regulator's notice can be quoted by title; arbitrary text, contact
    # fields, raw response records, and screenshots are never retained.
    headline = " ".join(title.split())[:180] if isinstance(title, str) else ""
    facts = [headline or "Official product recall notice.",
             "The notice names a matching product barcode; whether this individual unit is affected is unknown." if match == "exact" else
             "The notice names the same brand and model; exact product and variant are not established.",
             "Check the regulator's notice for the affected model, variant, batch, serial or sale dates and country. Do not buy or use the product until applicability is clarified."]
    if source == US:
        facts.append("This is a US recall notice; it may not apply to products sold in other countries.")
    return {"source": source, "url": url, "facts": facts,
            "signals": ["verified_product_recall" if match == "exact" else "possible_product_recall"]}


def _coverage(source, message, completed):
    return {"source": source, "url": NZ_LIST if source == NZ else US_LIST,
            "facts": [message, NOT_EVIDENCE_OF_SAFETY],
            "signals": ["recall_lookup_completed" if completed else "recall_lookup_unavailable"]}


def _nz_notice(url, ident, blocked):
    final, data = fetch(url, blocked, read_seconds=3)
    final = _official_url(final, blocked, NZ)
    if not final:
        return None
    soup = BeautifulSoup(data, "html.parser")
    if renderers.is_challenge(soup):
        return None
    heading = soup.find("h1")
    if not heading or not any("hazard" in node.get_text(" ", strip=True).casefold()
                              for node in soup.find_all(["h2", "h3"], limit=30)):
        return None
    title = heading.get_text(" ", strip=True)
    # Inspect only the identifier section, stopping at its next heading.
    # A barcode or model elsewhere (e.g. links to other notices) is not a match.
    identifiers = []
    for node in soup.find_all(["h2", "h3", "h4", "h5"], limit=60):
        if node.get_text(" ", strip=True).casefold() != "product identifiers":
            continue
        for sibling in node.next_siblings:
            if getattr(sibling, "name", None) in ("h1", "h2", "h3", "h4", "h5", "h6"):
                break
            if getattr(sibling, "name", None):
                if sibling.find(["h1", "h2", "h3", "h4", "h5", "h6"]):
                    break
                identifiers.append(sibling.get_text(" ", strip=True))
            else:
                identifiers.append(str(sibling).strip())
            if sum(map(len, identifiers)) > 3000:
                break
    text = " ".join(identifiers)[:3000]
    if not text:
        return None
    barcodes = {_gtin(code) for code in re.findall(r"(?<![A-Za-z0-9])(?:[0-9]{8}|[0-9]{12,14})(?![A-Za-z0-9])", text)}
    barcodes.discard("")
    if ident["barcode"] and ident["barcode"] in barcodes:
        return _notice(NZ, final, "exact", title)
    if ident["barcode"] and barcodes:
        return None
    if _contains(title + " " + text, ident["brand"]) and _contains(text, ident["model"]):
        return _notice(NZ, final, "possible", title)
    return None


def _nz_lookup(ident, blocked, settings):
    # No paid search fallback and no crawling the regulator's catalogue.
    if not searx.enabled(settings):
        return [_coverage(NZ, "Official NZ recall lookup needs the configured SearXNG search service.", False)]
    key = ('"' + ident["brand"] + '" "' + ident["model"] + '"') if ident["brand"] and ident["model"] else '"' + ident["barcode_query"] + '"'
    query = "site:productsafety.govt.nz/recalls " + key
    try:
        rows = searx._lookup(searx.endpoint(settings), query, language="en-NZ")
    except Exception:
        return [_coverage(NZ, "Official NZ recall search was unavailable.", False)]
    urls = []
    for row in rows[:20]:
        url = _official_url(row.get("url"), blocked, NZ) if isinstance(row, dict) else ""
        if url and url not in urls:
            urls.append(url)
        if len(urls) == MAX_NZ_NOTICES:
            break
    results = []
    unavailable = False
    for url in urls:
        try:
            result = _nz_notice(url, ident, blocked)
        except Exception:
            unavailable = True
            continue
        if result:
            results.append(result)
    if results:
        return results
    return [_coverage(NZ, "No matching official NZ recall notice was verified in the limited search."
                      if not unavailable else "Some official NZ recall notices could not be verified.",
                      not unavailable)]


def _us_lookup(ident, blocked):
    params = {"format": "json"}
    if ident["barcode"]:
        # The CPSC endpoint supports UPC as a wildcard search; a suffix
        # without leading padding is a discovery query only. Verify the
        # complete zero-padded barcode in the returned record.
        params["UPC"] = ident["barcode"].lstrip("0")
        if len(params["UPC"]) < 7:
            return [_coverage(US, "The product barcode was too short for a bounded official recall lookup.", False)]
    else:
        params["ProductModel"] = ident["model"]
    request_url = US_API + "?" + urlencode(params)
    try:
        final, data = fetch(request_url, blocked, ("application/json",), read_seconds=4)
        if final != request_url:
            raise ValueError("Official recall endpoint redirected.")
        rows = json.loads(data)
        if not isinstance(rows, list):
            raise ValueError("Official recall response did not contain a list.")
    except Exception:
        return [_coverage(US, "Official US recall lookup was unavailable.", False)]
    results = []
    seen = set()
    for row in rows[:MAX_US_ROWS]:
        if not isinstance(row, dict):
            continue
        url = _official_url(row.get("URL"), blocked, US)
        if not url or url in seen:
            continue
        title = row.get("Title")
        if not isinstance(title, str) or not title:
            continue
        products = row.get("Products")
        upcs = row.get("ProductUPCs")
        if not isinstance(products, list) or not isinstance(upcs, list):
            continue
        barcodes = {_gtin(item.get("UPC")) for item in upcs[:100] if isinstance(item, dict)}
        barcodes.discard("")
        match = ""
        if ident["barcode"] and ident["barcode"] in barcodes:
            match = "exact"
        elif not (ident["barcode"] and barcodes) and ident["brand"] and ident["model"]:
            for item in products[:20]:
                if not isinstance(item, dict):
                    continue
                model = item.get("Model")
                name = item.get("Name")
                if isinstance(model, str) and _contains(model, ident["model"]) and _contains(title + " " + (name if isinstance(name, str) else ""), ident["brand"]):
                    match = "possible"
                    break
        if match:
            results.append(_notice(US, url, match, title))
            seen.add(url)
        if len(results) == 2:
            break
    if results:
        return results
    return [_coverage(US, "No matching official US recall notice was verified in the limited lookup.", True)]


def lookup(product, blocked, *, settings=None, region="WORLD"):
    """At most one configured NZ search, two notice reads and one US API request."""
    ident = _identifier(product, settings)
    if not ident:
        return []
    evidence = []
    if region in ("NZ", "WORLD"):
        evidence.extend(_nz_lookup(ident, blocked, settings))
    if region in ("US", "WORLD"):
        evidence.extend(_us_lookup(ident, blocked))
    return redact_credentials(evidence, settings)
