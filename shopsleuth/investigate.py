"""Collect retailer evidence and produce an assessment with explicit coverage."""
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import urlsplit, urlunsplit

from bs4 import BeautifulSoup

from . import domain_context, renderers, searx, research, urlscan, threat_feeds, regions, merchant, sources, trust, grades
from .classification import ordinary_product, SENSITIVE
from .redaction import redact_credentials
from .fetch import FetchFailure, UnsafeURL, fetch
from .sources import provider_setting, search_links, synthesis, threat

SCOPE = "Business registration could not be confirmed from the available sources."


def public_link(url):
    parsed = urlsplit(url)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


def _clean_text(value, limit=120):
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _schema_name(value):
    if not isinstance(value, str):
        return ""
    return re.sub(r"^https?://schema[.]org/", "", value)


def _listed_price(currency, price):
    if not re.fullmatch(r"[A-Z]{3}", str(currency)) or not re.fullmatch(
        r"[0-9]{1,9}(\.[0-9]{1,4})?", str(price),
    ):
        return None
    return str(currency), str(price)


def _gtin(value):
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return ""
    digits = str(value).strip()
    if not re.fullmatch(r"[0-9]+", digits) or len(digits) not in (8, 12, 13, 14):
        return ""
    weighted = sum(int(digit) * (3 if index % 2 == 0 else 1)
                   for index, digit in enumerate(reversed(digits[:-1])))
    return digits if (-weighted % 10) == int(digits[-1]) else ""


def _product_label(record):
    name = _clean_text(record.get("name"))
    if not name:
        return ""
    raw_offers = record.get("offers")
    offers = raw_offers[:8] if isinstance(raw_offers, list) else [raw_offers]
    prices = {}
    availability = set()
    states = {"InStock": "in stock", "OutOfStock": "out of stock", "PreOrder": "pre-order",
              "BackOrder": "back order", "SoldOut": "sold out", "LimitedAvailability": "limited availability"}
    for offer in offers:
        if not isinstance(offer, dict):
            continue
        price = _listed_price(offer.get("priceCurrency"), offer.get("price"))
        if price:
            currency, amount = price
            prices.setdefault((currency, Decimal(amount)), currency + " " + amount)
        state = states.get(_schema_name(offer.get("availability")))
        if state:
            availability.add(state)
    parts = [name]
    if len(prices) == 1:
        parts.append(next(iter(prices.values())))
    elif len(prices) > 1:
        parts.append("multiple listed prices")
    if len(availability) == 1:
        parts.append(next(iter(availability)))
    elif len(availability) > 1:
        parts.append("availability varies by offer")
    mpn = _clean_text(record.get("mpn"), 48)
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._/+-]{0,47}", mpn):
        parts.append("MPN " + mpn)
    for key in ("gtin", "gtin14", "gtin13", "gtin12", "gtin8"):
        gtin = _gtin(record.get(key))
        if gtin:
            parts.append("GTIN " + gtin)
            break
    return " · ".join(parts)


def _selected_product(soup,url):
    from .listing_identity import select
    selected=select(soup,url)
    product=research.product(soup,url,selected=selected)
    return selected[0], product


def site(url, blocked, *, settings=None, reserve=None, record_fetch=None, classify=None, product_capture=None):
    read_seconds = (settings or {}).get("retailer_read_seconds")
    record = record_fetch or (lambda *args: None)
    try:
        final, data = (fetch(url, blocked, read_seconds=read_seconds) if read_seconds else fetch(url, blocked))
    except UnsafeURL:
        record("direct", "unsafe")
        record("overall", "failed")
        raise
    except FetchFailure as exc:
        # FetchFailure contains only fixed internal explanations. Classify known
        # reasons; never persist exception text or unexpected upstream details.
        message = str(exc)
        outcome = "failed"
        if "HTTP 429" in message: outcome = "rate_limit"
        elif any(f"HTTP {status}" in message for status in (401,403,451)) or "verification challenge" in message: outcome = "refused"
        elif any(f"HTTP {status}" in message for status in (404,410)): outcome = "not_found"
        elif "time limit" in message: outcome = "timeout"
        elif "HTTPS connection could not be verified" in message: outcome = "tls"
        elif "could not be resolved" in message or "connection could not be completed" in message: outcome = "network"
        record("direct", outcome)
        record("overall", "failed")
        raise
    soup = BeautifulSoup(data, "html.parser")
    if renderers.is_challenge(soup):
        record("direct", "refused")
        record("overall", "failed")
        raise FetchFailure("The retailer presented a verification challenge.")
    row, product = _selected_product(soup,final)
    record("direct", "success" if product else "no_product")
    rendered_by = ""
    notes = []
    if not product and renderers.product_url(url, blocked) and renderers.product_url(final, blocked):
        for name, config in (settings or {}).get("fetch_tools", {}).items():
            label = renderers.LABELS[name]
            try:
                rendered = renderers.render(name, config, final, blocked, reserve)
            except renderers.RenderingRefused as exc:
                record(name, exc.outcome)
                notes.append("The retailer or renderer did not permit the request. No further renderers were used.")
                break
            except renderers.RenderingUnavailable as exc:
                record(name, exc.outcome)
                notes.append(str(exc) or (label + " was unavailable."))
                continue
            rendered_soup = BeautifulSoup(rendered, "html.parser")
            if renderers.is_challenge(rendered_soup):
                record(name,"refused")
                notes.append("The retailer did not permit rendering. No further renderers were used.")
                break
            row, product = _selected_product(rendered_soup,final)
            record(name, "success" if product else "no_product")
            if product:
                soup, rendered_by = rendered_soup, label
                break
    title = soup.title.get_text(" ", strip=True)[:150] if soup.title else ""
    facts = []
    signals = []
    if title:
        facts.append("Page title: " + title)
    if urlsplit(final).hostname != urlsplit(url).hostname:
        facts.append("The request was redirected from the submitted hostname.")
        signals.append("redirected_host")
    if urlsplit(final).scheme == "https":
        facts.append("The page loaded over HTTPS. This only describes the connection.")
    else:
        facts.append("The page used unencrypted HTTP. Do not enter payment or account details on it.")
        signals.append("unencrypted_page")
    from .listing_identity import same_listing
    # A direct one-way HTTPS upgrade on the identical host/path/variant is
    # useful identity evidence only. Never grant additional research or
    # ordinary-product eligibility based on this equivalence.
    exact_listing=same_listing(url,final)
    attributed=exact_listing or same_listing(url,final,allow_https_upgrade=True)
    if product and attributed and not exact_listing:
        product["no_external_product_research"]=True
    if product and attributed:
        label=_product_label(row)
        facts.append("Retailer-supplied product information: " + label)
        facts.append("Identification source: " + product["identity_basis"] + ".")
        facts.append("Listed prices and availability were not verified at checkout.")
        if exact_listing and not rendered_by and research.safe_public_url(url):
            context=merchant.listing_context(soup,row)
            if context:
                product["listing_context"]=context
                if context.get("seller"):
                    facts.append("The exact item listing names the seller: "+context["seller"]+".")
                if context.get("seller_conflict"):
                    facts.append("The exact item listing gives conflicting seller names.")
                if context.get("marketplace"):
                    facts.append("The exact item listing states that it is sold by a marketplace seller.")
                if context.get("return_days"):
                    facts.append(f'The product page advertises a {context["return_days"]}-day returns window; conditions and exceptions apply.')
                    signals.append("merchant_policies")

    else:
        facts.append("No single product listing was identified on the submitted page.")
        product=None
    record("overall", "success" if product else "no_product")
    source = "Retailer website" + (" via " + rendered_by if rendered_by else "")
    if product_capture is not None and attributed:
        try:
            product_capture(product,
                            bool(product and research.clean(product["name"]) and exact_listing and not rendered_by and ordinary_product(soup,url,final)))
        except Exception:
            pass
    if classify is not None and product and research.clean(product["name"]) and exact_listing and not rendered_by:
        # Isolated, non-reporting classification of fresh direct evidence.
        # Failure never prevents a user's investigation and never contributes.
        try:
            classify(ordinary_product(soup, url, final))
        except Exception:
            pass
    row={"source": source, "url": public_link(final), "facts": facts + notes, "signals":signals}
    if research.safe_public_url(url) and research.safe_public_url(final) and research.hostname(url)==research.hostname(final):
        disclosures,merchant_signals,names,numbers=merchant.inspect(soup,research.hostname(url),True,page_url=final)
        row["facts"].extend(disclosures)
        row["signals"].extend(merchant_signals)
        row["merchant_names"]=names
        row["merchant_nzbns"]=numbers
        if not rendered_by:
            from . import business_registry
            row["_registry_claims"]=business_registry.claims(soup,final)
            row["_marketplace_links"]=merchant.marketplace_links(soup,final)
            row["_merchant_links"]=merchant.linked_disclosures(soup,final)
    return [row]


def search(url, blocked, *, settings=None, region="NZ"):
    if searx.enabled(settings):
        return searx.references(url, blocked, settings=settings) if region=="NZ" else searx.references(url,blocked,settings=settings,region=region)
    key = provider_setting("BRAVE_SEARCH_API_KEY", settings)
    if not key:
        return []
    domain = urlsplit(url).hostname
    if region=="NZ":
        found=search_links(f'"{domain}" reviews retailer',blocked,settings=settings)
    else:
        from .regions import REGIONS
        query=f'"{domain}" reviews retailer' + (" "+REGIONS[region] if region!="WORLD" else "")
        found=search_links(query,blocked,settings=settings,country="ALL")
    results = []
    seen = {domain}
    for url, title in found:
        link = public_link(url)
        hostname = urlsplit(link).hostname
        if hostname in seen or hostname.endswith("." + domain) or domain.endswith("." + hostname):
            continue
        seen.add(hostname)
        label = BeautifulSoup(title, "html.parser").get_text(" ", strip=True)
        results.append({
            "source": "Search reference", "url": link,
            "facts": [label[:160], "Search result only. The underlying claim has not been verified."],
        })
    return results


def _ai_failure(exc):
    """Classify provider exceptions without persisting upstream details."""
    from requests import exceptions as request_errors
    status=exc.status if isinstance(exc,sources.ProviderHTTPError) else None
    if status in (401,403): return "auth"
    if status==429: return "rate_limit"
    if status==402: return "account_limit"
    if isinstance(exc,request_errors.Timeout): return "timeout"
    if isinstance(exc,request_errors.ConnectionError): return "network"
    return "provider_unavailable"


def investigate(url, blocked, *, settings=None, reserve=None, record_fetch=None, classify=None, research_cache=None, region=regions.DEFAULT_REGION, feed_lookup=None, active_scans=(), scan_lookup=None, product_hint=None, seal_intake=None, reserve_security=None, progress=None, ai_usage=None, allow_unconfirmed_discovery=True):
    report_phase=progress or (lambda phase: None)
    report_phase("retailer")
    requested_region=region
    private_intake=False
    evidence = []
    gaps = [SCOPE]
    search_configured = searx.enabled(settings) or bool(provider_setting("BRAVE_SEARCH_API_KEY", settings))
    if not search_configured:
        gaps.append("Independent search is not configured.")
    from .db import SecurityAllowance, ScanAllowance
    if feed_lookup is not None:
        from .settings import KEYS
        with ThreadPoolExecutor(max_workers=2) as pool:
            checks=[(name,pool.submit(feed_lookup,name,url)) for name in threat_feeds.LABELS
                    if provider_setting(KEYS[name],settings)]
            for name,task in checks:
                try:
                    evidence.append(task.result())
                except SecurityAllowance:
                    gaps.append(threat_feeds.LABELS[name]+": ShopSleuth allowance used; no feed download was sent.")
                except Exception:
                    gaps.append(threat_feeds.LABELS[name]+" was unavailable; no safety conclusion from this source.")
    if not provider_setting("WEB_RISK_API_KEY", settings) or not research.safe_public_url(url):
        gaps.append("Google Web Risk was not checked for this URL.")
    try:
        if research.safe_public_url(url) and not any("verified_threat" in item.get("signals",[]) for item in evidence):
            evidence.extend(threat(url, settings=settings, blocked=blocked, **({"reserve_security": reserve_security} if reserve_security is not None else {})))
    except SecurityAllowance:
        gaps.append("Google Web Risk: ShopSleuth allowance used; no request was sent.")
    except Exception:
        gaps.append("The threat intelligence provider is unavailable.")
    matched = any("verified_threat" in item.get("signals", []) for item in evidence)
    checks = []
    identified = None
    ordinary = False
    def capture(value, eligible):
        nonlocal identified, ordinary
        identified, ordinary = value, eligible
    with ThreadPoolExecutor(max_workers=4) as pool:
        if matched:
            gaps.append("The retailer site was not opened because of a threat match.")
        else:
            checks.append(("Retailer website", pool.submit(site, url, blocked, settings=settings, reserve=reserve, record_fetch=record_fetch, classify=classify, product_capture=capture)))
        if provider_setting("URLSCAN_API_KEY",settings):
            checks.append((urlscan.LABEL,pool.submit(urlscan.lookup,url,blocked,settings, **({"reserve_security": reserve_security} if reserve_security is not None else {}))))
        else:
            gaps.append(urlscan.LABEL + " is not enabled or has no configured key.")
        for name, label in domain_context.NAMES.items():
            if name=="archive_context":
                continue
            if (settings or {}).get(name) is True:
                checks.append((label, pool.submit(domain_context.lookup, name, url, blocked)))
            else:
                gaps.append(label + " is not enabled.")
        for label, task in checks:
            try:
                items = task.result()
                evidence.extend(items)
                if label == "Independent search" and search_configured and not items:
                    gaps.append("Independent search returned no usable references.")
                if label in (*domain_context.NAMES.values(), urlscan.LABEL) and not items:
                    gaps.append(label + " returned no usable records or was outside supported coverage.")
                    if label==domain_context.NAMES["rdap_context"]:
                        manual=domain_context.manual_registration_reference(url,blocked)
                        if manual: evidence.append(manual)
            except SecurityAllowance:
                gaps.append(label + ": ShopSleuth allowance used; no request was sent.")
            except FetchFailure as exc:
                gaps.append(label + " could not be checked: " + str(exc))
            except UnsafeURL:
                gaps.append(label + " could not be checked because the URL or redirect did not pass the public-network safety check.")
            except Exception:
                gaps.append(label + " could not be checked.")
    if seal_intake is not None:
        # This is the actual end of the public URL preflight, not a timer.
        # No independent research, shared evidence cache or active scan has
        # run yet. The owner may no longer change the immutable snapshot.
        product_hint, private, community_allowed = seal_intake()
        private_intake=private
        if private or not community_allowed:
            research_cache = None
        if private:
            active_scans = ()
    if active_scans:
        from .active_scans import LABELS, eligible
        if not matched and ordinary and identified and eligible(url) and scan_lookup is not None:
            for name in active_scans:
                if name not in LABELS:
                    continue
                try:
                    evidence.append(scan_lookup(name,url))
                except ScanAllowance:
                    gaps.append(LABELS[name]+": ShopSleuth submission cap or cooldown prevented scanning; no request was sent.")
                except Exception:
                    gaps.append(LABELS[name]+": scan unavailable; no conclusion.")
        else:
            gaps.append("Active scanning was skipped: a confirmed ordinary public product page is required and known dangerous links are not submitted.")
    concern=any("active_scan_concern" in row.get("signals",[]) for row in evidence)
    # Infer the market only from the successfully fetched, exact public
    # listing. Never infer a user's location, or trust an unvisited URL.
    from .listing_identity import page_key
    listing_url = url if page_key(url) and not matched and any(
        row.get("source","").startswith("Retailer website") and row.get("url") == public_link(url)
        and "redirected_host" not in row.get("signals",[]) for row in evidence) else ""
    # A public homepage's country domain is a market hint, even if its
    # server refused our fetch. Never infer the shopper's or seller's location.
    homepage = urlsplit(url).path in ("","/")
    unverified_market = not listing_url and research.safe_public_url(url) and not matched and not any(
        row.get("source","").startswith("Retailer website") for row in evidence)
    region, region_source = regions.resolve(region, identified, listing_url or (url if unverified_market else ""))
    if unverified_market and not homepage and region_source=="domain":
        region_source="domain_unverified"
    reviews, offers, possible, listings = [], [], [], []
    page_read=any(row.get("source","").startswith("Retailer website") for row in evidence)
    safe=research.safe_public_url(url)
    hint = product_hint if safe and not matched and not identified and redact_credentials(product_hint,settings)==product_hint else None
    plan_attempted=False
    plan_diagnostics=[]
    ai_focus=None
    actions_done=[]
    candidate=None
    if not matched: report_phase("research")
    if not matched and safe and page_read and not private_intake and not hint and (homepage or ordinary):
        evidence.extend(merchant.read_linked_disclosures(evidence,research.hostname(url),blocked))
    if not matched and safe:
        # Continue independent verification even when the target page refused
        # access. Never retry that URL through a different renderer.
        try:
            refs, reviews, offers, possible, listings = research.collect(url, identified or ({**hint,"hint_only":True} if hint else None), blocked, settings,
                cache=research_cache if ordinary else None,region=region)
            if hint:
                # A shopper description is not authenticated product identity.
                # The alternative page may match supplied identifiers, but
                # without an original listing don't call it an exact comparison.
                possible.extend({"url":row["url"],"retailer":row["retailer"],
                    "region":row["region"],"seller_country":row["seller_country"],
                    "reason":"Matches supplied product identifiers; the original listing was not verified."}
                    for row in listings)
                listings=[]
                offers=[]
                reviews=[row for row in reviews if row["kind"]=="website"]
                for row in refs:
                    row["facts"]=[fact.replace("Matching product identifiers on the page.",
                        "Alternative page matches the shopper-supplied identifiers; original listing unverified.")
                        for fact in row["facts"] if not fact.startswith("Published rating ")] if row.get("source")=="Product research" else row["facts"]
            evidence.extend(refs)
            if search_configured and not refs:
                gaps.append("No relevant independent product or shop references were found.")
        except Exception:
            gaps.append("Independent product or shop research could not be completed.")
        if searx.enabled(settings):
            # A model may choose only predefined, applicable follow-ups after
            # observing initial evidence. Deterministic identity and policy
            # coverage never depend on the model succeeding.
            has_identity=any("merchant_identity" in row.get("signals",[]) for row in evidence)
            has_policy=any("merchant_policies" in row.get("signals",[]) for row in evidence)
            has_shop_reviews=any(row.get("kind")=="website" for row in reviews)
            has_product_reviews=any(row.get("kind")=="product" for row in reviews)
            can_discover=(not homepage and not identified and not hint and not private_intake and allow_unconfirmed_discovery
                           and not active_scans)
            actions=[]
            if not has_identity: actions.append("identity")
            if not has_policy: actions.append("policies")
            if not has_shop_reviews: actions.append("complaints")
            if can_discover: actions.extend(("product_identity","reviews","alternatives"))
            elif identified and ordinary and not private_intake and allow_unconfirmed_discovery:
                if not has_product_reviews: actions.append("reviews")
                if not listings: actions.append("alternatives")
            # Planning is unnecessary if only one possible action exists.
            if sources.ai_configured(settings) and len(actions)>1 and any(a not in ("identity","policies") for a in actions):
                plan_attempted=True
                try:
                    clues=["Target page read" if page_read else "Target page unavailable",
                           "Published shop reviews found" if has_shop_reviews else "No verified shop reviews",
                           "Published merchant identity found" if has_identity else "No merchant identity evidence",
                           "Buyer policies found" if has_policy else "No verified buyer policies",
                           "Product identified" if identified else "Original product not confirmed",
                           "Independent product reviews found" if has_product_reviews else "No verified product reviews",
                           "Alternative listings found" if listings else "No verified alternative listings"]
                    opts={"settings":settings,"clues":clues,"allowed_actions":actions,"diagnostics":plan_diagnostics}
                    if ai_usage is not None: opts["usage"]=ai_usage
                    ai_focus=sources.research_actions(research.hostname(url),identified if not (identified or {}).get("no_external_product_research") else None,**opts)
                except Exception as exc:
                    plan_diagnostics.append(_ai_failure(exc))
            # Validate even a local planner result before dispatch; never call
            # a URL or query suggested by a model.
            if not isinstance(ai_focus,list) or len(ai_focus)>2 or any(not isinstance(a,str) or a not in actions for a in ai_focus):
                ai_focus=None
            elif len(set(ai_focus))!=len(ai_focus):
                ai_focus=None
            if can_discover:
                try:
                    lead=next((row for row in evidence if row.get("source")=="Unverified product listing lead"),None)
                    index_title=(lead.get("facts",[""])[0].removeprefix("Search index title: ") if lead and lead.get("facts") else None)
                    more, candidate, candidate_possible, candidate_listings=research.discover_unconfirmed(
                        url,blocked,settings,region=requested_region if requested_region=="AUTO" else region,
                        index_title=index_title,focus=tuple(a for a in (ai_focus or []) if a in ("product_identity","reviews","alternatives")),existing=evidence)
                    evidence.extend(more)
                    possible.extend(candidate_possible)
                    listings.extend(candidate_listings)
                    if candidate: actions_done.append("product_identity")
                except Exception:
                    gaps.append("Independent product candidate research could not be completed.")
            elif identified and ordinary and not private_intake and allow_unconfirmed_discovery:
                product_focus=next((a for a in (ai_focus or []) if a in ("reviews","alternatives")),None)
                if product_focus:
                    try:
                        more,new_reviews,new_offers,new_possible,new_listings=research.followup_identified(
                            url,identified,blocked,settings,region=region,focus=(product_focus,),existing=evidence)
                        if more or new_reviews or new_offers or new_possible or new_listings: actions_done.append(product_focus)
                        for current,extra in ((evidence,more),(reviews,new_reviews),(offers,new_offers),(possible,new_possible),(listings,new_listings)):
                            seen={row.get("url") for row in current}
                            for row in extra:
                                if row.get("url") not in seen:
                                    current.append(row)
                                    seen.add(row.get("url"))
                    except Exception:
                        gaps.append("The additional product research could not be completed.")
            report_phase("business")
            # Mandatory identity research cannot be replaced with complaints
            # just because the AI returned another focus.
            independent_identity=any(set(row.get("signals",[])) & {"registry_domain_match","merchant_domain_corroborated"} for row in evidence)
            focus=[] if independent_identity else ["identity"]
            if not has_policy: focus.append("policies")
            negative_shop_review=any(row.get("kind")=="website" and isinstance(row.get("rating"),(int,float))
                                     and row["rating"]<3 and row.get("count",0)>=10 for row in reviews)
            if "complaints" in (ai_focus or []) or negative_shop_review or (not focus and not has_shop_reviews):
                focus.append("complaints")
            if focus:
                try:
                    evidence.extend(merchant.collect(url,blocked,settings,focus,allow_own=page_read and bool(listing_url),existing=evidence,actions_done=actions_done))
                except Exception:
                    gaps.append("Merchant identity and policy research could not be completed.")
    elif not matched:
        # Preserve the existing privacy-safe, unverified-reference fallback
        # for tokenised/private-looking pages; never open additional leads.
        try:
            refs = search(url, blocked, settings=settings) if region=="NZ" else search(url,blocked,settings=settings,region=region)
            refs = [r for r in refs if not any(research.hostname(r["url"])==g or research.hostname(r["url"]).endswith("."+g) for g in research.GENERIC)
                    and "retailer listing reference" not in r.get("source","")]
            evidence[0:0] = refs
            if search_configured and not refs:
                gaps.append("Independent search returned no usable references.")
        except Exception:
            gaps.append("Independent search could not be checked.")
    # Domain-only public community context can still be useful when an ordinary-looking
    # product page is refused. Never include the path or private/sensitive details.
    confirmed_or_public = homepage or ordinary or (not identified and not SENSITIVE.search(url))
    if not matched and safe and not private_intake and not hint and confirmed_or_public and not SENSITIVE.search(research.hostname(url)) and searx.enabled(settings):
        try:
            discussions=research.collect_discussions(url, blocked, settings)
            evidence.extend(discussions)
            if not discussions: gaps.append("No relevant public community discussions could be read.")
        except Exception:
            gaps.append("Public community discussions could not be checked.")
    if not matched and safe: report_phase("business")
    if (settings or {}).get("archive_context") is True and not matched and safe and not private_intake and not hint and confirmed_or_public and not SENSITIVE.search(research.hostname(url)):
        try:
            domain=domain_context.approved_domain(url,blocked)
            if domain and (reserve_security is None or reserve_security("archive_context")):
                history=domain_context.archive_observation(domain)
                evidence.extend(history)
                if not history: gaps.append("The public archive returned no usable homepage observation.")
            elif domain:
                gaps.append("The public archive daily lookup allowance was used.")
        except Exception:
            gaps.append("The public archive could not be checked.")
    # Consumer regulator news is a dated, contextual finding, not a current
    # threat or a reason to penalise a shop for a corrected historic practice.
    if not matched and safe and not private_intake and not hint and confirmed_or_public and searx.enabled(settings):
        from . import public_advisories
        try:
            evidence.extend(public_advisories.collect(url,blocked,settings,region))
        except Exception:
            pass
    # One directly linked, exact marketplace storefront may provide a useful
    # independent buying-channel comparison. Never infer from a name match
    # or a refused retailer, and never pool feedback with website ratings.
    if not matched and safe and page_read and not private_intake and not hint and confirmed_or_public and searx.enabled(settings):
        evidence.extend(research.marketplace_feedback(evidence,research.hostname(url),blocked))
    # Optional official business registration lookup. Only one directly
    # published, exactly attributed NZBN is eligible; no guessing or name search.
    nzbns={n for row in evidence
           if row.get("source") in {"Retailer website","Merchant website disclosure"}
           and research.hostname(row.get("url",""))==research.hostname(url)
           for n in (row["_registry_claims"].get("ids",{}).get("nzbn",[])
                     if "_registry_claims" in row else row.get("merchant_nzbns",[]))
           if isinstance(n,str) and re.fullmatch(r"\d{13}",n)}
    registration_gaps=[]
    registration_rows=[]
    registry_key=provider_setting("NZBN_API_KEY",settings)
    if not matched and safe and registry_key:
        if len(nzbns)==1:
            try:
                from . import nzbn
                registry=nzbn.lookup(next(iter(nzbns)),research.hostname(url),registry_key, **({"reserve_security": reserve_security} if reserve_security is not None else {}))
                if registry:
                    evidence.append(registry)
                    registration_rows.append(registry)
                    if "registry_domain_match" in registry.get("signals",[]):
                        gaps=[gap for gap in gaps if gap!=SCOPE]
                        gaps.append("An official register record matches the domain; trading reliability is still not guaranteed.")
                else:
                    registration_gaps.append("The reported NZBN could not be confirmed by the official register.")
            except SecurityAllowance:
                registration_gaps.append("Official business register: ShopSleuth allowance used; no request was sent.")
            except Exception:
                registration_gaps.append("The official business register was unavailable.")
        elif len(nzbns)>1:
            registration_gaps.append("Multiple business registration numbers were published; the exact operator needs verification.")
        else:
            registration_gaps.append("No exactly attributed public NZBN was found for a register check.")
    # Registry identity is independent of the shopper's selected shopping market.
    # Only exact public own-site claims collected during direct reads are used.
    from . import business_registry
    registry_enabled = bool(registry_key or business_registry.enabled_registers(settings))
    if not matched and safe:
        if not registry_enabled:
            gaps.append("Business register checks are not enabled.")
        registry_rows, registry_gaps=business_registry.collect(evidence,settings,reserve_security)
        evidence.extend(registry_rows)
        registration_rows.extend(row for row in registry_rows if not row.pop("_reference_only",False))
        registration_gaps.extend(registry_gaps)
        gaps.extend(registration_gaps)
        if any("registry_record_found" in row.get("signals",[]) for row in registry_rows):
            gaps=[gap for gap in gaps if gap!=SCOPE]
            gaps.append("Business register records were found, but they do not establish ownership of this shop website.")
    else:
        for row in evidence:
            row.pop("_registry_claims",None)
    # Product recall searches may use only a freshly captured, ordinary public
    # listing's identifiers. No shopper hints or sensitive categories are sent.
    if not matched and safe and ordinary and identified:
        try:
            from . import recalls
            evidence.extend(recalls.lookup(identified,blocked,settings=settings,region=region))
        except Exception:
            gaps.append("Product recall information could not be checked.")
    if not matched and ordinary and not private_intake and not hint and listings:
        evidence.extend(research.compare_seller_reviews(listings,url,blocked,settings))
    # Provider responses can echo their credentials. Strip them before
    # forwarding any evidence to a separately configured AI provider.
    evidence = redact_credentials([{k:v for k,v in row.items() if k not in {"merchant_nzbns","_registry_claims","_marketplace_links","_merchant_links","_linked_disclosure_read","_linked_disclosure_attempts"}} for row in evidence], settings)
    for index, item in enumerate(evidence, 1):
        item.update(id=f"E{index}", checked=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    shopping = redact_credentials(research.assessment(evidence, identified, reviews, offers, possible, listings, region, region_source=region_source), settings)
    shopping["mode"]="merchant" if homepage and not identified and not hint else "product"
    shopping["product"]["applicable"]=shopping["mode"]=="product"
    shopping["price_applicable"]=shopping["mode"]=="product" and bool(identified)
    if candidate and not identified and not hint:
        candidate_rows=[row for row in evidence if row.get("source")=="Unverified product discovery lead"]
        if candidate_rows:
            shopping["product"]["lead"]={**redact_credentials(candidate,settings),"evidence_ids":[row["id"] for row in candidate_rows]}
            shopping["product"]["detail"]="A possible product was identified from a public description, but the original listing could not be verified."
            if requested_region=="AUTO" and candidate.get("market_hint") in regions.REGIONS and candidate["market_hint"] not in ("AUTO","WORLD"):
                shopping["candidate_market_hint"]=candidate["market_hint"]
                shopping["region"]=candidate["market_hint"]
                shopping["region_name"]=regions.REGIONS[candidate["market_hint"]]
                shopping["region_source"]="candidate_domain"
    elif not identified and not hint:
        lead = next((row for row in evidence if row.get("source")=="Unverified product listing lead"),None)
        if lead:
            shopping["product"]["detail"]="An indexed listing title was found, but the original product page could not be confirmed."
            shopping["product"]["lead"]={"title":lead["facts"][0].removeprefix("Search index title: "), "evidence_ids":[lead["id"]]}
    if hint:
        shopping["product"]["hint"]=redact_credentials(hint,settings)
        shopping["product"]["detail"]="The product details were supplied by the shopper; the original listing could not be verified."
    merchant_details=merchant.assessment(evidence)
    merchant_details["coverage"]["independent_sources"]=shopping["website"]["sources"]
    merchant_details["coverage"]["registry_verified"]=any("registry_domain_match" in row.get("signals",[]) for row in evidence)
    merchant_details["registration"]={"evidence_ids":[row["id"] for row in evidence if "registry_record_found" in row.get("signals",[]) or "registry_domain_match" in row.get("signals",[])],
        "status":"not_enabled" if not registry_enabled else "not_checked" if matched or not safe else
        "found" if any(set(row.get("signals",[])).intersection({"registry_record_found","registry_domain_match"}) for row in evidence) else
        "unavailable" if any("unavailable" in gap.lower() for gap in registration_gaps) else
        "limited" if any("allowance" in gap.lower() for gap in registration_gaps) else
        "conflicting" if any("conflicting published business details" in gap.lower() or "multiple business registration numbers" in gap.lower() for gap in registration_gaps) else
        "unconfirmed" if registration_rows else
        "no_match" if any("matching record" in gap.lower() or "could not be confirmed" in gap.lower() for gap in registration_gaps) else "no_eligible_details"}
    shopping["coverage"]["registry_identity_verified"]=merchant_details["coverage"]["registry_verified"]
    registration_concern=any("registry_registration_concern" in row.get("signals",[]) for row in evidence)
    if registration_concern:
        shopping["warnings"].append("The matching business record reports a possible concern with the company status. Confirm the record belongs to this shop before paying.")
    recall_signals={signal for row in evidence for signal in row.get("signals",[]) if "recall" in signal}
    shopping["coverage"]["recall_check"]=bool(recall_signals.intersection({"recall_lookup_completed","verified_product_recall","possible_product_recall"}))
    if recall_signals.intersection({"verified_product_recall","possible_product_recall"}):
        shopping["warnings"].append("An official product recall notice may apply. Check its exact batch, model and jurisdiction before buying or using the product.")
    shopping["merchant"]=merchant_details
    from . import public_advisories
    shopping["consumer_help"]=public_advisories.consumer_help(region)
    domain_context.corporate_comparison(evidence,merchant_details)
    shopping["trust"]=trust.assessment(evidence,merchant_details,shopping["website"])
    shopping["coverage"].update(merchant_identity=merchant_details["identity"]["status"]=="reported",
                                merchant_policies=merchant_details["policies"]["status"]=="reported",
                                independent_merchant_sources=shopping["website"]["sources"])
    if merchant_details["identity"]["status"]=="conflicting":
        shopping["warnings"].append("Published organization names conflict. Verify the actual operator before paying.")
    if shopping["product"].get("listing",{}):
        listing_context=shopping["product"]["listing"].get("listing_context",{})
        if listing_context.get("marketplace"):
            shopping["warnings"].append("This listing identifies a marketplace seller; check its own terms and delivery.")
    shopping["advice"]=trust.next_step(shopping,{signal for row in evidence for signal in row.get("signals",[])})
    if matched:
        summary = "The submitted URL matched a threat intelligence source."
    elif concern:
        summary = "An active scanner reported a possible security concern. Check the shop independently before paying."
    elif recall_signals.intersection({"verified_product_recall","possible_product_recall"}):
        summary="An official product recall notice may apply. Verify the exact product details before buying or using it."
    elif evidence:
        summary = ("We could not open the shop page, and did not find enough independent information to rate it."
                   if not page_read else "We found some information, but not enough to rate this shop.")
        if shopping["trust"]["identity"]["status"]=="corroborated":
            summary="The business behind this website is supported by independent records. Check customer reviews and the terms of your purchase."
        elif merchant_details["identity"]["status"]=="reported":
            summary="A source reports a relationship with the shop, but the operator and its reliability are not independently confirmed."
        elif merchant_details["history"]["status"]=="reported":
            summary="A directly read source provides historical operating or ownership information; the current operator remains unconfirmed."
        if shopping["website"]["score"] is not None and shopping["trust"]["identity"]["status"]!="corroborated":
            summary = "Published customer reviews describe shopping experience, not whether a business or link is legitimate."
    else:
        summary = "No evidence was collected. This does not establish that the retailer is safe or unsafe."
    if not matched and not concern and not recall_signals.intersection({"verified_product_recall","possible_product_recall"}) and not registration_concern and shopping["mode"]=="product" and not identified and (listings or possible or candidate):
        # Do not let prices or product descriptions from a different retailer
        # become the original listing's facts, even in an AI-assisted report.
        summary=("We could not verify the original product or price. We found a possible match at another retailer, but cannot confirm it is identical or cheaper."
                 if listings else "We could not verify the original product or price. Check the exact product and seller before paying.")
    decision_ids=[row["id"] for row in evidence if any(flag in row.get("signals",[]) for flag in
        ("verified_threat","active_scan_concern","recent_domain","redirected_host","unencrypted_page","merchant_identity_conflict","verified_product_recall","possible_product_recall","registry_registration_concern"))]
    conflict=merchant_details["identity"]["status"]=="conflicting"
    if matched:
        decision={"label":"Avoid this link","confidence":"High","detail":"A configured safety source reported this exact link."}
    elif concern or conflict or registration_concern or decision_ids or trust.review_concern(shopping):
        decision={"label":"Check carefully","confidence":"Moderate" if concern or conflict or registration_concern else "Low",
                  "detail":("Published customer reviews suggest checking published complaints and buyer protection. This is not evidence that a business is a scam."
                            if not (concern or conflict or registration_concern or decision_ids) else
                            "There are concerns or conflicting signals. Check the actual seller and buyer protection before paying.")}
    elif any("merchant_directory_match" in row.get("signals",[]) for row in evidence) or shopping["trust"]["identity"]["status"]=="corroborated" or (merchant_details["identity"]["status"]=="reported" and (merchant_details["identity"]["names"] or merchant_details["coverage"]["registry_verified"])) or merchant_details["history"]["status"]=="reported" or shopping["website"]["sources"] or shopping["product"]["sources"]:
        decision={"label":"Some useful evidence","confidence":"Moderate" if shopping["website"]["confidence"]=="Moderate" else "Low",
                  "detail":"Published information helps you investigate further but does not establish a safe purchase."}
    else:
        decision={"label":"More verification needed","confidence":"Low",
                  "detail":"We did not find enough verified information for a useful trust assessment."}
    if merchant_details["history"]["status"]=="reported" and merchant_details["identity"]["status"]!="reported" and not matched:
        decision["detail"]+=" Historical operating/ownership information was found; the current operator is still unconfirmed."
    review_ids=[row["id"] for row in evidence if any(f.startswith("Published rating ") for f in row.get("facts",[]))]
    if merchant_details["coverage"]["registry_verified"]:
        decision_ids.extend(row["id"] for row in evidence if "registry_domain_match" in row.get("signals",[]))
    decision_ids.extend(row["id"] for row in evidence if "merchant_directory_match" in row.get("signals",[]))
    decision["evidence_ids"]=list(dict.fromkeys(decision_ids+merchant_details["identity"]["evidence_ids"]+merchant_details["policies"]["evidence_ids"]+merchant_details["history"]["evidence_ids"]+review_ids))
    from . import comparison_media
    if not matched and not private_intake and not hint:
        origin_image={"url":listing_url,"_image_url":identified["_image_url"]} if ordinary and identified and listing_url and identified.get("_image_url") else None
        similar=comparison_media.attach(shopping["listings"], blocked, settings,original=origin_image)
        for row in evidence:
            if similar and row.get("url") in similar:
                row["facts"].append("A local comparison found visually similar public product images. This is a lead, not proof of identical products, authenticity or a counterfeit.")
    else:
        for row in shopping["listings"]: row.pop("_image_url",None)
    grade_base = grades.assess(shopping,evidence)
    from . import findings
    research_summary=redact_credentials(findings.summary(shopping,evidence,grade_base),settings)
    ai_diagnostics=[]
    ai_options={"settings":settings}
    if not matched and sources.ai_configured(settings): report_phase("ai")
    if sources.ai_configured(settings):
        ai_options["grade_context"]={**grade_base, "scope":shopping["mode"], "allowed":grades.allowed_fields(grade_base)}
        ai_options["diagnostics"]=ai_diagnostics
        if ai_usage is not None: ai_options["usage"]=ai_usage
    if plan_attempted:
        ai_options["budget_fraction"]=0.75
    terminal_plan_errors={"auth","rate_limit","account_limit","timeout","network","provider_unavailable","routing_unavailable","refused","configuration"}
    plan_failure=next((reason for reason in plan_diagnostics if reason in terminal_plan_errors),None)
    # Do not immediately call a provider again after authentication, quota,
    # transport or refusal prevented planning. Deterministic research still
    # completes. Malformed output and preflight budget refusals are not
    # transport failures, so the existing bounded summary path may proceed.
    try:
        if plan_failure:
            commentary=None
            ai_diagnostics.append(plan_failure)
        else:
            commentary = None if matched else redact_credentials(synthesis(evidence,**ai_options),settings)
    except Exception as exc:
        commentary = None
        ai_diagnostics.append(_ai_failure(exc))
        gaps.append("AI-assisted explanation is unavailable.")
    ai_status="available" if commentary else ("skipped" if matched else "unavailable" if sources.ai_configured(settings) else "not_configured")
    ai_reason=ai_diagnostics[0] if ai_status=="unavailable" and ai_diagnostics else None
    if record_fetch and ai_status in ("available", "unavailable"):
        record_fetch("ai", "success" if ai_status=="available" else ai_reason or "unavailable")
    if ai_status=="unavailable":
        reason_labels={"budget":"The estimated request exceeds the configured cost limit.",
                       "output_limit":"The model used its completion-token allowance before returning a full answer.",
                       "empty_response":"The model did not return a visible explanation.",
                       "invalid_response":"The model returned an invalid or uncited explanation.",
                       "configuration":"The configured AI model or pricing is incomplete.",
                       "refused":"The model did not complete this request.",
                       "provider_unavailable":"The AI provider could not complete the request.",
                       "routing_unavailable":"No AI route meeting the selected model, supported response controls and price limit was available.",
                       "auth":"The AI provider rejected access.",
                       "rate_limit":"The AI provider reported a request limit.",
                       "account_limit":"The AI provider reported an account allowance problem.",
                       "timeout":"The AI provider did not respond within the time limit.",
                       "network":"The AI provider connection could not complete.",
                       "no_evidence":"There was no evidence to summarize."}
        gaps.append("AI explanation not completed: "+reason_labels.get(ai_reason,"The configured AI did not return a usable response.")+" Evidence ratings remain independent.")
    report_phase("report")
    grade = grades.refine(grade_base,commentary)
    from . import buying_guidance
    buying=buying_guidance.assess(shopping,evidence,grade)
    return {
        "recommendation": "Avoid" if matched else "Caution" if concern or registration_concern or recall_signals.intersection({"verified_product_recall","possible_product_recall"}) else "Insufficient information",
        "confidence": "High" if matched else shopping["website"]["confidence"],
        "summary": summary,"research_summary":research_summary,
        "decision":decision,"buying_guidance":buying,"reputation_grades":grade,"warning_breakdown":grades.breakdown(shopping,evidence),"ai_explanation": commentary, "ai_status":ai_status,"ai_reason":ai_reason,"research_plan_status":"available" if ai_focus else "unavailable" if plan_attempted else "skipped" if matched else "not_needed" if sources.ai_configured(settings) else "not_configured",
        "research_actions_executed":sorted(set(a for a in actions_done if a in ("identity","policies","complaints","product_identity","reviews","alternatives"))), "shopping": shopping,
        "evidence": evidence, "limitations": gaps, "checked_at": int(time.time()),
    }
