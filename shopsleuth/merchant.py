"""Bounded merchant identity/policy research from directly read public sources."""
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
import re
from urllib.parse import urlsplit
from bs4 import BeautifulSoup
from . import research, renderers, searx
from .fetch import fetch, normalise

IDENTITY = re.compile(r"\b(?:operated by|owned by|operator of|owns and operates|owns and runs|portfolio of|subsidiary of|trading as|part of|retail (?:businesses|brands|websites))\b",re.I)
MARKETPLACE = re.compile(r"\b(?:marketplace|third.party (?:retailers?|sellers?))\b",re.I)
POLICY = re.compile(r"\b(?:refunds?|returns? policy|return(?:ing)? (?:a |an |your |the )?(?:product|item|purchase)|warranty|guarantee|buyer protection|dispute escalation|change of mind)\b",re.I)
NZBN = re.compile(r"\b(?:NZBN|New Zealand Business Number)\s*[:#-]?\s*(\d{13})(?!\d)",re.I)
# Do not retain contact details, raw page text or arbitrary hidden fields.
CONTACT = re.compile(r"(?:[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|(?:\+?\d[ .()-]?){8,}\d|https?://\S+)",re.I)
QUERIES = {
    "identity": "company owner operator business registration marketplace returns about",
    "policies": "marketplace seller returns refund buyer protection policy",
    "complaints": "customer complaints consumer protection warnings trading",
}

def _context(tag):
    # Limit retained source text to short actual visible paragraphs / list items.
    for p in tag.find_parents(("p","li"),limit=1):
        if not p.find_parent(("script","style","noscript","svg","footer","nav")):
            return " ".join(p.stripped_strings)
    return ""

def _safe_text(value):
    value=CONTACT.sub("[contact omitted]",value)
    value=" ".join(value.split())
    return value[:240] if len(value)>=25 else ""

def _domain_link(tag,domain):
    try:
        url=tag.get("href","")
        return (urlsplit(url).scheme in ("http","https") and not urlsplit(url).username
                and research.hostname(url)==domain and research.safe_public_url(url))
    except (TypeError,ValueError):
        return False

def inspect(soup,domain,own):
    names=set()
    numbers=set()
    facts=[]
    signals=set()
    for row in research.records(soup):
        if not research.types(row)&{"Organization","LocalBusiness","Store","OnlineStore","Corporation"}:
            continue
        target=row.get("url")
        try:
            if not isinstance(target,str) or not research.safe_public_url(target) or research.hostname(target)!=domain:
                continue
        except (TypeError,ValueError):
            continue
        name=research.clean(row.get("legalName") or row.get("name"),80)
        if name:
            names.add(name)
    if len(names)==1:
        facts.append("Page publishes merchant organization name: "+next(iter(names))+".")
        signals.add("merchant_identity")
    elif len(names)>1:
        facts.append("Page publishes multiple organization names for this domain; operator needs confirmation.")
        signals.add("merchant_identity_conflict")
    # A third party's link in a substantive paragraph establishes the subject,
    # not that the publisher is independent or the assertion is true.
    paras=[]
    if own:
        paras=[" ".join(x.stripped_strings) for x in soup.find_all(("p","li"),limit=200)
               if not x.find_parent(("script","style","noscript","svg","footer","nav"))]
    else:
        paras=[_context(a) for a in soup.find_all("a",href=True,limit=600) if _domain_link(a,domain)]
    for value in paras:
        if not value or len(value)>1000:
            continue
        numbers.update(NZBN.findall(value))
        value=_safe_text(value)
        if not value:
            continue
        if "merchant_identity" not in signals and IDENTITY.search(value):
            facts.append("Published relationship claim: "+value)
            signals.add("merchant_identity")
        if "merchant_marketplace" not in signals and MARKETPLACE.search(value):
            facts.append("Published marketplace/seller information: "+value)
            signals.add("merchant_marketplace")
        if "merchant_policies" not in signals and POLICY.search(value):
            facts.append("Published buyer-protection or returns information: "+value)
            signals.add("merchant_policies")
    return facts,sorted(signals),sorted(names),sorted(numbers)

def candidate_rows(rows,domain,blocked,allow_own):
    found=[]; seen=set(); hosts={}
    for row in rows[:30]:
        try:
            url=normalise(row.get("url"),blocked)
            host=research.hostname(url)
        except (TypeError,ValueError):
            continue
        if (not research.safe_public_url(url) or url in seen or host in research.GENERIC
                or any(host.endswith("."+g) for g in research.GENERIC) or hosts.get(host,0)>=2):
            continue
        own=host==domain or host.endswith("."+domain) or domain.endswith("."+host)
        if own and not allow_own:
            continue
        path=urlsplit(url).path
        # Do not re-open submitted homepage or catalogue listings here.
        if own and not re.search(r"(?:about|returns?|guarantee|terms|warranty|marketplace|contact|refund)",path,re.I):
            continue
        hay=str(row.get("title",""))[:160]+" "+str(row.get("snippet",""))[:220]
        if not own and not re.search(r"(?<![a-z0-9.-])"+re.escape(domain)+r"(?![a-z0-9.-])",hay,re.I):
            continue
        seen.add(url)
        hosts[host]=hosts.get(host,0)+1
        found.append((url,own))
        if len(found)>=4:
            break
    return found

def _read(url,own,domain,blocked):
    try:
        final,data=fetch(url,blocked,read_seconds=3)
        if not research.safe_public_url(final) or research.hostname(final)!=research.hostname(url):
            return None
        soup=BeautifulSoup(data,"html.parser")
        if renderers.is_challenge(soup):
            return None
        facts,signals,names,numbers=inspect(soup,domain,own)
    except Exception:
        return None
    if not facts and numbers:
        facts=["A business registration number is published on the page; it has not yet been independently confirmed."]
    if not facts:
        return None
    return {"source":"Merchant website disclosure" if own else "External merchant disclosure",
            "url":final,"facts":facts+["Published claims, not independent confirmation of ownership or reliability."],
            "signals":signals,"merchant_names":names,"merchant_nzbns":numbers}

def collect(url,blocked,settings,focus,allow_own):
    # Only the configured SearXNG transport. Never increase paid Brave calls.
    if not searx.enabled(settings) or not research.safe_public_url(url):
        return []
    domain=research.hostname(url)
    chosen=[name for name in focus if name in QUERIES][:2]
    batches=[]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures=[pool.submit(research.query_links,'"'+domain+'" '+QUERIES[name],blocked,settings) for name in chosen]
        for task in futures:
            try:
                batches.append(task.result())
            except Exception:
                pass
        rows=[row for group in zip_longest(*batches) for row in group if row is not None]
        leads=candidate_rows(rows,domain,blocked,allow_own)
        reads=[pool.submit(_read,link,own,domain,blocked) for link,own in leads]
        return [result for task in reads if (result:=task.result())]

def assessment(evidence):
    identity=[]; marketplace=[]; policies=[]; names=set(); conflict=False; read=set(); external=set()
    for row in evidence:
        signals=set(row.get("signals",[]))
        ident=row.get("id")
        if not ident or not signals.intersection({"merchant_identity","merchant_identity_conflict","merchant_marketplace","merchant_policies","registry_domain_match"}):
            continue
        host=research.hostname(row.get("url",""))
        read.add(host)
        if row.get("source")=="External merchant disclosure":
            external.add(host)
        if signals.intersection({"merchant_identity","merchant_identity_conflict","registry_domain_match"}):
            identity.append(ident)
            names.update(row.get("merchant_names",[]))
            conflict |= "merchant_identity_conflict" in signals
        if "merchant_marketplace" in signals:
            marketplace.append(ident)
        if "merchant_policies" in signals:
            policies.append(ident)
    conflict |= len({research.norm(n) for n in names})>1
    return {"identity":{"status":"conflicting" if conflict else ("reported" if identity else "unknown"),"names":sorted(names),"evidence_ids":identity},
            "marketplace":{"status":"reported" if marketplace else "unknown","evidence_ids":marketplace},
            "policies":{"status":"reported" if policies else "unknown","evidence_ids":policies},
            "coverage":{"read_sources":len(read),"independent_sources":0,"external_sources":len(external),"registry_verified":False}}
