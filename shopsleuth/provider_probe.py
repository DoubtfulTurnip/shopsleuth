"""Explicit administrator-only health checks. No inference or user evidence."""
from . import domain_context, searx, settings
from .db import connection
from .sources import ProviderHTTPError, provider_json

PROVIDERS = ("searxng", "brave", "web_risk", "urlscan", "phishtank", "urlhaus", "checkphish", "urlscan_private", "nzbn", "gleif", "companies_house", "abn", "siren", "us_ny", "us_co", "us_tx", "dns_context", "rdap_context", "archive_context", "openrouter", "openai", "groq", "ollama")
QUOTA = ("brave", "web_risk", "urlscan", "phishtank", "urlhaus", "checkphish", "urlscan_private", "nzbn", "gleif", "companies_house", "abn", "siren", "us_ny", "us_co","us_tx")
FIXTURE_DOMAIN = "example.com"
FIXTURE_URL = "https://example.com/"
FIXTURE_QUERY = "IANA example domains"
METADATA = {"openai": "https://api.openai.com/v1/models", "groq": "https://api.groq.com/openai/v1/models"}


class ProbeConfiguration(ValueError):
    """Only fixed operator-facing messages may be propagated."""


class ProbeUnavailable(RuntimeError):
    """A fixed diagnostic for a temporarily unavailable upstream service."""

    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


def _test_urlscan(operation):
    # Never relay provider error text or credentials. The request is a fixed
    # fixture or a credential-only quota lookup, not a shopper URL or scan.
    try:
        return operation()
    except ProviderHTTPError as exc:
        if exc.status == 400:
            raise ProbeConfiguration("urlscan.io rejected the test request. The saved key may have the wrong format. Check that you copied the API key (not a password) from urlscan.io Settings & API, then save it again.") from None
        if exc.status in (401, 403):
            raise ProbeConfiguration("urlscan.io did not accept the saved API key or its permissions. Check that the key is active and has the required access.") from None
        if exc.status == 429:
            raise ProbeUnavailable("urlscan.io has reached its request limit. Check your account quota and try again later.", 429) from None
        if 500 <= exc.status <= 599:
            raise ProbeUnavailable("urlscan.io is temporarily unavailable. Try again later.") from None
        raise


def _model_message(data, model, label):
    entries = data.get("data")
    if not isinstance(entries, list):
        raise ValueError("Unexpected response")
    if model:
        found = any(isinstance(row, dict) and row.get("id") == model for row in entries[:1000])
        message = (f"{label} is connected. Your selected model is listed." if found else
                   f"{label} is connected, but your selected model was not found. Choose another model.")
    else:
        message = f"{label} is connected. Choose a model before using it."
    return message + " No AI analysis was run."


def probe(path, storage_key, name):
    if name not in PROVIDERS:
        raise ProbeConfiguration("Choose a supported provider.")
    with connection(path) as db:
        _, values = settings.load(db, settings.cipher(storage_key))
        config = settings.urlscan_config(values, name)
    if name in ("searxng", "ollama"):
        endpoint = settings.endpoint_field(name, config)[0]
        if not endpoint:
            raise ProbeConfiguration("Enter and save an approved service URL before testing.")
        if name == "searxng":
            data = provider_json(searx.endpoint({searx.ENDPOINT: endpoint}),
                                 params={"q": FIXTURE_QUERY, "format": "json", "language": "en-NZ"}, deadline=15)
            if not isinstance(data.get("results"), list):
                raise ValueError("Unexpected response")
            return "SearXNG is connected. A test search worked."
        data = provider_json(endpoint + "/v1/models", deadline=5)
        return _model_message(data, settings.ollama_model(config)[0], "Ollama")
    if name == "dns_context":
        if not domain_context.dns(FIXTURE_DOMAIN):
            raise ValueError("No usable records")
        return "Public DNS is connected. A test domain lookup worked."
    if name == "rdap_context":
        if not domain_context.rdap(FIXTURE_DOMAIN):
            raise ValueError("No usable records")
        return "Domain registration lookup is connected. A test lookup worked."
    if name == "archive_context":
        if not settings.reserve_security(path,storage_key,name):
            raise ProbeUnavailable("Daily archive lookup allowance used.",429)
        if not domain_context.archive_observation(FIXTURE_DOMAIN):
            raise ValueError("The public archive returned no usable homepage observation.")
        return "Archive lookup is connected. An existing public homepage capture was found; no scan was submitted."
    if name in ("gleif","siren","us_ny","us_co","us_tx"):
        from . import business_registry
        if not settings.reserve_security(path,storage_key,name):
            raise ProbeUnavailable("ShopSleuth allowance used; no request was sent. Review the daily cap.",429)
        business_registry.probe(name)
        return business_registry.LABELS[name]+" is connected. A fixed public register lookup worked. No shopper data was sent."
    key = settings.secret_for(name, config)
    if not key and config.get("_urlscan_conflict"):
        raise ProbeConfiguration("Two different urlscan.io keys are configured. Save one key for both checks, or reconcile the environment variables.")
    if not key:
        raise ProbeConfiguration("Save a shared API key before testing. Personal keys are not used.")
    if name in settings.SECURITY_CAPS and name != "urlscan" and not settings.reserve_security(path,storage_key,name):
        raise ProbeUnavailable("ShopSleuth allowance used; no request was sent. Review the cap and reset period.",429)
    if name == "brave":
        data = provider_json("https://api.search.brave.com/res/v1/web/search",
                             params={"q": FIXTURE_QUERY, "count": 1, "country": "NZ"},
                             headers={"X-Subscription-Token": key}, deadline=5)
        if data.get("type") != "search" or not isinstance(data.get("web", {}).get("results"), list):
            raise ValueError("Unexpected response")
        return "Brave is connected. A test search worked. This may count toward your provider allowance."
    if name == "web_risk":
        data = provider_json("https://webrisk.googleapis.com/v1/uris:search",
                             params={"uri": FIXTURE_URL, "threatTypes": ["MALWARE", "SOCIAL_ENGINEERING"]},
                             headers={"x-goog-api-key": key}, deadline=5)
        if data and not isinstance(data.get("threat"), dict):
            raise ValueError("Unexpected response")
        return "Web Risk is connected. A test safety lookup worked. This may count toward your provider allowance."
    if name == "urlscan":
        from .urlscan import sightings
        from .active_scans import private_quota
        scan = settings.is_enabled("urlscan_private", values.get("urlscan_private", {}))
        search = settings.is_enabled("urlscan", config) or not scan
        messages = []
        if search:
            if not settings.reserve_security(path, storage_key, name):
                if not scan:
                    raise ProbeUnavailable("ShopSleuth search allowance used; no request was sent. Review the cap and reset period.", 429)
                messages.append("Previous scans: ShopSleuth search allowance used; search was not tested.")
            else:
                _test_urlscan(lambda: sightings(FIXTURE_DOMAIN, key))
                messages.append("Previous scans: connected to urlscan.io's scan database.")
        if scan:
            try:
                quota = _test_urlscan(lambda: private_quota(key))
                messages.append(f"New scans: {quota['scan_remaining']} of {quota['scan_limit']} account scans remaining today (UTC).")
                if "search_limit" in quota:
                    messages.append(f"Account searches: {quota['search_remaining']} of {quota['search_limit']} remaining today (UTC).")
            except (ProbeConfiguration, ProbeUnavailable):
                raise
            except (KeyError, TypeError, ValueError):
                messages.append("New scans: no usable restricted-visibility scan allowance confirmed. Check your account plan and limits.")
        return " ".join(messages) + " No new scan was requested."
    if name == "urlscan_private":
        from .active_scans import private_quota
        _test_urlscan(lambda: private_quota(key))
        return "urlscan.io is connected. Your account has allowance for new scans with restricted visibility. No new scan was requested."
    if name == "checkphish":
        from .active_scans import run_scan
        if not settings.reserve_scan(path,storage_key,name,settings.scan_limit(name,config)[0],settings.scan_monthly_limit(name,config)[0]):
            raise ProbeConfiguration("ShopSleuth scan allowance used or another scan started recently; no request was sent. Review the caps or try later.")
        result=run_scan(name,key,FIXTURE_URL)
        return "CheckPhish accepted an example scan. " + ("A result was returned." if result["signals"] else "Result still pending or inconclusive.")
    if name in ("companies_house","abn"):
        from . import business_registry
        try:
            business_registry.probe(name,key)
        except ProviderHTTPError as exc:
            if exc.status in (400,401,403):
                raise ProbeConfiguration("The register rejected the saved credential. Check your API key or registration GUID.") from None
            if exc.status==429:
                raise ProbeUnavailable("The register request limit was reached. Try again later.",429) from None
            raise
        except ValueError:
            raise ProbeConfiguration("The register did not accept the saved credential or returned no usable test record. Check the API key or GUID.") from None
        return business_registry.LABELS[name]+" is connected. A fixed public register lookup worked. No shopper data was sent."
    if name == "nzbn":
        from .nzbn import probe_connection
        try:
            probe_connection(key)
        except ProviderHTTPError as exc:
            if exc.status in (400, 401, 403):
                raise ProbeConfiguration("NZBN did not accept the saved production subscription key. Check the approved subscription and its key.") from None
            if exc.status == 429:
                raise ProbeUnavailable("NZBN request limit reached. Try again later.", 429) from None
            if exc.status >= 500:
                raise ProbeUnavailable("NZBN register temporarily unavailable. Try again later.") from None
            raise
        return "NZBN is connected. A fixed documented public register lookup worked. No shopper data was sent."
    if name in settings.FEED_PROVIDERS:
        from .threat_feeds import probe_connection
        return probe_connection(name,key)
    if name == "openrouter":
        data = provider_json("https://openrouter.ai/api/v1/key", headers={"Authorization": "Bearer " + key}, deadline=5)
        if not isinstance(data.get("data"), dict):
            raise ValueError("Unexpected response")
        return "OpenRouter is connected. The saved API key works. Model access has not been tested. No AI analysis was run."
    data = provider_json(METADATA[name], headers={"Authorization": "Bearer " + key}, deadline=5)
    return _model_message(data, settings.model_field("model", config, name)[0], {"openai": "OpenAI", "groq": "Groq"}[name])
