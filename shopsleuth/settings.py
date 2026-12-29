"""Validated, encrypted runtime settings. Deployment trust never enters this store."""
import json
import hmac
import os
import re
import time
from decimal import Decimal

from cryptography.fernet import Fernet, InvalidToken

from . import ollama, policy, private_endpoints, renderers
from .db import connection, security_count, security_period, reserve_security_count


KEYS = {
    "brave": "BRAVE_SEARCH_API_KEY",
    "web_risk": "WEB_RISK_API_KEY",
    "urlscan": "URLSCAN_API_KEY",
    "nzbn": "NZBN_API_KEY",
    "companies_house": "COMPANIES_HOUSE_API_KEY",
    "abn": "ABN_LOOKUP_GUID",
    "checkphish": "CHECKPHISH_API_KEY",
    "urlscan_private": "URLSCAN_PRIVATE_API_KEY",
    "phishtank": "PHISHTANK_APP_KEY",
    "urlhaus": "URLHAUS_AUTH_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "openai": "OPENAI_API_KEY",
    "groq": "GROQ_API_KEY",
    "firecrawl": "SHOPSLEUTH_FIRECRAWL_API_KEY",
    "browserless": "SHOPSLEUTH_BROWSERLESS_TOKEN",
    "browserless_cloud": "SHOPSLEUTH_BROWSERLESS_CLOUD_TOKEN",
}
URLSCAN_NAMES = ('urlscan', 'urlscan_private')
URLSCAN_ENV = ('URLSCAN_API_KEY', 'URLSCAN_PRIVATE_API_KEY')
FEED_PROVIDERS = ("phishtank", "urlhaus")
SHARED_ONLY = (*FEED_PROVIDERS, "nzbn", "companies_house", "abn")
FEED_KEY_PATTERN = r"[A-Za-z0-9_-]{8,256}"
ABN_GUID_PATTERN = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
KEYLESS_CONTEXT = ("dns_context", "rdap_context", "archive_context", "gleif", "siren", "us_ny", "us_co", "us_tx")
PROVIDER_NAMES = ("searxng", "ollama", *KEYS, *KEYLESS_CONTEXT)
AI_PROVIDERS = {"ollama", "openrouter", "openai", "groq"}
OPENROUTER_FIELDS = {
    "model": "OPENROUTER_MODEL",
    "input_usd_per_million": "OPENROUTER_INPUT_USD_PER_MILLION",
    "output_usd_per_million": "OPENROUTER_OUTPUT_USD_PER_MILLION",
    "max_estimated_usd": "OPENROUTER_MAX_ESTIMATED_USD",
}
CLOUD_AI_FIELDS = {
    name: {field: f"{name.upper()}_{env.removeprefix('OPENROUTER_')}"
           for field, env in OPENROUTER_FIELDS.items()}
    for name in ("openrouter", "openai", "groq")
}
DIRECT_MODELS = {
    "openai": re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]*"),
    "groq": re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*(?:/[A-Za-z0-9][A-Za-z0-9_.:-]*)?"),
}
DIRECT_EXCLUDED_MODEL_TERMS = ("whisper", "audio", "realtime", "transcribe", "tts", "image",
                               "moderation", "embedding", "compound", "safeguard", "search")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.:-]*")
PRICE = re.compile(r"\d{1,4}(?:\.\d{1,8})?")
COST_LIMIT = Decimal("0.02")
FETCH_PRIORITY = {"firecrawl": 10, "browserless": 20, "browserless_cloud": 30}
MONTHLY_DEFAULT = 20
ACTIVE_SCAN_DEFAULTS = {"checkphish": 5, "urlscan_private": 3}
# Application safeguards, not vendor plan limits. No automatic paid tier selection.
SECURITY_CAPS = {"web_risk": ("month", 1000, 1000000), "urlscan": ("day",100,10000),
                 "archive_context": ("day",20,100), "nzbn": ("day",100,10000), "gleif": ("day",100,10000),
                 "companies_house": ("day",100,10000), "abn": ("day",100,10000),
                 "siren": ("day",100,10000), "us_ny": ("day",100,10000), "us_co": ("day",100,10000), "us_tx": ("day",100,10000), "phishtank": ("day",24,288), "urlhaus": ("day",24,288)}
SCAN_MONTHLY_MAX = 775


def valid_model_field(field, value, name="openrouter"):
    if not value:
        return True
    if field == "model":
        # Known automatic-search/agent systems can incur charges outside the
        # completion token estimate. Do not offer or accept those here.
        if name in DIRECT_MODELS and any(term in value.lower() for term in DIRECT_EXCLUDED_MODEL_TERMS):
            return False
        return len(value) <= 128 and bool(DIRECT_MODELS.get(name, MODEL).fullmatch(value))
    return bool(PRICE.fullmatch(value)) and (field != "max_estimated_usd" or Decimal(value) <= COST_LIMIT)


LOCAL_ENDPOINTS = ("searxng", "ollama", "firecrawl", "browserless")


def provider_env(name):
    prefix = f"SHOPSLEUTH_{name.upper()}"
    fields = {"enabled": prefix + "_ENABLED"}
    if name in KEYS:
        fields["secret"] = (next((env for env in URLSCAN_ENV if env in os.environ), URLSCAN_ENV[0])
                            if name in URLSCAN_NAMES else KEYS[name])
    if name in LOCAL_ENDPOINTS or name == "browserless_cloud":
        fields["endpoint"] = prefix + "_URL"
    if name in FETCH_PRIORITY:
        fields["priority"] = prefix + "_PRIORITY"
    if name == "firecrawl":
        fields["api_version"] = prefix + "_API_VERSION"
    if name == "browserless_cloud":
        fields["monthly_limit"] = prefix + "_MONTHLY_LIMIT"
    if name in SECURITY_CAPS:
        fields["request_limit"] = prefix + "_REQUEST_LIMIT"
    if name in ACTIVE_SCAN_DEFAULTS:
        fields["daily_limit"] = prefix + "_DAILY_LIMIT"
        fields["scan_monthly_limit"] = prefix + "_MONTHLY_LIMIT"
    if name in CLOUD_AI_FIELDS:
        fields.update(CLOUD_AI_FIELDS[name])
    if name == "ollama":
        fields["model"] = ollama.MODEL_ENV
    return fields


def provider_locks(name):
    return {field: env for field, env in provider_env(name).items() if env in os.environ}


def resolve(name, field, config, default, parse=lambda raw: raw):
    env = provider_env(name)[field]
    if env in os.environ:
        return parse(os.environ[env]), "env"
    if field in config:
        return config[field], "admin"
    return default, "default"


def model_field(field, config, name="openrouter"):
    def parse(raw):
        return raw if valid_model_field(field, raw, name) else ""
    return resolve(name, field, config, "", parse)


def ollama_model(config):
    return resolve("ollama", "model", config, "", lambda raw: raw if ollama.valid_model(raw) else "")


def integer(raw, lowest, highest, bad):
    if re.fullmatch(r"[0-9]{1,4}", raw) and lowest <= int(raw) <= highest:
        return int(raw)
    return bad


def scan_limit(name, config):
    return resolve(name, "daily_limit", config, ACTIVE_SCAN_DEFAULTS[name], lambda raw: integer(raw, 1, 25, 0))


def security_limit(name, config):
    _, default, maximum = SECURITY_CAPS[name]
    def parse(raw):
        return int(raw) if re.fullmatch(r"[0-9]{1,7}", raw) and 0 <= int(raw) <= maximum else 0
    return resolve(name,"request_limit",config,default,parse)


def scan_monthly_limit(name, config):
    return resolve(name,"scan_monthly_limit",config,SCAN_MONTHLY_MAX,lambda raw: integer(raw,0,SCAN_MONTHLY_MAX,0))


def reserve_security(path, key, name):
    if name not in SECURITY_CAPS:
        return False
    with connection(path) as db:
        db.execute("BEGIN IMMEDIATE")
        _, config = load(db, cipher(key))
        limit=security_limit(name,config.get(name,{}))[0]
        return reserve_security_count(db,name,security_period(SECURITY_CAPS[name][0]),limit)


def reserve_scan(path, key, name, daily, monthly):
    from .db import reserve_active_scan
    def limits(db):
        _, current = load(db,cipher(key))
        config=current.get(name,{})
        return scan_limit(name,config)[0],scan_monthly_limit(name,config)[0]
    return reserve_active_scan(path,name,daily,monthly,limits=limits)


def security_usage(path, data):
    with connection(path) as db:
        for name in (*SECURITY_CAPS,*ACTIVE_SCAN_DEFAULTS):
            provider=data["providers"][name]
            if name in SECURITY_CAPS:
                period=security_period(SECURITY_CAPS[name][0])
                provider["usage"]={"period":period,"count":security_count(db,name,period)}
            else:
                day=security_period("day")
                row=db.execute("SELECT count FROM active_scan_usage WHERE provider=? AND day=?",(name,day)).fetchone()
                monthly=db.execute("SELECT count FROM security_usage WHERE provider=? AND period=?",(name,day[:7])).fetchone()
                if monthly is None:
                    monthly=db.execute("SELECT COALESCE(SUM(count),0) AS count FROM active_scan_usage WHERE provider=? AND substr(day,1,7)=?",(name,day[:7])).fetchone()
                provider["usage"]={"period":day,"count":row["count"] if row else 0,
                                   "month":day[:7],"monthly_count":monthly["count"]}
    return data


def cloud_field(field, config):
    if field == "endpoint":
        return resolve("browserless_cloud", field, config, renderers.DEFAULT_CLOUD_ENDPOINT,
                       lambda raw: raw if raw in renderers.CLOUD_ENDPOINTS else "")
    return resolve("browserless_cloud", field, config, MONTHLY_DEFAULT, lambda raw: integer(raw, 1, 1000, 0))


def firecrawl_version(config):
    return resolve("firecrawl", "api_version", config, "v2", lambda raw: raw if raw in ("v1", "v2") else "")


def priority_field(name, config):
    default = FETCH_PRIORITY[name]
    return resolve(name, "priority", config, default, lambda raw: integer(raw, 1, 99, default))


def endpoint_field(name, config):
    if name == "browserless_cloud":
        return cloud_field("endpoint", config)
    value = private_endpoints.effective(name, config.get("endpoint"))
    source = "env" if "endpoint" in provider_locks(name) else ("admin" if value else "unset")
    return value, source


class InvalidSettings(ValueError):
    def __init__(self, message, field=None, fields=None, provider=None):
        super().__init__(message)
        self.fields = fields or ({field: message} if field else {})
        self.provider = provider

    def response(self):
        result = {"error": str(self)}
        if self.fields:
            result["fields"] = self.fields
        if self.provider:
            result["provider"] = self.provider
        return result


class SettingsUnavailable(Exception):
    pass


class RevisionConflict(Exception):
    pass


def cipher(key):
    try:
        return Fernet(key or "")
    except (TypeError, ValueError):
        raise SettingsUnavailable from None


def load(database, box):
    row = database.execute("SELECT revision, payload FROM runtime_settings WHERE id=1").fetchone()
    if row is None:
        return 0, {}
    try:
        values = json.loads(box.decrypt(row["payload"]))
        if not isinstance(values, dict):
            raise ValueError()
    except (InvalidToken, UnicodeError, ValueError, TypeError):
        raise SettingsUnavailable from None
    return row["revision"], values


def urlscan_config(values, name):
    """Resolve old two-slot stores without discarding or silently choosing a key."""
    config = dict(values.get(name, {}))
    if name not in URLSCAN_NAMES:
        return config
    saved = [values.get(n, {}).get("secret") for n in URLSCAN_NAMES]
    keys = {key for key in saved if key}
    env = [os.environ[k] for k in URLSCAN_ENV if k in os.environ]
    config["_urlscan_saved"] = bool(any(env)) if env else bool(keys)
    config["_urlscan_conflict"] = len(set(env)) > 1 if env else len(keys) > 1
    config.pop("secret", None)
    if len(keys) == 1:
        config["secret"] = next(iter(keys))
    return config


def urlscan_personal(overrides):
    keys = {overrides[n] for n in URLSCAN_NAMES if overrides.get(n)}
    return (next(iter(keys)) if len(keys) == 1 else "", len(keys) > 1)


def secret_for(name, config, overrides=None):
    if name in URLSCAN_NAMES:
        if overrides and any(n in overrides for n in URLSCAN_NAMES):
            key, conflict = urlscan_personal(overrides)
            return "" if conflict else key
        if config.get("_urlscan_conflict"):
            return ""
    if overrides and name in overrides and name not in SHARED_ONLY:
        return overrides[name]
    def parse(raw):
        pattern = FEED_KEY_PATTERN if name in FEED_PROVIDERS else ABN_GUID_PATTERN if name=="abn" else r"[!-~]{8,512}"
        return raw if isinstance(raw,str) and re.fullmatch(pattern,raw) else ""
    return resolve(name, "secret", config, "", parse)[0]


def enabled_field(name, config):
    return resolve(name, "enabled", config, False, lambda raw: raw.lower() in ("1", "true", "yes", "on"))


def is_enabled(name, config):
    return enabled_field(name, config)[0]


def ai_selection(settings):
    enabled = {name for name in AI_PROVIDERS if is_enabled(name, settings.get(name, {}))}
    locked = {name for name in enabled if "enabled" in provider_locks(name)}
    candidates = locked or enabled
    return (next(iter(candidates)) if len(candidates) == 1 else None, len(candidates) > 1)


def cloud_ai_missing(name, config, overrides=None):
    labels = {"model": "model identifier", "input_usd_per_million": "input price",
              "output_usd_per_million": "output price", "max_estimated_usd": "positive cost cap"}
    missing = [] if secret_for(name, config, overrides) else ["API credential"]
    for field, label in labels.items():
        value = model_field(field, config, name)[0]
        if not value or (field == "max_estimated_usd" and Decimal(value) <= 0):
            missing.append(label)
    return missing


def ready(name, config, overrides=None):
    if name in KEYLESS_CONTEXT:
        return True
    if name == "searxng":
        return bool(endpoint_field(name, config)[0])
    if name == "ollama":
        return bool(endpoint_field(name, config)[0] and ollama_model(config)[0])
    if name in renderers.LABELS:
        return bool(endpoint_field(name, config)[0]
                    and (name != "firecrawl" or firecrawl_version(config)[0] in ("v1", "v2"))
                    and (name != "browserless_cloud" or (secret_for(name, config, overrides) and cloud_field("monthly_limit", config)[0] > 0)))
    if not secret_for(name, config, overrides):
        return False
    if name in ACTIVE_SCAN_DEFAULTS:
        return scan_limit(name,config)[0] > 0
    if name not in CLOUD_AI_FIELDS:
        return True
    return not cloud_ai_missing(name, config, overrides)


def view(revision, settings, editable=True):
    providers = {}
    local = settings.get("searxng", {})
    local_active = editable and is_enabled("searxng", local) and ready("searxng", local)
    selected_ai, ai_conflict = ai_selection(settings)
    for name in PROVIDER_NAMES:
        config = urlscan_config(settings, name)
        enabled = is_enabled(name, config)
        configured = ready(name, config) if name in ("searxng", "ollama", *KEYLESS_CONTEXT) or name in CLOUD_AI_FIELDS or name in renderers.LABELS else bool(secret_for(name, config))
        record = {
            "enabled": editable and enabled,
            "configured": editable and configured,
            "active": editable and enabled and ready(name, config) and not (name == "brave" and local_active)
                      and (name not in AI_PROVIDERS or name == selected_ai),
            "conflict": name in AI_PROVIDERS and ai_conflict,
            "locked": provider_locks(name),
        }
        fields = {}
        if name in KEYS:
            secret = secret_for(name, config)
            record["credential_configured"] = editable and bool(secret)
            fields["secret"] = "env" if "secret" in record["locked"] else ("admin" if "secret" in config or config.get("_urlscan_saved") else "unset")
            if name in URLSCAN_NAMES:
                record["credential_conflict"] = bool(config.get("_urlscan_conflict"))
                record["credential_saved"] = editable and bool(config.get("_urlscan_saved"))
        if name == "ollama":
            record["model"], fields["model"] = ollama_model(config)
        if name in CLOUD_AI_FIELDS:
            record["missing"] = cloud_ai_missing(name, config)
            for field in CLOUD_AI_FIELDS[name]:
                record[field], fields[field] = model_field(field, config, name)
        if name in LOCAL_ENDPOINTS or name == "browserless_cloud":
            record["endpoint"], fields["endpoint"] = endpoint_field(name, config)
        if name in LOCAL_ENDPOINTS:
            record["endpoint_choices"] = list(private_endpoints.choices(name))
            record["endpoint_requires_allowlist"] = not record["endpoint_choices"] and "endpoint" not in record["locked"]
            if name in ("firecrawl", "browserless") and "endpoint" not in record["locked"]:
                draft = private_endpoints.normalise(name, config.get("endpoint"))
                if draft and not record["endpoint"]:
                    record["endpoint_draft"] = draft
                record["endpoint_draft_allowed"] = True
        if name in ("firecrawl", "browserless"):
            record["probe_endpoint"] = private_endpoints.probe_endpoint(name, config.get("endpoint")) if editable else ""
            record["probe_only"] = bool(record["probe_endpoint"] and not record["endpoint"])
        if name == "firecrawl":
            record["api_version"], fields["api_version"] = firecrawl_version(config)
        if name in renderers.LABELS:
            record["priority"], fields["priority"] = priority_field(name, config)
            record["mode"] = "content" if name != "firecrawl" else "raw HTML"
        if name == "browserless_cloud":
            record["monthly_limit"], fields["monthly_limit"] = cloud_field("monthly_limit", config)
        if name in SECURITY_CAPS:
            record["request_limit"], fields["request_limit"] = security_limit(name,config)
        if name in ACTIVE_SCAN_DEFAULTS:
            record["daily_limit"], fields["daily_limit"] = scan_limit(name,config)
            record["scan_monthly_limit"], fields["scan_monthly_limit"] = scan_monthly_limit(name,config)
        record["field_sources"] = fields
        record["enabled_source"] = enabled_field(name, config)[1]
        providers[name] = record
    return {"revision": revision, "editable": editable, "providers": providers,
            "app": policy.view(settings.get("app", {})),
            "deployment": "OIDC trust and groups, database, network and encryption keys are deployment-only."}


def read_settings(path, key):
    try:
        with connection(path) as db:
            data = view(*load(db, cipher(key)))
        return security_usage(path,data)
    except SettingsUnavailable:
        return view(None, {}, editable=False)


def saved_direct_ai_secret(path, key, name):
    """Use the admin's global credential, never a member's personal key."""
    if name not in ("openai", "groq"):
        return ""
    with connection(path) as db:
        _, values = load(db, cipher(key))
        return secret_for(name, values.get(name, {}))


def saved_renderer_probe_secret(path, key, name, endpoint):
    """Use the global credential only for its saved, still-approved origin."""
    if name not in ("firecrawl", "browserless", "browserless_cloud") or not endpoint:
        return ""
    try:
        with connection(path) as db:
            _, settings = load(db, cipher(key))
    except SettingsUnavailable:
        return ""
    config = settings.get(name, {})
    saved = (endpoint_field(name, config)[0] if name == "browserless_cloud"
             else private_endpoints.probe_endpoint(name, config.get("endpoint")))
    if endpoint != saved:
        return ""
    return secret_for(name, config)


def update_provider(name, prior, changes):
    if not isinstance(changes, dict):
        raise InvalidSettings("Provider settings must be an object.")
    allowed = {"enabled"} if name in ("searxng", *KEYLESS_CONTEXT) else {"enabled", "secret", "clear_secret"}
    if name == "ollama":
        allowed = {"enabled", "model"}
    if name in CLOUD_AI_FIELDS:
        allowed.update(CLOUD_AI_FIELDS[name])
    if name in renderers.LABELS:
        allowed.add("priority")
    if name == "firecrawl":
        allowed.add("api_version")
    if name == "browserless_cloud":
        allowed.update(("endpoint", "monthly_limit"))
    if name in LOCAL_ENDPOINTS:
        allowed.add("endpoint")
    if name in SECURITY_CAPS:
        allowed.add("request_limit")
    if name in ACTIVE_SCAN_DEFAULTS:
        allowed.update(("daily_limit","scan_monthly_limit"))
    if not set(changes) <= allowed:
        raise InvalidSettings("Unknown or deployment-only setting.")
    for field in changes:
        owner = "secret" if field == "clear_secret" else field
        if owner in provider_locks(name):
            raise InvalidSettings(f"{provider_locks(name)[owner]} is set by deployment. Remove it first and redeploy.", field=owner)
    candidate = dict(prior)
    for flag in ("enabled", "clear_secret"):
        if flag in changes and type(changes[flag]) is not bool:
            raise InvalidSettings("Provider switches must be true or false.", field="enabled" if flag == "enabled" else "secret")
    if "enabled" in changes:
        candidate["enabled"] = changes["enabled"]
    if changes.get("clear_secret"):
        if "secret" in changes:
            raise InvalidSettings("Choose either replace or remove credential.", field="secret")
        candidate["secret"] = ""
        if "enabled" not in provider_locks(name):
            candidate["enabled"] = False
    if "secret" in changes:
        value = changes["secret"]
        if name=="abn" and (not isinstance(value,str) or not re.fullmatch(ABN_GUID_PATTERN,value)):
            raise InvalidSettings("Enter the registration GUID from ABN Lookup.",field="secret")
        if not isinstance(value, str) or not re.fullmatch(FEED_KEY_PATTERN if name in FEED_PROVIDERS else r"[!-~]{8,512}", value):
            raise InvalidSettings("Enter a valid provider credential without whitespace (8–512 characters).", field="secret")
        candidate["secret"] = value
    for field, minimum, maximum in (("priority", 1, 99), ("monthly_limit", 1, 1000), ("daily_limit", 1, 25)):
        if field in changes:
            value = changes[field]
            if type(value) is not int or not minimum <= value <= maximum:
                raise InvalidSettings(f"{field.replace('_', ' ').capitalize()} must be a whole number between {minimum} and {maximum}.", field=field)
            candidate[field] = value
    for field, maximum in (("request_limit", SECURITY_CAPS.get(name,("",0,0))[2]),("scan_monthly_limit", SCAN_MONTHLY_MAX)):
        if field in changes:
            value=changes[field]
            if type(value) is not int or not 0 <= value <= maximum:
                raise InvalidSettings(f"Enter a whole number from 0 to {maximum}.",field=field)
            candidate[field]=value
    if name == "firecrawl" and "api_version" in changes:
        value = changes["api_version"]
        if value not in ("v1", "v2"):
            raise InvalidSettings("Select Firecrawl API v2 or legacy v1.", field="api_version")
        candidate["api_version"] = value
    if "endpoint" in changes:
        value = changes["endpoint"]
        if name in LOCAL_ENDPOINTS:
            choices = private_endpoints.choices(name)
            canonical = private_endpoints.normalise(name, value)
            # A private origin may be staged while no deployment choices are available.
            # It remains unusable until separately approved and isolated.
            draft_allowed = name in ("firecrawl", "browserless") and not choices and bool(canonical)
            if value and (not isinstance(value, str) or (canonical if name in ("firecrawl", "browserless") else value) not in choices) and not draft_allowed:
                if name in ("firecrawl", "browserless"):
                    label = "Firecrawl" if name == "firecrawl" else "Browserless (self-hosted)"
                    if choices:
                        approved = ", ".join(choices[:3])
                        if len(choices) > 3:
                            approved += " (more in the dropdown)"
                        raise InvalidSettings(f"{label}: this Service URL is not approved for rendering. Select a network-isolated URL: {approved}.", field="endpoint")
                    raise InvalidSettings(f"{label}: enter a private HTTP service URL with an IP address and port. A saved draft cannot render pages until its network route is approved.", field="endpoint")
                raise InvalidSettings("Select an approved private service URL from the dropdown.", field="endpoint")
            if value == "":
                candidate.pop("endpoint", None)
            elif isinstance(value, str):
                candidate["endpoint"] = private_endpoints.normalise(name, value)
            else:
                raise InvalidSettings("Enter or choose a service URL.", field="endpoint")
        else:
            if not isinstance(value, str) or value not in renderers.CLOUD_ENDPOINTS:
                raise InvalidSettings("Choose an approved Browserless Cloud region.", field="endpoint")
            candidate["endpoint"] = value
    if name == "ollama" and "model" in changes:
        if not ollama.valid_model(changes["model"]):
            raise InvalidSettings("Enter the name of an installed local Ollama model, not a cloud model.", field="model")
        candidate["model"] = changes["model"]
    for field in (CLOUD_AI_FIELDS[name].keys() & changes.keys()) if name in CLOUD_AI_FIELDS else ():
        value = changes[field]
        if not isinstance(value, str):
            raise InvalidSettings("Model and pricing fields must be text.", field=field)
        if value:
            if field == "model":
                if not valid_model_field(field, value, name):
                    message = "Enter a provider/model identifier." if name == "openrouter" else "Enter a valid model identifier for this provider."
                    raise InvalidSettings(message, field=field)
            elif not PRICE.fullmatch(value):
                raise InvalidSettings("Enter a finite, non-negative decimal price (USD per million tokens).", field=field)
            elif field == "max_estimated_usd" and Decimal(value) > COST_LIMIT:
                raise InvalidSettings("The estimated USD cap cannot exceed $0.02 per request.", field=field)
        candidate[field] = value
    if changes.get("enabled") is True and not ready(name, candidate):
        if name in CLOUD_AI_FIELDS:
            label = {"openrouter": "OpenRouter", "openai": "OpenAI", "groq": "Groq"}[name]
            raise InvalidSettings(label + " needs: " + ", ".join(cloud_ai_missing(name, candidate)) + ". Save configuration only to keep your draft while it is off.")
        if name == "ollama":
            raise InvalidSettings("Configure a fixed private Ollama endpoint in deployment and enter an installed model.", field="model" if not ollama_model(candidate)[0] else "endpoint")
        if name == "searxng":
            raise InvalidSettings("Configure the local search endpoint at deployment before enabling it.", field="endpoint")
        if name in ("firecrawl", "browserless"):
            raise InvalidSettings("Configure a fixed, network-isolated rendering service at deployment before enabling it.", field="endpoint")
        raise InvalidSettings("Configure a credential and any required pricing before enabling a provider.", field="secret")
    return candidate


def set_urlscan_key(settings, updates):
    # Both older API field names are accepted, but one credential owns both
    # functions. Conflicting legacy values stay intact until explicitly replaced.
    changes = [(name, updates[name]) for name in URLSCAN_NAMES if name in updates]
    if any(not isinstance(fields, dict) for _, fields in changes):
        raise InvalidSettings("Provider settings must be an object.")
    key_changes = [(name, {k: fields[k] for k in ("secret", "clear_secret") if k in fields})
                   for name, fields in changes if "secret" in fields or "clear_secret" in fields]
    if not key_changes:
        return
    change = key_changes[0][1]
    if change.get("clear_secret") is True and any("enabled" in provider_locks(name)
            and is_enabled(name, settings.get(name, {})) for name in URLSCAN_NAMES):
        raise InvalidSettings("Turn off the environment-managed urlscan.io check before removing its key.", field="secret", provider="urlscan")
    if any(other != change for _, other in key_changes):
        raise InvalidSettings("Enter one urlscan.io API key for both checks.", field="secret", provider="urlscan")
    try:
        candidate = update_provider("urlscan", {}, change)
    except InvalidSettings as error:
        error.provider = "urlscan"
        raise
    if "secret" not in candidate:
        return
    for name in URLSCAN_NAMES:
        prior = dict(settings.get(name, {}))
        prior.pop("secret", None)
        if name == "urlscan":
            prior["secret"] = candidate["secret"]
        if change.get("clear_secret") and "enabled" not in provider_locks(name):
            prior["enabled"] = False
        settings[name] = prior
    for name, fields in changes:
        updates[name] = {field: value for field, value in fields.items() if field not in ("secret", "clear_secret")}


def save_settings(path, key, document):
    box = cipher(key)
    if not isinstance(document, dict) or set(document) not in ({"revision", "providers"}, {"revision", "app"}):
        raise InvalidSettings("Submit a settings revision and one kind of settings change.")
    revision = document["revision"]
    app_change = "app" in document
    updates = document["app" if app_change else "providers"]
    if type(revision) is not int or revision < 0 or not isinstance(updates, dict) or not updates:
        raise InvalidSettings("Submit a valid revision and at least one update.")
    if not set(updates) <= (policy.EDITABLE_FIELDS if app_change else set(PROVIDER_NAMES)):
        raise InvalidSettings("Unknown or deployment-only setting.")
    with connection(path) as db:
        db.execute("BEGIN IMMEDIATE")
        actual, settings = load(db, box)
        if revision != actual:
            raise RevisionConflict
        if app_change:
            candidate = dict(settings.get("app", {}))
            for field, value in updates.items():
                env = policy.envelope(field)
                if env in os.environ:
                    raise InvalidSettings(f"{env} is set by deployment. Remove it first and redeploy.", field=field)
                if value is None:
                    candidate.pop(field, None)
                elif field == policy.LOGIN_FIELD:
                    if not policy.valid_login_label(value):
                        raise InvalidSettings("Use a plain text login label of 1 to 48 characters.", field=field)
                    candidate[field] = value.strip()
                elif policy.valid(field, value):
                    candidate[field] = value
                else:
                    _, _, minimum, maximum = policy.FIELDS[field]
                    label = field.replace("_", " ").capitalize()
                    raise InvalidSettings(f"{label} must be a whole number from {minimum} to {maximum}.", field=field)
            settings["app"] = candidate
        else:
            updates = dict(updates)
            set_urlscan_key(settings, updates)
            selected = [name for name in AI_PROVIDERS & updates.keys()
                        if isinstance(updates[name], dict) and updates[name].get("enabled") is True]
            if len(selected) > 1:
                raise InvalidSettings("Enable only one AI explanation provider at a time.")
            for name, changes in updates.items():
                try:
                    raw = settings.get(name, {})
                    candidate = update_provider(name, urlscan_config(settings, name), changes)
                    if name in URLSCAN_NAMES:
                        # Never duplicate the resolved key in the encrypted store.
                        candidate.pop("secret", None)
                        candidate.pop("_urlscan_saved", None)
                        candidate.pop("_urlscan_conflict", None)
                        if "secret" in raw:
                            candidate["secret"] = raw["secret"]
                    settings[name] = candidate
                    if name in FEED_PROVIDERS and (changes.get("enabled") is False or changes.get("clear_secret") or "secret" in changes):
                        db.execute("DELETE FROM threat_feed_cache WHERE provider=?", (name,))
                except InvalidSettings as error:
                    error.provider = name
                    raise
            if selected:
                for name in AI_PROVIDERS - set(selected):
                    cfg = settings.get(name, {})
                    if "enabled" in provider_locks(name) and is_enabled(name, cfg):
                        env = provider_locks(name)["enabled"]
                        raise InvalidSettings(f"{env} selects the active provider. Remove it first and redeploy.")
                    if name in settings and cfg.get("enabled") and "enabled" not in provider_locks(name):
                        cfg["enabled"] = False
        current = actual + 1
        payload = box.encrypt(json.dumps(settings, separators=(",", ":")).encode())
        db.execute("INSERT INTO runtime_settings(id, revision, payload, updated_at) VALUES (1, ?, ?, ?) "
                   "ON CONFLICT(id) DO UPDATE SET revision=excluded.revision, payload=excluded.payload, "
                   "updated_at=excluded.updated_at", (current, payload, time.time()))
    return security_usage(path,view(current, settings))


def app_policy(path, key):
    """Effective app limits, with deployment defaults if admin storage is unavailable."""
    try:
        with connection(path) as db:
            _, settings = load(db, cipher(key))
    except SettingsUnavailable:
        settings = {}
    return {field: record["value"] for field, record in policy.view(settings.get("app", {})).items()}


def worker_settings(path, key, owner=None):
    """Load an independent job snapshot, never falling back to active providers."""
    try:
        with connection(path) as db:
            box = cipher(key)
            revision, settings = load(db, box)
            overrides = {}
            if owner is not None:
                from .profile import load_overrides
                _, overrides = load_overrides(db, box, owner)
    except SettingsUnavailable:
        revision, settings = None, {}
    active = {}
    if revision is not None and overrides:
        # Never share personal-provider results, even between revisions of the same profile.
        active['personal_profile'] = True
    read_seconds = policy.view(settings.get("app", {}))["retailer_read_seconds"]["value"]
    if read_seconds != policy.DEFAULTS["retailer_read_seconds"]:
        active["retailer_read_seconds"] = read_seconds
    if revision is None:
        return None, active
    for name in KEYLESS_CONTEXT:
        if is_enabled(name, settings.get(name, {})):
            active[name] = True
    search = settings.get("searxng", {})
    endpoint = endpoint_field("searxng", search)[0]
    if endpoint and is_enabled("searxng", search):
        active.update(SHOPSLEUTH_SEARXNG_ENABLED="1", SHOPSLEUTH_SEARXNG_URL=endpoint)
    tools = {}
    for name in sorted(FETCH_PRIORITY, key=lambda item: (priority_field(item, settings.get(item, {}))[0], FETCH_PRIORITY[item])):
        config = settings.get(name, {})
        if is_enabled(name, config) and ready(name, config, overrides):
            tools[name] = {"endpoint": endpoint_field(name, config)[0], "secret": secret_for(name, config, overrides)}
            if name == "firecrawl":
                tools[name]["api_version"] = firecrawl_version(config)[0]
            if name == "browserless_cloud":
                tools[name]["monthly_limit"] = cloud_field("monthly_limit", config)[0]
    if tools:
        active["fetch_tools"] = tools
    selected_ai, _ = ai_selection(settings)
    local_ai = settings.get("ollama", {})
    if selected_ai == "ollama" and ready("ollama", local_ai):
        active["ollama"] = {"endpoint": endpoint_field("ollama", local_ai)[0], "model": ollama_model(local_ai)[0]}
    for name in KEYS:
        config = urlscan_config(settings, name)
        if name in CLOUD_AI_FIELDS and selected_ai != name:
            continue
        if name == "brave" and "SHOPSLEUTH_SEARXNG_URL" in active:
            continue
        if name in KEYS and name not in renderers.LABELS and is_enabled(name, config) and ready(name, config, overrides):
            active[KEYS[name]] = secret_for(name, config, overrides)
            if name in ACTIVE_SCAN_DEFAULTS:
                active.setdefault("active_scan_limits",{})[name] = scan_limit(name,config)[0]
                active.setdefault("scan_monthly_limits",{})[name] = scan_monthly_limit(name,config)[0]
            if name in CLOUD_AI_FIELDS:
                active.update({env: model_field(field, config, name)[0] for field, env in CLOUD_AI_FIELDS[name].items()})
    return revision, active


def evidence_scope(key, revision, settings, blocked_suffixes, owner):
    """Opaque scope of the actual investigation policy, not a secret hash to log.

    Include the ordered renderer tiers because dict key sorting otherwise
    makes different retry policies look identical. Use a keyed, purpose-
    separated HMAC rather than storing credentials or raw credential digests.
    An unavailable encryption key/snapshot disables completed-result reuse.
    """
    if revision is None:
        return None
    document = {
        "revision": revision,
        "settings": settings,
        "renderer_order": list(settings.get("fetch_tools", {})),
        "blocked_suffixes": sorted(set(blocked_suffixes)),
        "release": policy.release(),
        "personal_owner": owner if settings.get("personal_profile") else None,
    }
    payload = json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
    return hmac.digest(key.encode(), b"shopsleuth:evidence-scope:v1\0" + payload, "sha256").hex()
