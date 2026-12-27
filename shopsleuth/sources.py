"""Optional evidence sources. Provider secrets never reach the browser."""
import json
import hashlib
import hmac
import secrets
from collections import OrderedDict
import math
import os
import re
import time
from threading import Lock
from urllib.parse import urlsplit

import requests

from . import ollama, research_playbook
from .fetch import normalise, pinned_ip
from .settings import CLOUD_AI_FIELDS, KEYS, URLSCAN_ENV, valid_model_field


class ProviderHTTPError(ValueError):
    """An upstream HTTP status only; never carry its response body, URL or headers."""

    def __init__(self, status):
        self.status = status
        super().__init__("Provider query failed.")


def provider_json(url, *, params=None, headers=None, body=None, deadline=7, maximum=1024 * 1024, pending_status=None, jsonp_callback=None):
    method = "POST" if body is not None else "GET"
    expires = time.monotonic() + deadline + 3
    with requests.Session() as session:
        session.trust_env = False
        request_headers = {"Accept-Encoding": "identity", **(headers or {})}
        with session.request(
            method, url, params=params, headers=request_headers, json=body,
            timeout=(3, deadline), allow_redirects=False, stream=True,
        ) as response:
            if pending_status is not None and response.status_code == pending_status:
                return None
            if response.status_code != 200:
                raise ProviderHTTPError(response.status_code)
            if response.headers.get("Content-Encoding", "identity").strip().lower() != "identity":
                raise ValueError("Provider returned unsupported content encoding.")
            content = bytearray()
            while time.monotonic() < expires:
                chunk = response.raw.read1(min(8192, maximum + 1 - len(content)), decode_content=False)
                if time.monotonic() >= expires:
                    break
                if not chunk:
                    break
                content.extend(chunk)
                if len(content) > maximum:
                    raise ValueError("Provider response exceeded its retrieval limits.")
            if time.monotonic() >= expires:
                raise ValueError("Provider response exceeded its retrieval limits.")
    # ABN Lookup's documented JSONP endpoint. Parse one exact wrapper as
    # JSON; never execute the provider's JavaScript or accept a different wrapper.
    if jsonp_callback is not None:
        if jsonp_callback != 'callback':
            raise ValueError('Unknown callback')
        raw = bytes(content).strip().removesuffix(b';').strip()
        if not raw.startswith(b'callback(') or not raw.endswith(b')'):
            raise ValueError('Provider returned invalid JSONP.')
        content = raw[len(b'callback('):-1]
    data = json.loads(content)
    if not isinstance(data, dict):
        raise ValueError("Provider response had an unexpected shape.")
    return data


# OpenRouter's public /models endpoint returns the text-output catalog by default.
# Fetch once per process per TTL; no credentials or user queries are sent upstream.
MODEL_CATALOG_TTL = 900
MODEL_CATALOG_REFRESH_MIN = 15
_catalog_lock = Lock()
_catalog_ids = None
_catalog_at = float("-inf")
_catalog_attempt = float("-inf")


def openrouter_models(refresh=False):
    from .settings import MODEL
    global _catalog_ids, _catalog_at, _catalog_attempt
    with _catalog_lock:
        now = time.monotonic()
        if _catalog_ids is not None and (
            (not refresh and now - _catalog_at < MODEL_CATALOG_TTL)
            or (refresh and now - _catalog_at < MODEL_CATALOG_REFRESH_MIN)
        ):
            return list(_catalog_ids)
        if now - _catalog_attempt < MODEL_CATALOG_REFRESH_MIN:
            raise ValueError("Catalog refresh temporarily limited.")
        _catalog_attempt = now
        data = provider_json("https://openrouter.ai/api/v1/models", maximum=16 * 1024 * 1024, deadline=12)
        rows = data.get("data")
        if not isinstance(rows, list):
            raise ValueError("Model catalog unavailable.")
        ids = {
            row["id"] for row in rows if isinstance(row, dict)
            and isinstance(row.get("id"), str) and len(row["id"]) <= 128
            and MODEL.fullmatch(row["id"])
        }
        if not ids:
            raise ValueError("Model catalog unavailable.")
        _catalog_ids = tuple(sorted(ids, key=str.casefold))
        _catalog_at = time.monotonic()
        return list(_catalog_ids)


def openrouter_pricing(model):
    """Lookup one public model; never send a credential or perform inference."""
    from decimal import Decimal, InvalidOperation, ROUND_CEILING
    from .settings import MODEL, valid_model_field
    if not isinstance(model, str) or len(model) > 128 or not MODEL.fullmatch(model):
        raise ValueError("Enter a provider/model identifier.")
    data = provider_json("https://openrouter.ai/api/v1/model/" + model)["data"]
    if data["id"] != model or not isinstance(data["pricing"], dict):
        raise ValueError("Model pricing not available.")
    prices = data["pricing"]
    extra = prices.get("request")
    if extra not in (None, "", "0", 0) and Decimal(str(extra)) != 0:
        raise ValueError("Unsupported per-request pricing.")
    result = {}
    for source, field in (("prompt", "input_usd_per_million"), ("completion", "output_usd_per_million")):
        raw = prices[source]
        if not isinstance(raw, str) or len(raw) > 40 or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw):
            raise ValueError("Fixed token pricing unavailable.")
        try:
            value = Decimal(raw) * 1_000_000
            if value >= 10000:
                raise ValueError("Pricing exceeds supported range.")
            value = value.quantize(Decimal("0.00000001"), rounding=ROUND_CEILING)
            text = format(value, "f").rstrip("0").rstrip(".") if value else "0"
        except InvalidOperation:
            raise ValueError("Fixed token pricing unavailable.") from None
        if not valid_model_field(field, text):
            raise ValueError("Fixed token pricing unavailable.")
        result[field] = text
    return result


def provider_setting(name, settings):
    if settings is None and name in URLSCAN_ENV:
        keys = {os.environ[env] for env in URLSCAN_ENV if env in os.environ}
        return next(iter(keys)) if len(keys) == 1 else None
    return os.getenv(name) if settings is None else settings.get(name)


def threat(url, *, settings=None, reserve_security=None, blocked=()):
    key = provider_setting("WEB_RISK_API_KEY", settings)
    if not key or urlsplit(url).query:
        return []
    # Do not send private-network or unresolved URLs to the threat provider.
    try:
        parts = urlsplit(normalise(url, blocked))
        pinned_ip(parts.hostname, 443 if parts.scheme == "https" else 80)
    except (ValueError, OSError):
        return []
    if reserve_security is not None and not reserve_security("web_risk"):
        from .db import SecurityAllowance
        raise SecurityAllowance()
    data = provider_json(
        "https://webrisk.googleapis.com/v1/uris:search",
        params={
            "key": key, "uri": url, "threatTypes": ["MALWARE", "SOCIAL_ENGINEERING", "UNWANTED_SOFTWARE"],
        },
    )
    kinds = data.get("threat", {}).get("threatTypes", [])
    labels = {
        "MALWARE": "malware", "SOCIAL_ENGINEERING": "social engineering",
        "UNWANTED_SOFTWARE": "unwanted software",
    }
    matched = [labels[kind] for kind in kinds if isinstance(kind, str) and kind in labels]
    text = "The submitted URL matched: " + ", ".join(matched) if matched else (
        "The submitted URL did not match the threat categories checked."
    )
    return [{"source": "Google Web Risk", "url": "https://cloud.google.com/web-risk",
             "facts": [text], "signals": ["verified_threat"] if matched else []}]


def search_links(query, blocked, *, settings=None,country="NZ"):
    key = provider_setting("BRAVE_SEARCH_API_KEY", settings)
    if not key:
        return []
    data = provider_json(
        "https://api.search.brave.com/res/v1/web/search",
        params={"q": query, "count": 5, "country": country if country in ("NZ","ALL") else "ALL"},
        headers={"X-Subscription-Token": key},
    )
    links = []
    for item in data.get("web", {}).get("results", []):
        try:
            url = normalise(item["url"], blocked)
        except (KeyError, TypeError, ValueError):
            continue
        if not urlsplit(url).query:
            links.append((url, str(item.get("title", ""))[:240]))
    return links


def synthesis(evidence, deadline=15, *, settings=None, budget_fraction=1, diagnostics=None):
    if not evidence:
        if diagnostics is not None: diagnostics.append("no_evidence")
        return None
    # Prioritize the most actionable directly observed facts, then bounded
    # unverified leads. Source text remains untrusted, never a tool instruction.
    def priority(item):
        if set(item.get("signals",[])).intersection({"verified_threat","verified_product_recall","possible_product_recall","registry_domain_match"}):
            return 0
        if item.get("source","").startswith("Retailer website") or any(s.startswith("merchant_") or s=="registry_record_found" for s in item.get("signals",[])):
            return 1
        facts=" ".join(item.get("facts", []))
        if "Matching product identifiers" in facts or "Published rating " in facts:
            return 2
        if "Possible shared model" in facts or "Search result mentions an identifier" in facts:
            return 3
        return 4
    selected = sorted(evidence, key=priority)[:8]
    data = "\n".join(
        item["id"] + " [" + item.get("source","Source")[:50] + "] " + re.sub(r"https?://[^\s<>]+", "[link omitted]",
                                  " ".join(item["facts"]), flags=re.I)[:280]
        for item in selected
    )
    messages = research_playbook.summary_messages(data)
    # Reserve a bounded share of the existing cost and time allowance for one
    # schema-repair request. Never retry authentication, refusal or transport
    # errors, switch providers, or send malformed model output back upstream.
    started = time.monotonic()
    first_budget = budget_fraction * 2 / 3
    first_diagnostics = []
    content = _inference(messages, settings, deadline, first_budget, diagnostics=first_diagnostics)
    if not content and first_diagnostics == ["budget"]:
        # The first budget check occurs before a request is sent. Tight caps
        # should still permit a single fully funded request, but no repair.
        first_budget = budget_fraction
        first_diagnostics.clear()
        content = _inference(messages, settings, deadline, first_budget, diagnostics=first_diagnostics)
    if not content:
        if diagnostics is not None:
            diagnostics.extend(first_diagnostics)
        return None
    result = _validated_explanation(content, selected)
    remaining = deadline - (time.monotonic() - started)
    if not result and remaining >= 2 and first_budget < budget_fraction:
        repaired = research_playbook.summary_messages(data, repair=True)
        content = _inference(repaired, settings, remaining, budget_fraction-first_budget)
        result = _validated_explanation(content, selected) if content else None
    if not result and diagnostics is not None:
        diagnostics.append("invalid_response")
    return result


def ai_configured(settings):
    names = ("openrouter",) if settings is None else CLOUD_AI_FIELDS
    return bool((settings is not None and "ollama" in settings) or any(
        provider_setting(KEYS[name], settings) for name in names))


def research_focus(domain, product, *, settings=None, deadline=8, clues=()):
    """AI selects only known research families; it cannot issue a URL or query."""
    content = _inference(research_playbook.plan_messages(domain, product, clues), settings, deadline, 0.25)
    return research_playbook.validate_plan(content) if content else None


def _inference(messages, settings, deadline, budget_fraction, diagnostics=None):
    def unavailable(code):
        if diagnostics is not None:
            diagnostics.append(code)
        return None
    # Never fall back from local inference to a paid/external provider.
    if settings is not None and "ollama" in settings:
        content = ollama.chat(settings["ollama"], messages, deadline=deadline)
        return content or unavailable("empty_response")
    # Worker snapshots contain only the one selected cloud backend. Never
    # choose another on error, and fail closed if an ambiguous snapshot is supplied.
    names = ("openrouter",) if settings is None else CLOUD_AI_FIELDS
    active = [name for name in names if provider_setting(KEYS[name], settings)]
    if len(active) != 1:
        return unavailable("configuration")
    name = active[0]
    fields = CLOUD_AI_FIELDS[name]
    key = provider_setting(KEYS[name], settings)
    model = provider_setting(fields["model"], settings)
    budget = provider_setting(fields["max_estimated_usd"], settings)
    try:
        input_price = float(provider_setting(fields["input_usd_per_million"], settings))
        output_price = float(provider_setting(fields["output_usd_per_million"], settings))
        cost_cap = float(budget or 0)
    except (ValueError, TypeError):
        return unavailable("configuration")
    if not all(math.isfinite(x) for x in (input_price, output_price, cost_cap)):
        return unavailable("configuration")
    if not model or (name != "openrouter" and not valid_model_field("model", model, name)) or not 0 < cost_cap <= 0.02:
        return unavailable("configuration")
    # UTF-8 byte count is a conservative estimate for ordinary text tokenisation.
    size = len(json.dumps(messages).encode("utf-8")) + 512
    if input_price < 0 or output_price < 0:
        return unavailable("configuration")
    # Reasoning tokens count toward completion limits on reasoning models.
    # Calculate an affordable cap before sending; never raise the total budget.
    tokens = 256 if budget_fraction == 0.25 else 640
    remaining=cost_cap*budget_fraction*1_000_000-size*input_price
    if not math.isfinite(remaining) or remaining < 0:
        return unavailable("budget")
    if output_price > 0:
        tokens=min(tokens,int(remaining/output_price))
    if tokens < 160:
        return unavailable("budget")
    endpoints = {
        "openrouter": "https://openrouter.ai/api/v1/chat/completions",
        "openai": "https://api.openai.com/v1/chat/completions",
        "groq": "https://api.groq.com/openai/v1/chat/completions",
    }
    body = {"model": model, "response_format": {"type": "json_object"}, "messages": messages}
    # Direct APIs document completion token limits; don't send the
    # deprecated max_tokens field to these providers.
    body["max_tokens" if name == "openrouter" else "max_completion_tokens"] = tokens
    if name == "openai":
        body["store"] = False
    result = provider_json(endpoints[name], headers={"Authorization": "Bearer " + key},
                           body=body, deadline=deadline)
    try:
        choice = result["choices"][0]
        finish=choice.get("finish_reason")
        message=choice["message"]
        if finish=="length":
            return unavailable("output_limit")
        if finish not in (None,"stop") or (name!="openrouter" and finish!="stop") or message.get("refusal"):
            return unavailable("refused")
        content=message.get("content")
        if not isinstance(content,str) or not content.strip():
            return unavailable("empty_response")
        return content
    except (KeyError,IndexError,TypeError,AttributeError):
        return unavailable("invalid_response")


def _validated_explanation(content, evidence):
    try:
        if not isinstance(content, str) or len(content) > 4096:
            return None
        # A single fenced JSON object is a common formatting mistake. Do not
        # fish JSON out of prose or repair unknown citations locally.
        fenced = re.fullmatch(r"\s*```(?:json)?\s*(\{.*\})\s*```\s*", content, re.I | re.S)
        def strict_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate JSON key")
                result[key] = value
            return result
        answer = json.loads(fenced.group(1) if fenced else content, object_pairs_hook=strict_object)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(answer, dict) or set(answer)!={"summary","evidence_ids"}:
        return None
    references = answer.get("evidence_ids")
    summary = answer.get("summary")
    allowed = {item["id"] for item in evidence[:8]}
    if (
        isinstance(summary, str) and bool(summary.strip()) and 1 <= len(summary) <= 260
        and isinstance(references, list) and references
        and len(references) <= len(allowed)
        and all(isinstance(ref, str) and ref in allowed for ref in references)
        and len(set(references)) == len(references)
        and all(ref in references for ref in re.findall(r"\bE[0-9]+\b", summary))
        and not re.search(r"https?://|[\x00-\x1f]", summary, re.I)
    ):
        return {"summary": summary, "evidence_ids": references}
    return None


def ollama_model_catalog(endpoint):
    """List installed models from the exact locally approved server only."""
    if not endpoint or endpoint != ollama.endpoint(endpoint):
        return []
    data = provider_json(endpoint + "/v1/models").get("data")
    if not isinstance(data, list):
        raise ValueError("Provider model catalog was unavailable.")
    return sorted({row["id"] for row in data[:1000] if isinstance(row, dict)
                   and ollama.valid_model(row.get("id"))})[:250]


def direct_model_catalog(name, key):
    """Read official provider metadata only; no inference or pricing claims."""
    endpoints = {"openai": "https://api.openai.com/v1/models",
                 "groq": "https://api.groq.com/openai/v1/models"}
    if name not in endpoints or not key:
        return []
    result = provider_json(endpoints[name], headers={"Authorization": "Bearer " + key})
    entries = result.get("data")
    if not isinstance(entries, list):
        raise ValueError("Provider model catalog was unavailable.")
    names = set()
    for entry in entries[:1000]:
        identifier = entry.get("id") if isinstance(entry, dict) else None
        if (not isinstance(identifier, str) or not identifier or key in identifier
                or not valid_model_field("model", identifier, name)
                or entry.get("active") is False):
            continue
        if name == "openai" and not re.match(r"(?:gpt-|o[1-9]|ft:gpt-)", identifier):
            continue
        names.add(identifier)
    return sorted(names)[:250]


# Process-local, bounded metadata cache. An ephemeral HMAC partitions saved credentials
# without retaining the secret or a reusable fingerprint. The endpoint identity
# partitions locally approved Ollama servers; raw responses are never cached.
_direct_cache = OrderedDict()
_direct_cache_lock = Lock()
_direct_cache_salt = secrets.token_bytes(32)


def synced_direct_models(name, credential_or_endpoint, refresh=False):
    if name not in ("openai", "groq", "ollama") or not credential_or_endpoint:
        return []
    if name == "ollama" and credential_or_endpoint != ollama.endpoint(credential_or_endpoint):
        return []
    digest = hmac.digest(_direct_cache_salt, credential_or_endpoint.encode(), hashlib.sha256)
    scope = (name, digest)
    with _direct_cache_lock:
        now = time.monotonic()
        cached = _direct_cache.get(scope)
        if cached:
            models, timestamp, attempted = cached
            if models is not None and (
                (not refresh and now - timestamp < MODEL_CATALOG_TTL)
                or (refresh and now - timestamp < MODEL_CATALOG_REFRESH_MIN)
            ):
                _direct_cache.move_to_end(scope)
                return list(models)
            if now - attempted < MODEL_CATALOG_REFRESH_MIN:
                raise ValueError("Provider model listing temporarily limited.")
        _direct_cache[scope] = (None, 0, now)
        _direct_cache.move_to_end(scope)
        while len(_direct_cache) > 16:
            _direct_cache.popitem(last=False)
        models = ollama_model_catalog(credential_or_endpoint) if name == "ollama" else direct_model_catalog(name, credential_or_endpoint)
        _direct_cache[scope] = (tuple(models), time.monotonic(), now)
        return list(models)
