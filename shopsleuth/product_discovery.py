"""Bounded candidate discovery when the submitted product page cannot be verified.

No candidate becomes the original product. The query contains only a conservative
public catalogue description, never the raw URL, private context, or a search
provider's generated instruction. No new paid provider or cross-account cache.
"""
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from . import research, regions, searx, renderers
from .classification import ORDINARY, SENSITIVE
from .redaction import redact_credentials

# A separate discovery allowlist merely decides whether a public catalogue
# description is appropriate to search. It never makes community data eligible.
PRODUCT_NOUNS = re.compile(r"\b(?:"+"|".join(ORDINARY.values())+
    r"|security camera|plug in camera|desk lamp|light bulb|headphones|earbuds|smartphone|mobile phone|bluetooth speaker|router|network switch)\b",re.I)
EXTRA_PRIVATE = re.compile(r"\b(?:access code|one time|personalised|personalized|custom name|spy camera|hidden camera|covert camera)\b",re.I)
TOKEN = re.compile(r"[a-z0-9]{1,26}",re.I)
COLORS = frozenset(("black","white","silver","gray","grey","red","blue","green","pink",
                    "gold","purple","charcoal","beige","brown","cream","yellow","orange","navy"))
PACK_WORDS = {"one":1,"two":2,"three":3,"four":4,"five":5,"six":6,"seven":7,"eight":8,"nine":9,"ten":10}
PACK_VALUE = r"(?:[1-9][0-9]?|" + "|".join(PACK_WORDS) + ")"
PACK_AFTER = re.compile(r"\b("+PACK_VALUE+r")\s*(?:packs?|pk|pieces?|pcs)\b",re.I)
PACK_BEFORE = re.compile(r"\b(?:pack|set)\s+of\s+("+PACK_VALUE+r")\b",re.I)
SINGLE = re.compile(r"\b(?:single[- ]pack|single unit|one unit)\b",re.I)
VARIANT_NOISE = {"pack","packs","pk","piece","pieces","pcs","of","set","single","unit","units"}
NAME_NOISE = {"a","the","and","for","with","by","new","official","security","wireless","buy",
              "price","online","reviews","review"}
WHOLESALE = re.compile(r"\b(?:wholesale|MOQ|minimum order|bulk quantity|trade only)\b",re.I)
DISCOVERY_ACTIONS = {"product_identity","reviews","alternatives"}
MAX_DISCOVERY_QUERIES = 2
MAX_DISCOVERY_READS = 3
MAX_DISCOVERY_ROWS = 5


def _words(text):
    return re.findall(r"[a-z0-9]+", text.casefold())


def _pack_value(value):
    return int(value) if value.isdigit() else PACK_WORDS[value.casefold()]


def variant_signature(name, variants=None):
    """Only explicit colour or pack terms; uncertainty stays uncertainty."""
    variants = variants or {}
    text = " ".join(str(x) for x in (name,variants.get("color",""),variants.get("size","")))
    normalized=" ".join(_words(text))
    colors={("grey" if t=="gray" else t) for t in _words(normalized) if t in COLORS}
    packs={_pack_value(v) for pattern in (PACK_AFTER,PACK_BEFORE) for v in pattern.findall(normalized)}
    if SINGLE.search(normalized):
        packs.add(1)
    return colors,packs


def _variant_fit(expected, actual):
    """0 conflict, 1 missing/ambiguous, 2 all explicitly requested fields match."""
    quality=2
    for wanted, found in zip(expected,actual):
        if not wanted:
            continue
        if found and not wanted.intersection(found):
            return 0
        if len(wanted)!=1 or len(found)!=1 or wanted!=found:
            quality=1
    return quality


def _core(words):
    return [w for w in words if w not in COLORS and w not in NAME_NOISE and
            w not in VARIANT_NOISE and w not in PACK_WORDS and not w.isdigit()]


def _public_description(value, settings):
    if not isinstance(value,str) or len(value)>140 or re.search(r"[^A-Za-z0-9 +&()\[\]'.-]",value):
        return None
    # Only title/slug characters; no email/address, private label, path or
    # credential-like high entropy token. Search terms are local, not generated.
    value=" ".join(value.replace("["," ").replace("]"," ").split())
    words=_words(value)
    phrase=" ".join(words)
    if (not 3<=len(words)<=16 or sum(w.isalpha() and len(w)>=3 for w in words)<3
            or len(_core(words))<3 or not PRODUCT_NOUNS.search(phrase)
            or SENSITIVE.search(phrase) or EXTRA_PRIVATE.search(phrase)
            or research.PRIVATE.search(phrase) or searx.PRIVATE_WORDS.intersection(words)
            or any(not TOKEN.fullmatch(w) or w.isdigit() and len(w)>4 or
                   len(w)>=18 and sum(c.isdigit() for c in w)>=3 for w in words)
            or redact_credentials(value,settings)!=value):
        return None
    return value


def _catalogue_route(url):
    parts=urlsplit(url)
    path=parts.path.rstrip("/").split("/")
    # Ordinary product routes only. No arbitrary free-form path, query, or SKU
    # sent from a URL. The final opaque catalogue identifier is discarded.
    if len(path)==3 and path[1].casefold() in searx.PRODUCT_PARENTS | {"p"}:
        return path[-1]
    if len(path)==4 and path[1].casefold()=="p" and re.fullmatch(r"[A-Za-z]?[0-9]{4,12}[.]html",path[-1]):
        return path[-2]
    if len(path)==4 and path[1].casefold() in searx.PRODUCT_PARENTS and re.fullmatch(r"[A-Za-z0-9]{4,18}",path[-2]):
        return path[-1]
    return None


def _candidate(url,blocked,settings,index_title):
    try:
        if not research.safe_public_url(url) or urlsplit(url).scheme!="https":
            return None
        url=research.normalise(url,blocked)
        if redact_credentials(url,settings)!=url or SENSITIVE.search(url):
            return None
        slug=_catalogue_route(url)
    except (ValueError,TypeError,AttributeError):
        return None
    if not slug:
        return None
    # Case-insensitive catalogue URL, dashed public description. Do not turn
    # an arbitrary/free-form route or opaque id into an external query.
    title=None
    if len(slug)<=140 and re.fullmatch(r"(?:[a-z0-9+]{1,26}-){2,14}[a-z0-9+]{1,26}",slug,re.I):
        title=_public_description(slug.replace("-"," "),settings)
    indexed=None
    if isinstance(index_title,str):
        # The caller passes only an exact index result for this original URL.
        # Strip a conventional site-title suffix; never use it as free text.
        indexed=_public_description(re.split(r"\s+\|\s+",index_title,maxsplit=1)[0],settings)
    if title and indexed:
        expected=set(_core(_words(title)))
        if expected <= set(_words(indexed)) and _variant_fit(variant_signature(title),variant_signature(indexed))==2:
            return {"title":indexed,"basis":"search_index",
                    "market_hint":regions.DOMAIN_MARKETS.get(research.hostname(url).split(".")[-1],"")}
    if title:
        return {"title":title,"basis":"public_url_slug",
                "market_hint":regions.DOMAIN_MARKETS.get(research.hostname(url).split(".")[-1],"")}
    # An exact public index title may rescue a numeric product route, but not
    # an unsafe or sensitive-looking slug.
    if indexed and re.fullmatch(r"[a-z]?[0-9]{4,12}(?:[.]html)?",slug,re.I):
        return {"title":indexed,"basis":"search_index",
                "market_hint":regions.DOMAIN_MARKETS.get(research.hostname(url).split(".")[-1],"")}
    return None


def _fit(candidate, title, variants=None, context=""):
    if not isinstance(title,str):
        return "unrelated"
    expected=list(dict.fromkeys(_core(_words(candidate))))
    words=set(_words(title+" "+context))
    hits=set(expected)&words
    # A short common word alone is not a model match. Partial related
    # references must independently mention >=3 core terms.
    if len(hits)<min(3,len(expected)) or len(hits)*4 < len(expected)*3:
        return "unrelated"
    fit=_variant_fit(variant_signature(candidate),variant_signature(title,variants))
    if fit==0:
        return "conflict"
    if fit==2 and set(expected)<=set(_words(title+" "+context)):
        return "candidate"
    return "related"


def _focus(focus):
    return tuple(x for x in focus if isinstance(x,str) and x in DISCOVERY_ACTIONS) if isinstance(focus,(list,tuple)) else ()


def _queries(candidate, region, focus):
    # Two predefined queries, independent of model-supplied text. A country
    # suffix of the submitted domain is only a search market hint, not stock,
    # delivery, a user's location or proof of seller country.
    title=candidate["title"]
    market=candidate.get("market_hint") if region=="AUTO" else region if region!="WORLD" else ""
    place=regions.REGIONS.get(market,"") if market else ""
    first=title+(" "+place if place else "")+" price"
    # For markets with a distinctive shopping-domain suffix, make the local
    # query genuinely local. Keep the second query global so local .com sites
    # and worldwide sellers are still discoverable. This is a search hint,
    # never a conclusion that a seller is located there.
    suffix=next((suffix for suffix,code in regions.DOMAIN_MARKETS.items() if code==market),"")
    if suffix and market not in ("US","CN"):
        first+=" site:."+suffix
    # Always preserve one worldwide product/variant query. A selected focus
    # only selects its fixed suffix, not new terms or additional requests.
    purpose=next(iter(_focus(focus)),"product_identity")
    second=title+{"product_identity":" manufacturer specifications",
                  "reviews":" independent reviews",
                  "alternatives":" price availability"}[purpose]
    return list(dict.fromkeys((first,second)))[:MAX_DISCOVERY_QUERIES]


def _independent_blocked(url,blocked):
    host=research.hostname(url)
    return tuple(dict.fromkeys((*blocked,host,research.publisher(host))))


def _select(rows,title,domain,blocked,settings,market,focus,excluded=()):
    ranked=[]
    for row in rows[:40]:
        if not isinstance(row,dict) or redact_credentials(row,settings)!=row:
            continue
        raw=row.get("url")
        try:
            if not isinstance(raw,str) or not research.safe_public_url(raw) or SENSITIVE.search(raw):
                continue
            url=research.normalise(raw,blocked)
            host=research.hostname(url)
            if (urlsplit(url).scheme!="https" or research.deceptive_host(host,domain) or
                    research.publisher(host) in excluded or
                    research.publisher(host)==research.publisher(domain) or
                    any(host==g or host.endswith("."+g) for g in research.GENERIC)):
                continue
        except (ValueError,TypeError,AttributeError):
            continue
        label=row.get("title","")
        snippet=row.get("snippet","")
        if not isinstance(label,str) or not isinstance(snippet,str):
            continue
        label=label[:160]
        snippet=snippet[:220]
        if SENSITIVE.search(label) or EXTRA_PRIVATE.search(label) or research.PRIVATE.search(label):
            continue
        fit=_fit(title,label,context=snippet)
        if fit not in ("candidate","related"):
            continue
        label=research.clean(label,160) or host
        score=(6 if fit=="candidate" else 1)+(2 if market and regions.DOMAIN_MARKETS.get(host.split(".")[-1])==market else 0)
        if "product_identity" in focus and re.search(r"\b(?:manual|specifications|manufacturer)\b",label,re.I):
            score+=2
        if "reviews" in focus and re.search(r"\breviews?\b",label,re.I):
            score+=2
        if "alternatives" in focus and re.search(r"\b(?:buy|shop|price|pack)\b",label,re.I):
            score+=1
        if WHOLESALE.search(label+" "+snippet):
            score-=4
        ranked.append((score,{"url":url,"title":label,"snippet":snippet,"fit":fit}))
    seen=set()
    selected=[]
    for _,row in sorted(ranked,key=lambda item:-item[0]):
        site=research.publisher(research.hostname(row["url"]))
        if site in seen:
            continue
        seen.add(site)
        selected.append(row)
        if len(selected)>=MAX_DISCOVERY_ROWS:
            break
    return selected


def _read(row,title,blocked,settings):
    """One independent read only; block every redirect into the target family."""
    url=row["url"]
    try:
        final,data=research.fetch(url,blocked,read_seconds=3)
        final=research.normalise(final,blocked)
        if (research.hostname(final)!=research.hostname(url) or
                not research.safe_public_url(final) or redact_credentials(final,settings)!=final):
            return None
        soup=BeautifulSoup(data,"html.parser")
        if renderers.is_challenge(soup):
            return None
        found=research.product(soup,final)
        if found:
            if redact_credentials(found,settings)!=found or SENSITIVE.search(found["name"]):
                return None
            name=" ".join((found.get("brand",""),found["name"]))
            fit=_fit(title,name,found["variants"])
            if fit=="conflict":
                return {"conflict":True}
            if fit=="candidate" and all(len(values)<=1 for values in variant_signature(name,found["variants"])) and not WHOLESALE.search(row["title"]+" "+row["snippet"]):
                return {"product":found,"url":final,"fit":fit}
            if fit in ("candidate","related"):
                return {"url":final,"fit":"related"}
            return None
        # Manufacturer documentation or a review may not carry Product
        # schema. A directly read title/heading can be a related reference,
        # never a verified listing or producer/ownership claim.
        headings=soup.find_all("h1",limit=2)
        label=(soup.title.get_text(" ",strip=True)[:160] if soup.title else "")
        if len(headings)==1:
            label+=" "+headings[0].get_text(" ",strip=True)[:160]
        if SENSITIVE.search(label) or redact_credentials(label,settings)!=label:
            return None
        fit=_fit(title,label)
        if fit=="conflict":
            return {"conflict":True}
        if fit in ("candidate","related"):
            return {"url":final,"fit":"related"}
    except Exception:
        return None
    return None


def _listing(found,url,region):
    record=research.listing_record({},found,url,region)
    record.update(name=found["name"],mpn=found.get("mpn",""),gtin=found.get("gtin",""),
                  variants=found.get("variants",{}),candidate=True,listed_saving=None,
                  note="Independently read listed item; the original product and price are unconfirmed. Not a confirmed identical or cheaper offer. Check seller, shipping and checkout total.")
    if not record["seller_country"]:
        market,source=regions.resolve("AUTO",found,url)
        if source=="currency_domain" and market!="WORLD":
            record.update(listing_market=regions.REGIONS[market],listing_market_source=source,region=regions.group(region,market))
            record["note"]+=" Listing market estimated from matching currency and country domain; seller country and delivery remain unconfirmed."
    _,packs=variant_signature(found["name"],found.get("variants",{}))
    if len(packs)==1:
        record["pack_count"]=next(iter(packs))
    return record


def discover_unconfirmed(url,blocked,settings,*,region="WORLD",index_title=None,focus=(),existing=()):
    """Return (evidence, lead, possible, candidate_listings), never original product.

    Only the configured SearXNG transport; no shared cache, paid Brave call,
    alternate renderer or visit to the submitted/refused publisher.
    """
    if not searx.enabled(settings):
        return [],None,[],[]
    candidate=_candidate(url,blocked,settings,index_title)
    if not candidate:
        return [],None,[],[]
    title=candidate["title"]
    basis=candidate["basis"]
    evidence=[{"source":"Unverified product discovery lead","url":url,
               "facts":[("Search index title: " if basis=="search_index" else "Public URL product description: ")+title,
                        "The original listing could not be confirmed. No original price, rating or exact match is inferred."]}]
    deny=_independent_blocked(url,blocked)
    market=candidate.get("market_hint") if region=="AUTO" else region if region!="WORLD" else ""
    focus=_focus(focus)
    possible=[]
    listings=[]
    seen_publishers=set()
    for item in existing if isinstance(existing,(tuple,list)) else ():
        try:
            existing_url=item.get("url")
            if isinstance(existing_url,str) and research.safe_public_url(existing_url):
                seen_publishers.add(research.publisher(research.hostname(existing_url)))
        except (ValueError,TypeError,AttributeError):
            continue
    with ThreadPoolExecutor(max_workers=3) as pool:
        batches=[]
        jobs=[pool.submit(research.query_links,q,deny,settings) for q in _queries(candidate,region,focus)]
        for job in jobs:
            try:
                batches.extend(job.result()[:20])
            except Exception:
                continue
        selected=_select(batches,title,research.hostname(url),deny,settings,market,focus,seen_publishers)
        checks={row["url"]:pool.submit(_read,row,title,deny,settings)
                for row in selected[:MAX_DISCOVERY_READS]}
        for row in selected:
            link=row["url"]
            check=checks[link].result() if link in checks else None
            # Explicit variant conflicts are excluded rather than promoted as
            # possible price alternatives; a shared model code does not win.
            if check and check.get("conflict"):
                continue
            if check and check.get("product"):
                found=check["product"]
                listing=_listing(found,check["url"],(market or "WORLD") if region=="AUTO" else region)
                listings.append(listing)
                facts=["Independently read candidate listing: "+found["name"],
                       "Its product name and requested colour/pack wording agree with the unverified description. Original product identity remains unconfirmed."]
                if found.get("mpn"):
                    facts.append("Candidate's listed MPN: "+found["mpn"])
                if found.get("gtin"):
                    facts.append("Candidate's listed GTIN: "+found["gtin"])
                if listing["currency"] and listing["price"]:
                    facts.append("Candidate's listed price: "+listing["currency"]+" "+listing["price"]+". Not compared with the original price.")
                evidence.append({"source":"Independent product candidate","url":check["url"],"facts":facts})
            else:
                verified=bool(check and check.get("url"))
                reason=("A related page was directly read, but the exact model, variant or pack could not be confirmed."
                        if verified else "A relevant search reference was found; the page and its product/price were not verified.")
                reference={"url":check["url"] if verified else link,
                    "retailer":research.hostname(link),"title":row["title"],"region":"unknown",
                    "seller_country":"","reason":reason,"reference_checked":verified}
                domain_hint=regions.DOMAIN_MARKETS.get(research.hostname(link).split(".")[-1])
                if domain_hint and market and domain_hint==market:
                    reference.update(listing_market=regions.REGIONS[market],listing_market_source="domain_only")
                possible.append(reference)
                evidence.append({"source":"Independent product reference","url":check["url"] if verified else link,
                                 "facts":[row["title"],reason,"Not a verified identical, cheaper or original product listing."]})
    return evidence,candidate,possible,listings


def followup_identified(url,p,blocked,settings,*,region="WORLD",focus=(),existing=()):
    """A single fixed-query followup for a confirmed product, max two reads.

    Caller decides that fresh direct ordinary evidence and an unfilled need
    justify the request. Never use this function with hints/slugs or a cache.
    """
    focus=_focus(focus)
    action=next((x for x in focus if x in {"reviews","alternatives"}),None)
    if (not action or not p or p.get("hint_only") or not searx.enabled(settings)
            or not research.safe_public_url(url) or not research.product_queries(p)
            or redact_credentials(p,settings)!=p or SENSITIVE.search(p["name"])):
        return [],[],[],[],[]
    deny=_independent_blocked(url,blocked)
    existing_publishers=set()
    for row in existing:
        try:
            link=row.get("url","")
            if research.safe_public_url(link):
                existing_publishers.add(research.publisher(research.hostname(link)))
        except (ValueError,TypeError,AttributeError):
            continue
    query=research.regional_queries(p,region)[0]+(" independent product reviews" if action=="reviews" else " retailer price in stock")
    try:
        rows=research.query_links(query,deny,settings)
        filtered=[]
        for row in rows[:20]:
            try:
                link=row.get("url","")
                if (not research.safe_public_url(link) or SENSITIVE.search(link) or
                    research.publisher(research.hostname(link)) in existing_publishers):
                    continue
                filtered.append(row)
            except (ValueError,TypeError,AttributeError):
                continue
        candidates=research._relevant(filtered,"product",p,research.hostname(url),deny)
    except Exception:
        return [],[],[],[],[]
    # All prior evidence publishers (including unverified search leads) are
    # excluded; no second read to a source or original retailer.
    candidates=[row for row in candidates if research.publisher(research.hostname(row["url"])) not in existing_publishers
                and redact_credentials(row,settings)==row]
    if action=="reviews":
        candidates.sort(key=lambda row:not bool(re.search(r"\breviews?\b",row["title"],re.I)))
    else:
        candidates.sort(key=lambda row:bool(re.search(r"\breviews?\b",row["title"],re.I)))
    evidence=[]; reviews=[]; offers=[]; possible=[]; listings=[]
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs=[(row,pool.submit(research._verify,row,p,research.hostname(url),deny,"product")) for row in candidates[:2]]
        for row,task in jobs:
            try:
                check=task.result()
            except Exception:
                check=None
            facts=[row["title"] or research.hostname(row["url"])]
            if check and check.get("match")=="exact":
                verified=check["product"]
                if check.get("rating") is not None:
                    vote,review_facts=research.published_review(check)
                    reviews.append(vote)
                    facts.extend(review_facts)
                facts.append("Matching product identifiers on the page.")
                listing=research.listing_record(p,verified,check["url"],region)
                if WHOLESALE.search(row["title"]+" "+row["snippet"]):
                    for key in ("shipping_rate","listed_delivery_total","delivery_comparison","delivery_saving","return_days"):listing.pop(key,None)
                    listing["listed_saving"]=None
                    listing["note"]="Possible trade or wholesale listing; not a verified retail price comparison."
                    facts.append("Possible wholesale listing; not a comparable retail price.")
                else:
                    facts.extend(research.delivery_facts(listing))
                    offer=research.comparable_offer(p,verified,check["url"])
                    if offer:
                        offers.append(offer)
                        facts.append("Listed "+offer["currency"]+" "+offer["price"]+"; checkout total not verified.")
                listings.append(listing)
            else:
                reason=("Possible shared model. Not an identical product or verified cheaper offer." if check else
                        "Search reference only. The exact listing and price were not verified.")
                country=check["product"].get("seller_country","") if check else ""
                possible.append({"url":row["url"],"retailer":research.hostname(row["url"]),
                     "reason":reason,"region":regions.group(region,country),"seller_country":regions.REGIONS.get(country,"")})
                facts.append(reason)
            evidence.append({"source":"Product research","url":row["url"],"facts":facts})
    return evidence,reviews,offers,possible,listings
