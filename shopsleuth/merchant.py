"""Bounded merchant identity/policy research from directly read public sources."""
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
import re
from urllib.parse import urlsplit, urljoin
from bs4 import BeautifulSoup
from . import business_registry, research, renderers, searx
from .fetch import fetch, normalise

IDENTITY = re.compile(r"\b(?:operated by|owned by|operator of|owns and operates|owns and runs|portfolio of|subsidiary of|trading as)\b",re.I)
HISTORY = re.compile(r"\b(?:acquired|acquisition|relaunched|took over|began operating|begin operating|began trading)\b",re.I)
MARKETPLACE = re.compile(r"\b(?:marketplace|third.party (?:retailers?|sellers?))\b",re.I)
POLICY = re.compile(r"\b(?:refunds?|returns? policy|return(?:ing)? (?:a |an |your |the )?(?:product|item|purchase)|warranty|guarantee|buyer protection|dispute escalation|change of mind)\b",re.I)
NZBN = re.compile(r"\b(?:NZBN|New Zealand Business Number)\s*[:#-]?\s*(\d{13})(?!\d)",re.I)
# Do not retain contact details, raw page text or arbitrary hidden fields.
CONTACT = re.compile(r"(?:[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|(?:\+?\d[ .()-]?){8,}\d|https?://\S+)",re.I)
QUERIES = {
    "identity": "company owner operator business registration marketplace returns about",
    "policies": "marketplace seller returns policy",
    "complaints": "customer complaints consumer protection",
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

def inspect(soup,domain,own,*,page_url=None):
    names=set()
    numbers=set()
    facts=[]
    signals=set()
    exact=re.compile(r"(?<![A-Za-z0-9.-])(?:www\.)?"+re.escape(domain)+r"(?![A-Za-z0-9.-])",re.I)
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
    if not own and names:
        # A third party may describe the merchant, but cannot publish the
        # merchant's own declared legal name. Treat this as an attributed claim.
        facts.append("Third-party organization name claim: "+", ".join(sorted(names))+".")
        signals.add("merchant_identity")
        names.clear()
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
        # Product copy ("part of a range", "includes a warranty") is not
        # merchant identity or a shop-wide policy. On individual listings
        # accept only the exactly attributed structured organization above.
        path=urlsplit(page_url).path if page_url else "/"
        disclosure=path in ("", "/") or bool(re.search(r"(?:^|/)(?:about|contact|terms|returns?|refunds?|warranty|marketplace|company)(?:[-_./]|$)",path,re.I))
        paras=[" ".join(x.stripped_strings) for x in soup.find_all(("p","li"),limit=200) if disclosure
               if not x.find_parent(("script","style","noscript","svg","footer","nav"))]
    else:
        paras=[_context(a) for a in soup.find_all("a",href=True,limit=600) if _domain_link(a,domain)]
        # Some legitimate publisher pages spell out the exact merchant domain
        # instead of linking it. Require the literal complete domain in the
        # same substantive visible paragraph; name similarity alone is not enough.
        paras.extend(t for x in soup.find_all(("p","li"),limit=150)
                     if not x.find_parent(("script","style","noscript","svg","footer","nav"))
                     and exact.search(t:=" ".join(x.stripped_strings)))
    for value in paras:
        if not value or len(value)>1000:
            continue
        numbers.update(NZBN.findall(value))
        value=_safe_text(value)
        if not value:
            continue
        if HISTORY.search(value):
            if "merchant_history" not in signals:
                facts.append("Published historical relationship claim (current operator not established): "+value)
                signals.add("merchant_history")
            # Historical ownership/relaunch prose cannot establish today's
            # marketplace, returns terms, identity or operating company.
            continue
        own_relationship = bool(exact.search(value) or re.search(
            r"\b(?:this|our|the) (?:website|site|shop|store|business|company) (?:is |was )?(?:operated|owned|run|trading)\b",value,re.I))
        if "merchant_identity" not in signals and IDENTITY.search(value) and (not own or own_relationship):
            facts.append("Published relationship claim: "+value)
            signals.add("merchant_identity")
        if "merchant_marketplace" not in signals and MARKETPLACE.search(value):
            facts.append("Published marketplace/seller information: "+value)
            signals.add("merchant_marketplace")
        own_policy = bool(re.search(r"(?:^|/)(?:terms|returns?|refunds?|warranty|marketplace)(?:[-_./]|$)",path,re.I) or
                          re.search(r"\b(?:return(?:s)? policy|refund policy|buyer protection|change of mind)\b",value,re.I)) if own else False
        if "merchant_policies" not in signals and POLICY.search(value) and (not own or own_policy):
            facts.append("Published buyer-protection or returns information: "+value)
            signals.add("merchant_policies")
    return facts,sorted(signals),sorted(names),sorted(numbers)

# An indexed own-site About excerpt can guide discovery of an operator's
# public website. It does not establish ownership. No model-hosted URLs.
HOST_TOKEN=r"(?<![A-Za-z0-9@./-])((?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})\.)+[A-Za-z]{2,16})(?![A-Za-z0-9./-])"
REL_AFTER=re.compile(HOST_TOKEN+r"\s+(?:acquired|owns|operates|purchased|took over)\b",re.I)
REL_BEFORE=re.compile(r"\b(?:owned by|operated by|acquired by|subsidiary of|part of)\s+"+HOST_TOKEN,re.I)


def operator_hypothesis(rows,domain,blocked):
    candidates=set()
    for row in rows[:30]:
        try:
            url=normalise(row.get("url"),blocked)
        except (TypeError,ValueError):
            continue
        # Only a result attributed to the submitted site itself, on an
        # explicit About/terms page, can supply an operator-domain hypothesis.
        if research.hostname(url)!=domain or not research.safe_public_url(url) or not re.search(r"(?:/about(?:[-/]|$)|/terms(?:[-/]|$)|/company(?:[-/]|$))",urlsplit(url).path,re.I):
            continue
        snippet=str(row.get("snippet",""))[:220]
        for pattern in (REL_AFTER,REL_BEFORE):
            for match in pattern.finditer(snippet):
                host=match.group(1).lower().removeprefix("www.")
                try:
                    normalise("https://"+host+"/",blocked)
                except (TypeError,ValueError):
                    continue
                if host!=domain and not host.endswith("."+domain) and not domain.endswith("."+host) and not any(host==g or host.endswith("."+g) for g in research.GENERIC):
                    candidates.add(host)
    return next(iter(candidates)) if len(candidates)==1 else None


def candidate_rows(rows,domain,blocked,allow_own,operator=None):
    found=[]; seen=set(); hosts={}
    for row in rows[:30]:
        try:
            url=normalise(row.get("url"),blocked)
            host=research.hostname(url)
        except (TypeError,ValueError):
            continue
        if (not research.safe_public_url(url) or url in seen or host in research.GENERIC
                or any(host.endswith("."+g) for g in research.GENERIC) or research.deceptive_host(host,domain)
                or hosts.get(research.publisher(host),0)>=2):
            continue
        own=host==domain or host.endswith("."+domain)
        if own and not allow_own:
            continue
        path=urlsplit(url).path
        # Do not re-open submitted homepage or catalogue listings here.
        if own and not re.search(r"(?:about|returns?|guarantee|terms|warranty|marketplace|contact|refund)",path,re.I):
            continue
        hay=str(row.get("title",""))[:160]+" "+str(row.get("snippet",""))[:220]
        related=operator and host==operator
        corporate_path=path in ("","/") or bool(re.fullmatch(r"/[a-z]{2}/?",path,re.I)) or bool(re.search(r"(?:about|corporate|company|terms|guarantee|marketplace)",path,re.I))
        if not own and not (related and corporate_path) and not re.search(r"(?<![a-z0-9.-])"+re.escape(domain)+r"(?![a-z0-9.-])",hay,re.I):
            continue
        seen.add(url)
        publisher=research.publisher(host)
        hosts[publisher]=hosts.get(publisher,0)+1
        found.append((url,own))
        if len(found)>=4:
            break
    return found

def _read(url,own,domain,blocked,*,follow=False):
    try:
        final,data=fetch(url,blocked,read_seconds=3)
        if not research.safe_public_url(final) or research.hostname(final)!=research.hostname(url):
            return None
        soup=BeautifulSoup(data,"html.parser")
        if renderers.is_challenge(soup):
            return None
        facts,signals,names,numbers=inspect(soup,domain,own,page_url=final)
        registry_claims=business_registry.claims(soup,final) if own and research.hostname(final)==domain else {}
        if facts and "merchant_history" in signals:
            date=soup.find("meta",property="article:published_time")
            stamp=date.get("content","") if date else ""
            if isinstance(stamp,str) and re.match(r"^\d{4}-\d{2}-\d{2}(?:T|$)",stamp):
                facts.append("Publisher publication date: "+stamp[:10]+". Historical reports may no longer be current.")
        # One discovered same-host corporate link, never a guessed path or
        # model-produced URL. Caller reserves its read in the global limit.
        if follow and not facts:
            for a in soup.find_all("a",href=True,limit=800):
                label=" ".join(a.stripped_strings).casefold()
                if not re.fullmatch(r"about(?: us| the company| [a-z0-9 &.'-]{2,35})?",label):
                    continue
                try:
                    next_url=normalise(urljoin(final,a["href"]),blocked)
                except (TypeError,ValueError):
                    continue
                if (next_url!=final and research.safe_public_url(next_url) and
                        research.hostname(next_url)==research.hostname(final) and research.hostname(next_url)!=domain):
                    return _read(next_url,False,domain,blocked)
    except Exception:
        return None
    if not facts and (numbers or registry_claims.get("ids") or registry_claims.get("names")):
        facts=["A business registration number is published on the page; it has not yet been independently confirmed."]
    if not facts:
        return None
    return {"source":"Merchant website disclosure" if own else "External merchant disclosure",
            "url":final,"facts":facts+["Published claims, not independent confirmation of ownership or reliability."],
            "signals":signals,"merchant_names":names,"merchant_nzbns":numbers,"_registry_claims":registry_claims}

def collect(url,blocked,settings,focus,allow_own):
    # Only the configured SearXNG transport. Never increase paid Brave calls.
    if not searx.enabled(settings) or not research.safe_public_url(url):
        return []
    domain=research.hostname(url)
    chosen=[name for name in focus if name in QUERIES][:2]
    # Two initial searches, optionally one operator-specific follow-up.
    batches=[]
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures=[pool.submit(research.query_links,'"'+domain+'" '+QUERIES[name],blocked,settings) for name in chosen]
        for task in futures:
            try:
                batches.append(task.result())
            except Exception:
                pass
        if not batches and chosen:
            raise ValueError("Merchant search unavailable.")
        rows=[row for group in zip_longest(*batches) for row in group if row is not None]
        operator=operator_hypothesis(rows,domain,blocked)
        narrowed=[]
        if operator:
            try:
                # Use the public operator label only in a fixed quoted
                # search; this can find independent historical disclosures too.
                label=operator.split(".")[0]
                narrowed=research.query_links('"'+domain+'" "'+label+'" about',blocked,settings)
            except Exception:
                pass
        # Prioritize a directly discovered corporate source on the operator
        # hypothesis, which still must explicitly associate the original domain.
        operator_rows=[]
        if operator:
            for row in narrowed:
                try:
                    if research.hostname(normalise(row.get("url"),blocked))==operator:
                        operator_rows.append(row)
                except (TypeError,ValueError):
                    continue
        leads=candidate_rows(operator_rows+narrowed+rows,domain,blocked,allow_own,operator)
        special=next((link for link,own in leads if operator and research.hostname(link)==operator and not own),None)
        if special:
            # Up to two ordinary sources plus one operator page and one actual
            # same-host About link: never more than four page reads.
            ordinary=[(link,own) for link,own in leads if link!=special][:2]
            reads=[pool.submit(_read,special,False,domain,blocked,follow=True)]
            reads.extend(pool.submit(_read,link,own,domain,blocked) for link,own in ordinary)
        else:
            reads=[pool.submit(_read,link,own,domain,blocked) for link,own in leads[:4]]
        found=[result for task in reads if (result:=task.result())]
        # Keep at most one distinctly labelled operator hypothesis only if no
        # directly read identity evidence corroborated it. Never score it.
        if operator and not any("merchant_identity" in row.get("signals",[]) for row in found):
            for row in rows:
                if operator_hypothesis([row],domain,blocked)==operator:
                    found.append({"source":"Unverified merchant identity lead","url":row["url"],
                                  "facts":["A search index suggests a possible relationship with "+operator+". The underlying page was not verified."],
                                  "signals":[]})
                    break
        return found


def assessment(evidence):
    identity=[]; marketplace=[]; policies=[]; history=[]; names=set(); conflict=False; read=set(); external=set()
    for row in evidence:
        signals=set(row.get("signals",[]))
        ident=row.get("id")
        if not ident or not signals.intersection({"merchant_identity","merchant_identity_conflict","merchant_marketplace","merchant_policies","registry_domain_match","merchant_history"}):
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
        if "merchant_history" in signals:
            history.append(ident)
    conflict |= len({research.norm(n) for n in names})>1
    return {"identity":{"status":"conflicting" if conflict else ("reported" if identity else "unknown"),"names":sorted(names),"evidence_ids":identity},
            "marketplace":{"status":"reported" if marketplace else "unknown","evidence_ids":marketplace},
            "policies":{"status":"reported" if policies else "unknown","evidence_ids":policies},
            "history":{"status":"reported" if history else "unknown","evidence_ids":history},
            "coverage":{"read_sources":len(read),"independent_sources":0,"external_sources":len(external),"registry_verified":False}}
