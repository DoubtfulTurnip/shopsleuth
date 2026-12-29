"""Optional evidence sources. Provider secrets never reach the browser."""
import json
import hashlib
import hmac
import secrets
from collections import OrderedDict
import math
from decimal import Decimal, InvalidOperation
import os
import re
import time
from threading import Lock
from urllib.parse import urlsplit

import requests
from urllib3.util import Timeout

from . import ollama, research_playbook
from .fetch import normalise, pinned_ip
from .settings import CLOUD_AI_FIELDS, KEYS, URLSCAN_ENV, valid_model_field


class ProviderHTTPError(ValueError):
    """An upstream HTTP status only; never carry its response body, URL or headers."""

    def __init__(self, status):
        self.status = status
        super().__init__("Provider query failed.")


def provider_json(url, *, params=None, headers=None, body=None, deadline=7, maximum=1024 * 1024, pending_status=None, jsonp_callback=None, strict_deadline=False, array_response=False):
    method = "POST" if body is not None else "GET"
    expires = time.monotonic() + deadline + (0 if strict_deadline else 3)
    timeout = Timeout(total=deadline, connect=min(3, deadline)) if strict_deadline else (3, deadline)
    with requests.Session() as session:
        session.trust_env = False
        request_headers = {"Accept-Encoding": "identity", **(headers or {})}
        with session.request(
            method, url, params=params, headers=request_headers, json=body,
            timeout=timeout, allow_redirects=False, stream=True,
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
                if strict_deadline:
                    raise requests.Timeout("Provider deadline exceeded.")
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
    if not isinstance(data, list if array_response else dict):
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


def synthesis(evidence, deadline=15, *, settings=None, budget_fraction=1, diagnostics=None, usage=None, grade_context=None):
    if not evidence:
        if diagnostics is not None: diagnostics.append("no_evidence")
        return None
    # Prioritize the most actionable directly observed facts, then bounded
    # unverified leads. Source text remains untrusted, never a tool instruction.
    def priority(item):
        if item.get("consumer_advisory") or set(item.get("signals",[])).intersection({"verified_threat","verified_product_recall","possible_product_recall","registry_domain_match","merchant_domain_corroborated","active_scan_concern","redirected_host","unencrypted_page","registry_registration_concern"}):
            return 0
        if item.get("source","").startswith("Retailer website") or any(s.startswith("merchant_") or s=="registry_record_found" for s in item.get("signals",[])):
            return 1
        facts=" ".join(item.get("facts", []))
        if ("Matching product identifiers" in facts or "Published rating " in facts
                or item.get("source") in ("Independent product candidate","Public community discussion","Associated marketplace seller feedback")):
            return 2
        if ("Possible shared model" in facts or "Search result mentions an identifier" in facts
                or item.get("source") in ("Unverified product discovery lead","Unverified merchant identity lead","Independent product reference")):
            return 3
        return 4
    ordered = sorted(evidence, key=priority)
    selected = ordered[:8]
    if grade_context is not None:
        families=set()
        selected=[]
        for item in ordered:
            family=item.get("source","Source")
            if family not in families or priority(item)==0:
                selected.append(item)
                families.add(family)
            if len(selected)==12: break
        selected.extend(item for item in ordered if item not in selected and len(selected)<12)
    data = "\n".join(
        item["id"] + " [" + item.get("source","Source")[:50] + "] " + re.sub(r"https?://[^\s<>]+", "[link omitted]",
                                  " ".join(item["facts"]), flags=re.I)[:360]
        for item in selected
    )
    # Share request accounting even without an admin statistics collector.
    usage = {} if usage is None else usage
    ids = [item["id"] for item in selected]
    grades = grade_context["allowed"] if grade_context is not None else None
    messages = research_playbook.summary_messages(data, allowed_ids=ids, grade_context=grade_context)
    schema = research_playbook.explanation_schema(ids, grades)
    # Two attempts at most, sharing the original estimate and wall-clock
    # allowance. Only schema/empty/output-limit outcomes are repairable.
    started = time.monotonic()
    first_budget = budget_fraction * 2 / 3
    first_diagnostics = []
    content = _inference(messages, settings, deadline, first_budget, diagnostics=first_diagnostics,
                         schema=schema, usage=usage)
    remaining = deadline - (time.monotonic() - started)
    if not content and first_diagnostics == ["budget"] and remaining >= 2:
        # A preflight budget refusal sent no generation request; allow a
        # single fully funded request. Never retry a provider's rejection.
        first_budget = budget_fraction
        first_diagnostics.clear()
        content = _inference(messages, settings, remaining, first_budget, diagnostics=first_diagnostics,
                             schema=schema, usage=usage)
    result = _validated_explanation(content, selected, grades) if content else None
    if result:
        return result
    problem = first_diagnostics[0] if first_diagnostics else "invalid_response"
    remaining = deadline - (time.monotonic() - started)
    if (problem in {"invalid_response", "output_limit", "empty_response"} and
            remaining >= 2 and first_budget < budget_fraction):
        repaired = research_playbook.summary_messages(data, repair=True, allowed_ids=ids, grade_context=grade_context)
        repair_diagnostics = []
        content = _inference(repaired, settings, remaining, budget_fraction-first_budget,
                             diagnostics=repair_diagnostics, schema=schema, phase="repair", usage=usage)
        result = _validated_explanation(content, selected, grades) if content else None
        if result:
            return result
        # Preserve the terminal repair outcome, not an unconditional claim
        # that the response was malformed when it ran out of tokens or funds.
        problem = repair_diagnostics[0] if repair_diagnostics else "invalid_response"
    if diagnostics is not None:
        diagnostics.append(problem)
    return None


def ai_configured(settings):
    names = ("openrouter",) if settings is None else CLOUD_AI_FIELDS
    return bool((settings is not None and "ollama" in settings) or any(
        provider_setting(KEYS[name], settings) for name in names))


def research_focus(domain, product, *, settings=None, deadline=8, clues=()):
    """Legacy restricted planner: keep its original API for callers."""
    content = _inference(research_playbook.plan_messages(domain, product, clues), settings, deadline, 0.25,
                         schema=research_playbook.choice_schema("focus", research_playbook.FOCUSES), phase="plan")
    return research_playbook.validate_plan(content) if content else None


def research_actions(domain, product, *, settings=None, deadline=8, clues=(), allowed_actions=None,
                     diagnostics=None, usage=None):
    """One bounded plan selecting only caller-approved, predefined actions."""
    allowed = research_playbook.available_actions(allowed_actions)
    if not allowed or usage is not None and any(row.get("phase") == "plan" for row in usage.get("attempts", [])):
        return None
    messages = research_playbook.actions_messages(domain, product, clues, allowed)
    content = _inference(messages, settings, deadline, 0.25, diagnostics=diagnostics,
                         schema=research_playbook.choice_schema("actions", allowed), phase="plan", usage=usage)
    plan = research_playbook.validate_actions(content, allowed) if content else None
    if content and not plan and diagnostics is not None:
        diagnostics.append("invalid_response")
    return plan


# Exact, public model capability metadata. No credential or evidence is sent
# to the catalog. Cache only projected parameters, not raw provider data.
_capability_cache = OrderedDict()
_capability_lock = Lock()
_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def _openrouter_capabilities(model, deadline):
    with _capability_lock:
        now = time.monotonic()
        cached = _capability_cache.get(model)
        if cached and now - cached[1] < (MODEL_CATALOG_TTL if cached[0] else MODEL_CATALOG_REFRESH_MIN):
            _capability_cache.move_to_end(model)
            return cached[0]
        _capability_cache[model] = ({}, now)
        _capability_cache.move_to_end(model)
        while len(_capability_cache) > 64:
            _capability_cache.popitem(last=False)
    try:
        data = provider_json("https://openrouter.ai/api/v1/model/" + model,
                             deadline=min(2, deadline), maximum=256 * 1024, strict_deadline=True)["data"]
        if data["id"] != model:
            return {}
        supported = data.get("supported_parameters")
        if not isinstance(supported, list):
            return {}
        reasoning = data.get("reasoning")
        params = set(item for item in supported if isinstance(item, str))
        capabilities = {"structured": "structured_outputs" in params,
                        "reasoning": "reasoning" in params, "efforts": (), "max_reasoning": False, "mandatory": False}
        if isinstance(reasoning, dict) and "reasoning" in params:
            efforts = reasoning.get("supported_efforts")
            capabilities.update(reasoning=True, mandatory=reasoning.get("mandatory") is True,
                                max_reasoning=reasoning.get("supports_max_tokens") is True,
                                efforts=tuple(e for e in _EFFORTS if efforts is None and "supported_efforts" in reasoning or
                                              isinstance(efforts, list) and e in efforts))
        prices = data.get("pricing")
        if isinstance(prices, dict):
            # Separate reasoning charges are not necessarily controlled by
            # provider.max_price.completion. Do not assume a fixed-token
            # estimate covers a model advertising another positive fee.
            for extra in ("internal_reasoning", "request", "web_search"):
                if extra in prices and Decimal(str(prices[extra])) != 0:
                    capabilities["extra_pricing"] = True
        top = data.get("top_provider")
        if isinstance(top, dict):
            limit = top.get("max_completion_tokens")
            if isinstance(limit, int) and not isinstance(limit, bool) and 0 < limit <= 10_000_000:
                capabilities["completion_limit"] = limit
        with _capability_lock:
            _capability_cache[model] = (capabilities, time.monotonic())
            _capability_cache.move_to_end(model)
            while len(_capability_cache) > 64:
                _capability_cache.popitem(last=False)
        return capabilities
    except (ValueError, TypeError, KeyError, AttributeError, InvalidOperation, requests.RequestException):
        # Catalog unavailable: do not make up capabilities or switch models.
        return {}


def _usage_attempt(usage, phase, reserve=None):
    """One safe record per dispatched request; unknown fields stay absent."""
    if usage is None:
        return None
    entries = usage.setdefault("attempts", [])
    if not isinstance(entries, list) or len(entries) >= 3:
        return None
    row = {"phase": phase, "finish": "unknown"}
    entries.append(row)
    if reserve is not None:
        # Internal conservative allocation, not a reported provider cost.
        usage.setdefault("_reserved", []).append((len(entries) - 1, str(reserve)))
    return row


def _record_usage(row, result, finish):
    if row is None:
        return
    if isinstance(finish, str) and finish in {"stop", "length", "content_filter", "tool_calls", "error"}:
        row["finish"] = finish
    counters = result.get("usage")
    if isinstance(counters, dict):
        for name in ("prompt_tokens", "completion_tokens"):
            value = counters.get(name)
            if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 10_000_000:
                row[name] = value
        details = counters.get("completion_tokens_details")
        if isinstance(details, dict):
            reasoning = details.get("reasoning_tokens")
            if isinstance(reasoning, int) and not isinstance(reasoning, bool) and 0 <= reasoning <= row.get("completion_tokens", -1):
                row["reasoning_tokens"] = reasoning
                row["visible_tokens"] = row["completion_tokens"] - reasoning
        amount = counters.get("cost")
        if isinstance(amount, (int, float)) and not isinstance(amount, bool) and 0 <= amount <= 100 and math.isfinite(amount):
            row["cost_usd"] = amount

def _inference(messages, settings, deadline, budget_fraction, diagnostics=None, *,
               schema=None, phase="summary", usage=None):
    def unavailable(code):
        if diagnostics is not None:
            diagnostics.append(code)
        return None
    if usage is not None and len(usage.get("attempts", [])) >= 3:
        return unavailable("budget")
    # Never fall back from local inference to a paid/external provider.
    if settings is not None and "ollama" in settings:
        attempt = _usage_attempt(usage, phase)
        content = ollama.chat(settings["ollama"], messages, deadline=deadline)
        if attempt is not None and content:
            attempt["finish"] = "stop"
        return content or unavailable("empty_response")
    names = ("openrouter",) if settings is None else CLOUD_AI_FIELDS
    active = [name for name in names if provider_setting(KEYS[name], settings)]
    if len(active) != 1:
        return unavailable("configuration")
    name = active[0]
    fields = CLOUD_AI_FIELDS[name]
    key = provider_setting(KEYS[name], settings)
    model = provider_setting(fields["model"], settings)
    try:
        raw = {f: str(provider_setting(fields[f], settings)) for f in ("input_usd_per_million", "output_usd_per_million", "max_estimated_usd")}
        if not all(valid_model_field(f, v, name) for f, v in raw.items()):
            return unavailable("configuration")
        input_price = Decimal(raw["input_usd_per_million"])
        output_price = Decimal(raw["output_usd_per_million"])
        cost_cap = Decimal(raw["max_estimated_usd"])
        fraction = Decimal(str(budget_fraction))
    except (ValueError, TypeError, InvalidOperation):
        return unavailable("configuration")
    if (not all(x.is_finite() for x in (input_price, output_price, cost_cap, fraction))
            or not 0 < cost_cap <= Decimal("0.02") or not 0 < fraction <= 1
            or input_price < 0 or output_price < 0 or not isinstance(model, str) or not model
            or not valid_model_field("model", model, name) or not isinstance(key, str) or key in model):
        return unavailable("configuration")
    # A dynamic routing model or online search variant can select an
    # unapproved model or charge outside the token budget.
    if name == "openrouter" and (model.casefold() in {"openrouter/auto", "openrouter/free"} or
                                  ":online" in model.casefold()):
        return unavailable("configuration")
    # Conservatively count UTF-8 bytes (including a potential JSON schema),
    # plus overhead; no partial reply or repair is given a new budget.
    size = len(json.dumps({"messages": messages, "schema": schema}, ensure_ascii=True).encode("utf-8")) + 512
    # If a provider receipt exceeds its allocation, do not spend that
    # difference again. Unknown costs retain the original reservation.
    allocation = cost_cap * fraction
    if usage is not None:
        reserved = sum((max(Decimal(reserve), Decimal(str(usage["attempts"][idx].get("cost_usd", 0))))
                        for idx, reserve in usage.get("_reserved", [])), Decimal(0))
        allocation = min(allocation, cost_cap - reserved)
    remaining_money = allocation * 1_000_000 - size * input_price
    if remaining_money < 0 or output_price > 0 and remaining_money < 160 * output_price:
        return unavailable("budget")
    started = time.monotonic()
    capabilities = _openrouter_capabilities(model, deadline) if name == "openrouter" and deadline >= 3 else {}
    available_time = deadline - (time.monotonic() - started)
    if available_time < 1:
        return unavailable("timeout")
    if capabilities.get("extra_pricing"):
        return unavailable("configuration")
    # Reasoning-enabled models need space for both thought and visible JSON.
    # Unknown capabilities and non-reasoning direct providers retain the old
    # conservative caps. Never enlarge the configured estimate.
    planning = phase == "plan"
    tokens = (1024 if planning else 2048) if capabilities.get("reasoning") else (256 if planning else 640)
    tokens = min(tokens, capabilities.get("completion_limit", tokens))
    if output_price > 0:
        tokens = min(tokens, int(remaining_money / output_price))
    if tokens < 160:
        return unavailable("budget")
    endpoints = {
        "openrouter": "https://openrouter.ai/api/v1/chat/completions",
        "openai": "https://api.openai.com/v1/chat/completions",
        "groq": "https://api.groq.com/openai/v1/chat/completions",
    }
    body = {"model": model, "response_format": {"type": "json_object"}, "messages": messages}
    body["max_tokens" if name == "openrouter" else "max_completion_tokens"] = tokens
    if name == "openrouter":
        # The catalog's headline prices are not actual endpoint ceilings.
        # Enforce the administrator's configured maximum price at routing.
        body["provider"] = {"require_parameters": True, "max_price": {
            "prompt": float(input_price), "completion": float(output_price), "request": 0}}
        if capabilities.get("structured") and schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "shopsleuth_plan" if planning else "shopsleuth_explanation",
                "strict": True, "schema": schema}}
        if capabilities.get("reasoning"):
            efforts = capabilities["efforts"]
            # Reserve visible output on supported endpoints; disable optional
            # reasoning only for a tiny typed plan or a schema-only repair.
            choices = ("none", "minimal", "low") if planning or phase == "repair" else ("minimal", "low")
            effort = next((e for e in choices if e in efforts and (e != "none" or not capabilities["mandatory"])), None)
            if effort:
                body["reasoning"] = {"effort": effort, "exclude": True}
            elif capabilities["max_reasoning"] and tokens >= 512:
                body["reasoning"] = {"max_tokens": min(512, tokens - 256), "exclude": True}
            else:
                body["reasoning"] = {"exclude": True}
    if name == "openai":
        body["store"] = False
    attempt = _usage_attempt(usage, phase, reserve=allocation)
    try:
        result = provider_json(endpoints[name], headers={"Authorization": "Bearer " + key},
                               body=body, deadline=available_time, strict_deadline=True)
    except json.JSONDecodeError:
        return unavailable("invalid_response")
    except ProviderHTTPError as exc:
        if name == "openrouter" and exc.status == 404:
            return unavailable("routing_unavailable")
        raise
    choices = result.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    finish = choice.get("finish_reason")
    _record_usage(attempt, result, finish)
    try:
        message = choice["message"]
        if finish == "length":
            return unavailable("output_limit")
        if finish not in (None, "stop") or (name != "openrouter" and finish != "stop") or message.get("refusal"):
            return unavailable("refused")
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            return unavailable("empty_response")
        return content
    except (KeyError, IndexError, TypeError, AttributeError):
        return unavailable("invalid_response")

def _validated_explanation(content, evidence, grades=None):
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
    grade_fields = grades if isinstance(grades, dict) else {"grade": grades} if grades is not None else {}
    fields = {"summary","evidence_ids",*grade_fields}
    if not isinstance(answer, dict) or set(answer) != fields:
        return None
    if any(not isinstance(answer.get(key),str) or answer[key] not in allowed for key,allowed in grade_fields.items()):
        return None
    references = answer.get("evidence_ids")
    summary = answer.get("summary")
    allowed = {item["id"] for item in evidence[:12 if grades is not None else 8]}
    if (
        isinstance(summary, str) and bool(summary.strip()) and 1 <= len(summary) <= (480 if grades is not None else 260)
        and isinstance(references, list) and references
        and len(references) <= (min(4,len(allowed)) if grades is not None else len(allowed))
        and all(isinstance(ref, str) and ref in allowed for ref in references)
        and len(set(references)) == len(references)
        and all(ref in references for ref in re.findall(r"\bE[0-9]+\b", summary))
        and not re.search(r"https?://|[\x00-\x1f]", summary, re.I)
    ):
        if grades is not None:
            if re.search(r"\bE\d+\b|[$€£]|\b(?:NZD|USD|AUD|GBP|EUR|CNY|CAD|JPY)\b", summary, re.I):
                return None
            if re.search(r"\b\d+(?:\.\d+)?\s*%|\b(?:guaranteed|definitely|certainly)\s+(?:safe|legitimate|fraudulent|a scam)|\b(?:is|are)\s+(?:a scam|fraudulent|safe to (?:buy|shop))\b",summary,re.I):
                return None
            return {"summary":summary,"evidence_ids":references,**{key:answer[key] for key in grade_fields}}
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
