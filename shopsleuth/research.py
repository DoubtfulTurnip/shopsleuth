"""Bounded, evidence-led shopping research. No model-supplied URLs or scores."""
import json
import re
from .redaction import redact_credentials
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from . import searx, renderers, regions, commerce
from .fetch import fetch, normalise
from .sources import search_links, provider_setting

# A public-looking path is not enough to establish that a product is ordinary.
# This gate excludes obvious private/tokenised paths; cross-account reuse also
# requires the separate fail-closed classifier on the fresh direct page.
PRIVATE = re.compile(r"(?:^|[^a-z])(?:account|auth|callback|checkout|credential|customer|email|invite|login|order|password|private|profile|reset|secret|session|share|token|tracking|verify|invoice|receipt|payment|user|member|person|download)(?:$|[^a-z])",re.I)
SAFE_PATH = re.compile(r"^/[A-Za-z0-9._~/+-]{0,350}$")
TEXT = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .&_/+()\[\]'-]{0,119}")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{1,47}")
GENERIC = {"wikipedia.org","britannica.com","wiktionary.org"}
MAX_LINKS = 5
# Discovery preference only; not an endorsement or evidence that reviews
# are authentic. Other relevant sources remain eligible.
REVIEW_PUBLISHERS = {"trustpilot.com","reviews.io","sitejabber.com",
                     "productreview.com.au","consumer.org.nz","bbb.org"}
# Potentially republished rating samples must not count as independent reviews.
REVIEW_AGGREGATORS = {"ratingfacts.com","webwiki.com","scamadviser.com","scam-detector.com"}
MANUAL_REVIEW_PUBLISHERS = {"trustpilot.com"}


def hostname(url):
    return (urlsplit(url).hostname or "").removeprefix("www.")


def publisher(host):
    # The bundled public suffix list also covers multi-part country suffixes
    # and hosted sites; a locale or www subdomain is not a new publisher.
    from .domain_context import suffix_rules, suffix_length
    icann, private = suffix_rules()
    parts = host.split(".")
    length = max(suffix_length(host, icann | private), 1)
    return ".".join(parts[-(length+1):])


def deceptive_host(host, domain):
    return host.startswith(domain + ".") or ("." + domain + ".") in host


def safe_public_url(url):
    try:
        parts = urlsplit(url)
        return (parts.scheme in ("http","https") and not parts.query and not parts.fragment
                and not parts.username and not parts.password and bool(SAFE_PATH.fullmatch(parts.path or "/"))
                and not PRIVATE.search(parts.path) and not any(len(s)>90 for s in parts.path.split("/"))
                and not re.search(r"[0-9a-f]{24,}", parts.path, re.I))
    except ValueError:
        return False


def clean(value, limit=120):
    if not isinstance(value,str):
        return ""
    value = " ".join(value.split())
    return value if len(value) <= limit and TEXT.fullmatch(value) and not PRIVATE.search(value) else ""


def records(soup):
    """Only bounded top-level schema records, not arbitrary nested entities."""
    for tag in soup.find_all("script",type="application/ld+json",limit=12):
        try:
            data = json.loads(tag.get_text() or "")
        except (ValueError,RecursionError):
            continue
        if isinstance(data,dict):
            data = data.get("@graph",[data])
        if not isinstance(data,list):
            continue
        yield from (row for row in data[:30] if isinstance(row,dict))


def types(row):
    raw = row.get("@type",[])
    raw = raw if isinstance(raw,list) else [raw]
    return {re.sub(r"^https?://schema[.]org/","",x) for x in raw[:8] if isinstance(x,str)}


def rating(row):
    aggregate=row.get("aggregateRating")
    if not isinstance(aggregate,dict):
        return None
    try:
        value=Decimal(str(aggregate["ratingValue"]))
        top=Decimal(str(aggregate.get("bestRating",5)))
        bottom=Decimal(str(aggregate.get("worstRating",1)))
        count=int(aggregate.get("reviewCount",aggregate.get("ratingCount",0)))
        if not all(x.is_finite() for x in (value,top,bottom)) or not 0 <= bottom <= value <= top <= 10 or top<=bottom or not 3 <= count <= 10000000:
            return None
    except (ValueError,KeyError,TypeError,InvalidOperation):
        return None
    # Source's rating scale: normalize using bestRating, not count-weighted
    # pooling, because published votes are not independently audited.
    return {"rating":float(value/top*5),"count":count,"count_kind":"reviews" if "reviewCount" in aggregate else "ratings"}


def offer_geography(offer):
    """Self-reported seller location and shipping destination are different facts."""
    seller=offer.get("seller")
    address=seller.get("address") if isinstance(seller,dict) else None
    code=regions.country_code(address.get("addressCountry")) if isinstance(address,dict) else ""
    destinations=set()
    details=offer.get("shippingDetails",[])
    details=details if isinstance(details,list) else [details]
    for item in details[:8]:
        if not isinstance(item,dict):
            continue
        dest=item.get("shippingDestination",[])
        dest=dest if isinstance(dest,list) else [dest]
        for one in dest[:8]:
            if not isinstance(one,dict):
                continue
            values=one.get("addressCountry",[])
            values=values if isinstance(values,list) else [values]
            destinations.update(filter(None,(regions.country_code(value) for value in values[:32])))
    return {"seller_country":code,"delivery_countries":sorted(destinations)}


def product(soup, url=None, *, selected=None):
    from .investigate import _gtin, _listed_price, _schema_name
    from .listing_identity import select
    row, basis = selected if selected is not None else select(soup,url)
    if not row:
        return None
    name=clean(row.get("name"))
    local_only=False
    if not name:
        # Unicode letters and ordinary typographic punctuation are safe local
        # labels, but retain the original stricter external-search boundary.
        raw=row.get("name")
        name=" ".join(raw.split()) if isinstance(raw,str) else ""
        if not re.fullmatch(r"[^\W_][\w .&_/+()\[\]'\-‐-—’]{0,119}",name) or PRIVATE.search(name):
            return None
        local_only=True
    brand=row.get("brand")
    brand=clean(brand.get("name") if isinstance(brand,dict) else brand,60)
    gtins={_gtin(row.get(key)) for key in ("gtin","gtin14","gtin13","gtin12","gtin8")}
    gtins.discard("")
    gtins={x.zfill(14) for x in gtins}
    mpn=row.get("mpn","")
    mpn=mpn.strip() if isinstance(mpn,str) else ""
    if not IDENTIFIER.fullmatch(mpn) or PRIVATE.search(mpn):
        mpn=""
    original_gtin=next((_gtin(row.get(key)) for key in ("gtin","gtin14","gtin13","gtin12","gtin8") if _gtin(row.get(key))),"")
    p={"name":name,"brand":brand,"mpn":mpn,"gtin":original_gtin if len(gtins)==1 else "",
       "variants":{key:clean(row.get(key),60) for key in ("color","size","material","model") if clean(row.get(key),60)}}
    p["identity_basis"]=basis
    if local_only:
        p["no_external_product_research"]=True
    sku=row.get("sku","")
    if isinstance(sku,str) and IDENTIFIER.fullmatch(sku) and not PRIVATE.search(sku):
        p["sku"]=sku
    # Schema/Open Graph locale is an estimated listing market, not a
    # user location, stock location, or guarantee of delivery.
    locales=set()
    html=soup.find("html")
    tags=soup.find_all("meta",attrs={"property":"og:locale"},limit=4)
    for locale in [html.get("lang","") if html else "",*(tag.get("content","") for tag in tags)]:
        if isinstance(locale,str) and re.fullmatch(r"[A-Za-z]{2,3}[-_][A-Za-z]{2}",locale):
            code=regions.country_code(locale[-2:])
            if code: locales.add(code)
    if len(locales)==1:
        p["locale_country"]=next(iter(locales))
    elif len(locales)>1:
        p["locale_conflict"]=True
    # Never submit sensitive, potentially personalised or private labels as
    # search terms. Full structured record is considered for this boundary.
    from .classification import SENSITIVE
    try:
        if SENSITIVE.search(json.dumps(row,ensure_ascii=False)):
            p["no_external_product_research"]=True
    except (ValueError,TypeError,RecursionError):
        p["no_external_product_research"]=True
    offers=row.get("offers")
    if isinstance(offers,list):
        offers=offers[0] if len(offers)==1 else None
    if isinstance(offers,dict):
        p.update(offer_geography(offers))
    if (isinstance(offers,dict) and "AggregateOffer" not in types(offers) and not any(k in offers for k in ("eligibleQuantity","priceSpecification","unitCode","unitText"))):
        price = _listed_price(offers.get("priceCurrency"),offers.get("price"))
        if price:
            p.update(currency=price[0],price=price[1],stock=_schema_name(offers.get("availability")),
                     condition=_schema_name(offers.get("itemCondition")))
            p["shipping_rates"]=commerce.shipping_rates(offers,price[0])
            p["return_days_by_country"]={code:days for code in regions.REGIONS if code!="WORLD" and (days:=commerce.published_return_days(offers,code)) is not None}
    r=rating(row)
    if r:
        p["published_rating"]={**r,**review_sample(row.get("review",[]))}
    # Only a positively ordinary unambiguous public listing can supply
    # an optional raster picture. Image links stay private and transient.
    if url:
        from .classification import ordinary_product
        from urllib.parse import urljoin
        if ordinary_product(soup,url,url):
            images=row.get("image",[])
            # GiftGoblin's structured-first OpenGraph image fallback is useful
            # for a selected product, but never accept a generic page image.
            if not images:
                og_type=soup.find("meta",property="og:type")
                og_title=soup.find("meta",property="og:title")
                og_image=soup.find_all("meta",property="og:image",limit=2)
                if (og_type and og_type.get("content","").casefold()=="product" and og_title
                        and norm(og_title.get("content",""))==norm(name) and len(og_image)==1):
                    images=og_image[0].get("content","")
            images=images if isinstance(images,list) else [images]
            for image in images[:4]:
                image=image.get("url") if isinstance(image,dict) else image
                if not isinstance(image,str):
                    continue
                try:
                    candidate=urljoin(url,image)
                    target=urlsplit(candidate)
                    if (target.scheme=="https" and safe_public_url(candidate) and target.hostname and
                            publisher(hostname(candidate))==publisher(hostname(url)) and
                            target.path.lower().endswith((".png",".jpg",".jpeg",".webp"))):
                        p["_image_url"]=candidate
                        break
                except (TypeError,ValueError):
                    continue
    return p


def product_queries(p):
    if not p or p.get("no_external_product_research"):
        return []
    name=p["name"]
    from .classification import SENSITIVE
    from .product_details import TOKEN
    if any(SENSITIVE.search(str(p.get(k,""))) or PRIVATE.search(str(p.get(k,""))) or
           (k!="gtin" and TOKEN.search(str(p.get(k,"")))) for k in ("name","brand","mpn","gtin")):
        return []
    queries=[]
    if p.get("gtin"):
        queries.append(f'"{p["gtin"]}"')
    if p.get("mpn"):
        # Broad model-family provenance research, not a declaration of identity.
        queries.append('"'+p["mpn"]+'" '+ " ".join(name.split()[-2:]))
    if not queries:
        from .product_discovery import _public_description
        if ((p.get("brand") and len(name.split())>=3) or
                (p.get("hint_only") and name and len(name.split())>=2) or
                (p.get("identity_basis") and _public_description(name,None))):
            queries.append('"'+name+'" reviews price')
    return queries[:2]


def regional_queries(p,region):
    base=product_queries(p)
    if region=="WORLD":
        return base
    label=regions.REGIONS[region]
    return [q for query in base for q in (query+" "+label,query)]


def norm(value):
    return re.sub(r"[^a-z0-9]","",value.casefold())


def measurement_signature(name,variants):
    """Explicit comparable variant quantities, without guessing from model codes."""
    groups={
        "volume":{"ml":1,"l":1000},
        "storage":{"gb":1,"tb":1000},
        "length":{"mm":1,"cm":10,"in":Decimal("25.4"),"inch":Decimal("25.4"),"inches":Decimal("25.4")},
        "mass":{"g":1,"kg":1000},
        "battery":{"mah":1},
    }
    # Only measured numbers separated from neighbouring model-code letters.
    text=" ".join([name,*[str(variants.get(key,"")) for key in ("size","model")]])
    result={}
    for raw,unit in re.findall(r"(?<![A-Za-z0-9.])(\d{1,5}(?:\.\d{1,3})?)\s*[- ]?\s*(mah|inches|inch|ml|gb|tb|mm|cm|kg|in|l|g)(?![A-Za-z0-9])",text,re.I):
        unit=unit.lower()
        for family,units in groups.items():
            if unit in units:
                result.setdefault(family,set()).add(Decimal(raw)*units[unit])
                break
    return result


def match(a,b):
    if not a or not b:
        return "unrelated"
    model = bool(a["mpn"] and b["mpn"] and norm(a["mpn"])==norm(b["mpn"]))
    gtin = bool(a["gtin"] and b["gtin"] and a["gtin"].zfill(14)==b["gtin"].zfill(14))
    variant_conflict=any(norm(a["variants"].get(k,""))!=norm(b["variants"].get(k,"")) for k in set(a["variants"])&set(b["variants"]))
    # GTIN or shared model cannot override explicit conflicting or missing
    # colour and pack descriptions in product names / structured variants.
    from .product_discovery import variant_signature
    variant_conflict=variant_conflict or any((one or two) and (one!=two or len(one)!=1)
        for one,two in zip(variant_signature(a["name"],a["variants"]),variant_signature(b["name"],b["variants"])))
    # An explicit measurement or structured variant present on only one
    # listing is not proved by a matching barcode; conservative possible lead.
    measurements_a=measurement_signature(a["name"],a["variants"])
    measurements_b=measurement_signature(b["name"],b["variants"])
    variant_conflict=variant_conflict or measurements_a!=measurements_b
    for key in ("size","material","model"):
        one,two=a["variants"].get(key),b["variants"].get(key)
        if bool(one)!=bool(two):
            variant_conflict=True
    variants_complete=a["variants"]==b["variants"]
    brand_conflict=bool(a["brand"] and b["brand"] and norm(a["brand"])!=norm(b["brand"]))
    code_conflict=bool(a["gtin"] and b["gtin"] and not gtin)
    model_conflict=bool(a["mpn"] and b["mpn"] and not model)
    if not variant_conflict and not brand_conflict and not code_conflict and not model_conflict and (
        gtin or (model and variants_complete and a["brand"] and b["brand"] and norm(a["brand"])==norm(b["brand"]) and norm(a["name"])==norm(b["name"]))
    ):
        return "exact"
    name_match=bool(a["brand"] and b["brand"] and norm(a["brand"])==norm(b["brand"]) and norm(a["name"])==norm(b["name"]))
    from .product_discovery import _public_description
    name_only=(not brand_conflict and not variant_conflict and norm(a["name"])==norm(b["name"])
               and bool(_public_description(a["name"],None)))
    return "possible" if model or gtin or name_match or name_only else "unrelated"


def comparable_offer(a,b,url):
    if (match(a,b)!="exact" or not a.get("currency") or a["currency"]!=b.get("currency")
            or not a.get("price") or not b.get("price") or b.get("stock")!="InStock"
            or a.get("condition")!="NewCondition" or b.get("condition")!="NewCondition"):
        return None
    saving=Decimal(a["price"])-Decimal(b["price"])
    if saving.quantize(Decimal("0.01"))<=0:
        return None
    return {"url":url,"retailer":hostname(url),"currency":b["currency"],"price":b["price"],
            "saving":format(saving,".2f"),"note":"Listed item price only. Verify shipping, seller, stock and checkout total."}


def listing_record(original,other,url,region):
    country=other.get("seller_country","")
    offer=comparable_offer(original,other,url)
    return {**({"_image_url":other["_image_url"]} if other.get("_image_url") else {}),"name":other.get("name",""),"url":url,"retailer":hostname(url),"region":regions.group(region,country),
            "seller_country":regions.REGIONS.get(country,""),"delivery_listed":region in other.get("delivery_countries",[]),
            "currency":other.get("currency"),"price":other.get("price"),
            "stock":other.get("stock"),"condition":other.get("condition"),
            "listed_saving":offer["saving"] if offer else None,
            **(commerce.compare_delivery(original,other,region) if match(original,other)=="exact" else {}),
            **({"return_days":other["return_days_by_country"][region]} if region in other.get("return_days_by_country",{}) else {}),
            "note":"Listed item price only. Verify seller, shipping, stock and checkout total."}


def query_links(query,blocked,settings):
    if searx.enabled(settings):
        rows=searx._lookup(searx.endpoint(settings),query,language="en")
        return [{"url":row.get("url"),"title":searx._text(row.get("title"),160),
                 "snippet":searx._text(row.get("content"),220)} for row in rows[:20] if isinstance(row,dict)]
    return [{"url":link,"title":BeautifulSoup(title,"html.parser").get_text(" ",strip=True)[:160],"snippet":""}
            for link,title in search_links(query,blocked,settings=settings,country="ALL")]


def _relevant(rows,scope,p,domain,blocked):
    result=[]; seen=set()
    for row in rows[:30]:
        try:
            url=normalise(row["url"],blocked)
        except (ValueError,KeyError,TypeError):
            continue
        host=hostname(url)
        if (not safe_public_url(url) or deceptive_host(host, domain) or publisher(host) == publisher(domain)
                or host in GENERIC or any(host.endswith("."+g) for g in GENERIC)):
            continue
        title=row.get("title","")[:160]; snippet=row.get("snippet","")[:220]
        hay=title+" "+snippet
        if scope=="domain":
            # Identifies the actual domain, not ambiguous brand-only matches.
            relevant=bool(re.search(r"(?<![a-z0-9.-])"+re.escape(domain)+r"(?![a-z0-9.-])",hay,re.I)
                          or domain in urlsplit(url).path.lower()
                          or (len(domain.split(".")[0]) >= 5 and "review" in hay.casefold()
                              and norm(urlsplit(url).path.rstrip("/").rsplit("/",1)[-1]) == norm(domain.split(".")[0])))
        else:
            ids=[p.get("gtin"),p.get("mpn")]
            id_match=any(x and re.search(r"(?<![a-z0-9])"+re.escape(x)+r"(?![a-z0-9])",hay,re.I) for x in ids)
            title_match=bool((p.get("brand") or p.get("hint_only")) and len(p["name"].split())>=(2 if p.get("hint_only") else 3) and norm(p["name"]) in norm(title))
            relevant=id_match or title_match
        if not relevant:
            continue
        # Specific review pages and exact identifiers outrank vague mentions.
        route = urlsplit(url).path.casefold()
        score = (2 if re.search(r"(?:review|rating|ratings|complaint)", route+" "+title,re.I) else 0)
        score += 3 if scope=="product" and id_match else 0
        score += 1 if domain in route else 0
        score += 4 if scope=="domain" and publisher(host) in REVIEW_PUBLISHERS else 0
        score -= 1 if scope=="domain" and publisher(host) in REVIEW_AGGREGATORS else 0
        result.append((score, {"url":url,"title":title,"snippet":snippet,"identifier_match":bool(id_match) if scope=="product" else False}))
    chosen=[]
    for _, row in sorted(result, key=lambda pair:-pair[0]):
        site=publisher(hostname(row["url"]))
        if site in seen:
            continue
        seen.add(site)
        chosen.append(row)
        if len(chosen)>=MAX_LINKS:
            break
    return chosen


REVIEW_TOPICS = {
    "delivery": re.compile(r"\b(?:delivery|shipping|dispatch|courier|parcel)\b",re.I),
    "refunds": re.compile(r"\b(?:refund|refunds|chargeback|returns?)\b",re.I),
    "customer service": re.compile(r"\b(?:customer service|customer support|no response|no reply|communication)\b",re.I),
    "product description": re.compile(r"\b(?:not as described|not as advertised|wrong item|wrong product|misleading description)\b",re.I),
    "availability": re.compile(r"\b(?:out of stock|not in stock|stock unavailable|in stock)\b",re.I),
    "warranty": re.compile(r"\b(?:warranty|guarantee|repair|replacement)\b",re.I),
}


def review_sample(supplied):
    """Bounded deduplicated sample, not an aggregate or a verified complaint."""
    from datetime import date,timedelta
    import hashlib
    today=date.today()
    rows=supplied if isinstance(supplied,list) else [supplied]
    bodies=set();dates=[];topic_counts={};high_counts={};recent_low={};recent_high={}
    for item in rows[:40]:
        if not isinstance(item,dict) or "Review" not in types(item): continue
        body=item.get("reviewBody")
        if not isinstance(body,str) or not body.strip():continue
        key=hashlib.sha256(" ".join(body[:1200].casefold().split()).encode()).digest()
        if key in bodies:continue
        bodies.add(key)
        observed=None
        stamp=item.get("datePublished")
        try:
            if isinstance(stamp,str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T[^ ]{1,25})?",stamp):
                observed=date.fromisoformat(stamp[:10])
                if date(1995,1,1)<=observed<=today:dates.append(observed)
                else:observed=None
        except ValueError:pass
        raw=item.get("reviewRating",{})
        try:
            stars=Decimal(str(raw["ratingValue"]));top=Decimal(str(raw.get("bestRating",5)))
            if not stars.is_finite() or not top.is_finite() or not 0<=stars<=top<=10 or top<=0:continue
            if stars/top<=Decimal("0.4"): counts,recent=topic_counts,recent_low
            elif stars/top>=Decimal("0.8"): counts,recent=high_counts,recent_high
            else:continue
        except (ValueError,TypeError,KeyError,InvalidOperation):continue
        for name,pattern in REVIEW_TOPICS.items():
            if pattern.search(body[:1200]):
                counts[name]=counts.get(name,0)+1
                if observed and observed>=today-timedelta(days=365):recent[name]=recent.get(name,0)+1
    if not bodies:return {}
    result={"sample_count":len(bodies),"dated_count":len(dates),"recent_count":sum(x>=today-timedelta(days=365) for x in dates)}
    if dates:result.update(oldest_date=min(dates).isoformat(),newest_date=max(dates).isoformat())
    if topic_counts:result.update(topics=[name for name in REVIEW_TOPICS if name in topic_counts],
                                 recurring_topics=[name for name in REVIEW_TOPICS if topic_counts.get(name,0)>=2])
    if high_counts:result["higher_rated_topics"]=[name for name in REVIEW_TOPICS if name in high_counts]
    if high_counts:result["recurring_higher_rated_topics"]=[name for name in REVIEW_TOPICS if high_counts.get(name,0)>=2]
    if recent_low:result["recent_low_rated_topics"]=[name for name in REVIEW_TOPICS if name in recent_low]
    if recent_high:result["recent_higher_rated_topics"]=[name for name in REVIEW_TOPICS if name in recent_high]
    return result


def _merchant_rating(soup,domain):
    candidates={}
    for row in records(soup):
        subject=row.get("itemReviewed",row)
        if not isinstance(subject,dict) or not types(subject)&{"Organization","LocalBusiness","Store","OnlineStore"}:continue
        target=subject.get("url")
        try:
            if not isinstance(target,str) or urlsplit(target).scheme not in ("http","https") or urlsplit(target).username is not None or urlsplit(target).password is not None or hostname(target)!=domain:continue
        except ValueError:continue
        r=rating(row) or rating(subject)
        if not r:continue
        key=(r["rating"],r["count"],r["count_kind"])
        rows=candidates.setdefault(key,[])
        supplied=subject.get("review",row.get("review",[]))
        if isinstance(supplied,dict):supplied=[supplied]
        if isinstance(supplied,list):rows.extend(supplied[:20])
    if len(candidates)!=1:return None
    (value,count,kind),rows=next(iter(candidates.items()))
    return {"rating":value,"count":count,"count_kind":kind,**review_sample(rows)}


def marketplace_feedback(evidence, domain, blocked):
    """One directly attributed Trade Me storefront; not a website review score."""
    links={link for row in evidence if hostname(row.get("url",""))==domain
           for link in row.get("_marketplace_links",[])
           if isinstance(link,str)}
    if len(links)!=1:
        return []
    url=next(iter(links))
    parts=urlsplit(url)
    if (parts.scheme!="https" or hostname(url)!="trademe.co.nz" or not safe_public_url(url)
            or not re.fullmatch(r"/a/marketplace/stores/[A-Za-z0-9_-]{1,80}/?",parts.path)):
        return []
    association=[{"source":"Retailer-linked marketplace storefront","url":url,
                  "facts":["The retailer's own published information links this separate Trade Me storefront. The marketplace feedback percentage could not be directly verified."],
                  "marketplace_linked":True}]
    deny=tuple(dict.fromkeys((*blocked,domain,publisher(domain),*MANUAL_REVIEW_PUBLISHERS)))
    try:
        url=normalise(url,deny)
        final,data=fetch(url,deny,read_seconds=3)
        final=normalise(final,deny)
        if final!=url or not safe_public_url(final):
            return association
        page=BeautifulSoup(data,"html.parser")
        if renderers.is_challenge(page):
            return association
        # Use visible page text only, never JS state, feedback usernames, or
        # numerical reputation point totals as a transaction/review count.
        for tag in page.find_all(("script","style","noscript","svg","template")):
            tag.decompose()
        from .merchant import _visible
        main=page.find("main") or page.find("body")
        if main is None:
            return association
        text=" ".join(part.strip() for part in main.find_all(string=True,limit=5000)
                      if part.strip() and part.parent and _visible(part.parent))
        values={Decimal(m) for m in re.findall(r"\bYou have\s+(\d{1,3}(?:\.\d{1,2})?)%\s+positive feedback\b",text,re.I)}
        if len(values)!=1 or not 0<=next(iter(values))<=100:
            return association
        rate=float(next(iter(values)))
    except (ValueError,TypeError,OSError,InvalidOperation):
        return association
    return [{"source":"Associated marketplace seller feedback","url":final,
             "facts":[f"Trade Me displays {rate:g}% positive feedback for the storefront linked by this retailer. This is marketplace feedback, not a website star rating or an audited review count."],
             "marketplace_feedback":{"provider":"Trade Me","positive_percent":rate}}]


def _verify(row,p,domain,blocked,scope):
    url=row["url"]
    if publisher(hostname(url)) in MANUAL_REVIEW_PUBLISHERS:return None
    try:
        # Independent source redirects may never re-enter the target publisher.
        # Apply this guard before and during fetch, not merely afterwards.
        deny=tuple(dict.fromkeys((*blocked,domain,publisher(domain),*MANUAL_REVIEW_PUBLISHERS)))
        if not safe_public_url(url):
            return None
        url=normalise(url,deny)
        final,data=fetch(url,deny,read_seconds=3)
        final=normalise(final,deny)
        if not safe_public_url(final) or hostname(final)!=hostname(url):
            return None
        soup=BeautifulSoup(data,"html.parser")
        if renderers.is_challenge(soup):
            return None
    except Exception:
        return None
    if scope=="domain":
        r=_merchant_rating(soup,domain)
        if r:
            return {"kind":"website","source_host":hostname(final),"url":final,**r}
        return None
    found=product(soup, final)
    if not found:
        return None
    level=match(p,found)
    if level=="unrelated":
        return None
    value={"kind":"product","source_host":hostname(final),"url":final,"match":level,"product":found}
    if level=="exact" and found.get("published_rating"):
        value.update(found["published_rating"])
    return value


def collect(url,p,blocked,settings,cache=None,region="NZ"):
    """Search real identifiers; cap network calls, and only directly verify public leads."""
    if not (searx.enabled(settings) or provider_setting("BRAVE_SEARCH_API_KEY",settings)) or not safe_public_url(url):
        return [],[],[],[],[]
    domain=hostname(url)
    scopes=[("domain",domain,['"'+domain+'" customer reviews retailer check'])]
    if p and redact_credentials(p,settings)==p and product_queries(p):
        identity = ("gtin:"+p["gtin"].zfill(14) if p.get("gtin") else
                    "model:"+norm(p["brand"])+":"+norm(p["mpn"])+":"+norm(p["name"]) if p.get("brand") else None)
        if identity:
            identity += ":"+json.dumps(p["variants"],sort_keys=True,separators=(",",":"))
        scopes.append(("product",identity,regional_queries(p,region)))
    # Paid Brave stays at one query per investigation, prioritize exact product.
    if not searx.enabled(settings):
        cache=None # Brave standard result-storage terms prohibit reuse.
        scopes=scopes[-1:]
        scopes=[(a,b,c[:1]) for a,b,c in scopes]
    leads=[]
    listing_leads=[]
    cache_keys={}
    available=False
    with ThreadPoolExecutor(max_workers=3) as pool:
        for scope,key,queries in scopes:
            key=f"{region}:{key}" if key else None
            cached=cache.get(scope,key) if cache and key else None
            if cached:
                seen=set()
                filtered=[]
                for row in cached:
                    if not safe_public_url(row.get("url","")):
                        continue
                    host=hostname(row["url"])
                    key_host=publisher(host)
                    if key_host in seen or key_host==publisher(domain) or deceptive_host(host,domain):
                        continue
                    seen.add(key_host)
                    filtered.append(row)
                cached=filtered
            # Sparse merchant leads must not freeze discovery for 60 days.
            refresh_sparse=bool(scope=="domain" and cached and len([row for row in cached if publisher(hostname(row["url"])) not in REVIEW_AGGREGATORS | MANUAL_REVIEW_PUBLISHERS])<2)
            if not cached or refresh_sparse:
                batches=[]
                jobs=[pool.submit(query_links,q,blocked,settings) for q in queries]
                for task in jobs:
                    try:
                        batches.append(task.result())
                        available=True
                    except Exception:
                        pass
                rows=[row for group in zip_longest(*batches) for row in group if row is not None]
                if scope=="domain" and not p and urlsplit(url).path not in ("", "/"):
                    # If the already-permitted domain search happens to return
                    # the exact submitted product page, preserve its indexed
                    # title as a lead only. Do not request the refused page,
                    # send the submitted path as a new query, or claim a match.
                    for row in rows[:30]:
                        try:
                            if normalise(row.get("url"),blocked)!=url:
                                continue
                        except (TypeError,ValueError):
                            continue
                        title=clean(row.get("title"))
                        if title:
                            listing_leads.append({"source":"Unverified product listing lead","url":url,
                                "facts":["Search index title: "+title, "The original listing could not be confirmed. No product rating or price is inferred."]})
                            break
                rows=_relevant(rows,scope,p,domain,blocked)
                if refresh_sparse:
                    seen=set();merged=[]
                    for row in [r for r in cached if publisher(hostname(r["url"])) not in REVIEW_AGGREGATORS | MANUAL_REVIEW_PUBLISHERS]+rows+cached:
                        host=publisher(hostname(row["url"]))
                        if host not in seen:
                            seen.add(host);merged.append(row)
                    rows=merged[:MAX_LINKS]
                    available=True
                if scope=="domain" and not refresh_sparse and searx.enabled(settings) and not any(publisher(hostname(row["url"])) in REVIEW_PUBLISHERS - MANUAL_REVIEW_PUBLISHERS for row in rows):
                    try:
                        targeted=query_links('"'+domain+'" (site:reviews.io/company-reviews/store OR site:sitejabber.com/reviews OR site:productreview.com.au)',blocked,settings)
                        targeted=[row for row in targeted if isinstance(row.get("url"),str) and publisher(hostname(row["url"])) in REVIEW_PUBLISHERS]
                        rows=_relevant(targeted+rows,scope,p,domain,blocked)
                        available=True
                    except Exception:
                        pass
                if cache and key:
                    cache_keys[scope]=key
            else:
                rows=cached
                available=True
            for row in rows:
                leads.append((scope,row))
        if not available:
            raise ValueError("Independent search unavailable.")
        # At most six direct reads, three per evidence family, no renderers,
        # bypass or retries. Prioritize exact identifier results.
        jobs=[]
        for scope in ("product","domain"):
            jobs.extend((row,pool.submit(_verify,row,p,domain,blocked,scope),scope)
                        for s,row in [x for x in leads if x[0]==scope and publisher(hostname(x[1]["url"])) not in MANUAL_REVIEW_PUBLISHERS][:3])
        checks=[]
        for row,task,scope in jobs:
            try:
                result=task.result()
            except Exception:
                continue
            if result:
                checks.append({**result,"_requested_url":row["url"]})
    if cache:
        for scope,key in cache_keys.items():
            verified=[{"url": x["url"]} for x in checks
                      if x["kind"]==("website" if scope=="domain" else "product")
                      and (x["kind"]=="website" or x.get("match") in ("exact","possible"))]
            verified=[row for row in verified if redact_credentials(row,settings)==row]
            if verified:
                cache.put(scope,key,verified)
    evidence=listing_leads; reviews=[]; offers=[]; possible=[]; listings=[]
    # Reserve space for every verified result (at most six), then fill the
    # remaining report slots with unverified references in discovery order.
    verified_keys={(("website" if scope=="domain" else "product"),row["url"])
                   for scope,row in leads
                   if any(x["_requested_url"]==row["url"] and x["kind"]==("website" if scope=="domain" else "product") for x in checks)}
    selected=set(verified_keys)
    for scope,row in leads:
        if len(selected)>=8:break
        selected.add(("website" if scope=="domain" else "product",row["url"]))
    for scope,row in leads:
        if ("website" if scope=="domain" else "product",row["url"]) not in selected:continue
        check=next((x for x in checks if x["_requested_url"]==row["url"] and x["kind"]==("website" if scope=="domain" else "product")),None)
        facts=[row["title"] or hostname(row["url"])]
        if publisher(hostname(row["url"])) in MANUAL_REVIEW_PUBLISHERS:
            facts.append("Manual review reference only; this publisher restricts automated access.")
        if row.get("observed_at"):
            facts.append("Previously verified public reference. The current page was checked again where possible.")
        if check and check.get("rating") is not None:
            vote,review_facts=published_review(check)
            reviews.append(vote)
            facts.extend(review_facts)
        if check and check["kind"]=="product":
            if check["match"]=="exact":
                facts.append("Matching product identifiers on the page.")
                row_listing=listing_record(p,check["product"],check["url"],region)
                # A supplier/wholesale lead is not a single-item retail offer.
                wholesale=bool(re.search(r"\b(?:wholesale|MOQ|minimum order|bulk quantity)\b",row["title"]+" "+row["snippet"],re.I))
                if wholesale:
                    for key in ("shipping_rate","listed_delivery_total","delivery_comparison","delivery_saving","return_days"):row_listing.pop(key,None)
                    row_listing["listed_saving"]=None
                    row_listing["note"]="Possible trade or wholesale listing. Minimum quantity and shipping may differ; not a verified retail comparison."
                    facts.append("Possible wholesale listing; not a comparable retail price.")
                listings.append(row_listing)
                if not wholesale:facts.extend(delivery_facts(row_listing))
                found=None if wholesale else comparable_offer(p,check["product"],check["url"])
                if found:
                    offers.append(found)
                    facts.append(f'Listed {found["currency"]} {found["price"]}; checkout total not verified.')
            else:
                possible.append({"url":row["url"],"retailer":hostname(row["url"]),"reason":"Name or model resembles the original, but exact brand, barcode or variant is not confirmed.",
                                 "region":regions.group(region,check["product"].get("seller_country","")),"seller_country":regions.REGIONS.get(check["product"].get("seller_country",""),"")})
                facts.append("Possible shared model. Not an identical product or verified cheaper offer.")
        elif scope=="product":
            possible.append({"url":row["url"],"retailer":hostname(row["url"]),"region":"unknown","reason":"Earlier matching reference; current identity and price not verified." if row.get("observed_at") else ("Search result mentions the model or barcode; the page was not verified." if row.get("identifier_match") else "Search result resembles the product name; exact identity and price not verified.")})
            facts.append("Unverified product search reference. Listing and price not verified.")
        elif not check:
            facts.append("Independent search reference only. Claims not verified.")
        evidence.append({"source":"Product research" if scope=="product" else "Shop reputation research","url":check["url"] if check else row["url"],"facts":facts})
    return evidence,reviews,sorted(offers,key=lambda x:Decimal(x["price"])),possible,listings


def published_review(check):
    """Consistent provenance for initial and follow-up exact review observations."""
    vote={key:check[key] for key in ("kind","source_host","url","rating","count")}
    for field in ("count_kind","sample_count","dated_count","recent_count","oldest_date","newest_date","topics","recurring_topics","higher_rated_topics","recurring_higher_rated_topics","recent_low_rated_topics","recent_higher_rated_topics"):
        if field in check: vote[field]=check[field]
    host=publisher(vote["source_host"])
    facts=[]
    if host in REVIEW_AGGREGATORS:
        vote["source_kind"]="rating_directory"
        facts.append("This third-party rating directory may republish other review samples. Its independence and review authenticity are unverified.")
    else:
        vote["source_kind"]="review_publisher" if host in REVIEW_PUBLISHERS else ("retailer_listing_rating" if vote["kind"]=="product" else "published_rating")
    facts.append(f'Published rating {vote["rating"]:.1f}/5 from {vote["count"]} {vote.get("count_kind","ratings or reviews")}. Not independently audited.')
    if vote.get("sample_count"):
        facts.append(f'{vote["sample_count"]} distinct published excerpts read; {vote["dated_count"]} have a usable publication date, {vote["recent_count"]} within the past year. These are not the aggregate sample.')
    if vote.get("topics"):
        facts.append("Low-rated published review excerpts mention: "+", ".join(vote["topics"])+". This is a sample of reported experiences, not verified complaints or representative of all purchases.")
    if vote.get("recurring_topics"):
        facts.append("Repeated issues in distinct low-rated excerpts: "+", ".join(vote["recurring_topics"])+". Not a verified or representative complaint rate.")
    if vote.get("recurring_higher_rated_topics"):
        facts.append("Repeated topics in distinct higher-rated excerpts: "+", ".join(vote["recurring_higher_rated_topics"])+". Topic mentions do not establish that each aspect was praised.")
    for key,label in (("recent_low_rated_topics","low-rated"),("recent_higher_rated_topics","higher-rated")):
        if vote.get(key):facts.append("Topics in "+label+" excerpts dated within the past year: "+", ".join(vote[key])+".")
    return vote,facts


def delivery_facts(record):
    facts=[]
    if record.get("listed_delivery_total"):
        facts.append(f'Listed item plus delivery subtotal: {record["currency"]} {record["listed_delivery_total"]}; taxes, duties and checkout not verified.')
        state=record.get("delivery_comparison")
        if state in ("lower","higher","same"):
            facts.append("The same-market published item-plus-delivery subtotal is "+state+" than the original listing's subtotal." if state!="same" else "The same-market published item-plus-delivery subtotal equals the original listing's subtotal.")
    if record.get("return_days"):
        facts.append(f'The seller publishes a {record["return_days"]}-day return window for this shopping country; conditions remain unverified.')
    return facts


def review_votes(votes,kind):
    unique={}
    for row in votes:
        if row.get("kind")==kind and isinstance(row.get("source_host"),str) and row["source_host"]:
            unique.setdefault(publisher(row["source_host"]),row)
    if kind in ("website","product"):
        original={host:row for host,row in unique.items() if host not in REVIEW_AGGREGATORS}
        if original:
            unique=original
        elif unique:
            host,row=max(unique.items(),key=lambda pair:pair[1].get("count",0))
            unique={host:row}
    rows=[]
    seen_votes=set()
    for row in unique.values():
        vote=(row["rating"],row["count"])
        if vote not in seen_votes:
            seen_votes.add(vote)
            rows.append(row)
    return rows


def _rating(votes,kind):
    rows=[row for row in review_votes(votes,kind) if row.get("count",0)>=10]
    if len(rows)<2:
        detail="Not enough relevant published ratings to assign a score."
        if rows:
            detail=f'One site lists {rows[0]["rating"]:.1f}/5 from {rows[0]["count"]} ratings or reviews. More evidence is needed.'
        return {"score":None,"label":"Not rated","confidence":"Low","sources":len(rows),"detail":detail}
    values=[row["rating"] for row in rows]
    score=round(sum(values)/len(values)*20)
    return {"score":score,"label":"Mostly positive" if score>=75 else "Mixed" if score>=50 else "Mostly negative",
            "confidence":"Moderate" if max(values)-min(values)<=1 else "Low","sources":len(rows),
            "detail":"Published ratings from separate sites. Publisher independence, possible syndicated samples and review authenticity are not verified."}


def assessment(evidence,p,reviews,offers=None,possible=None,listings=None,region="NZ",*,region_source="selected"):
    website=_rating(reviews,"website")
    if any("verified_threat" in row.get("signals",[]) for row in evidence):
        website={"score":None,"label":"Dangerous link","confidence":"High","sources":0,
                 "detail":"A threat intelligence provider reported this exact link. Avoid opening or paying."}
    from .threat_feeds import LABELS
    safety_sources={"Google Web Risk",*LABELS.values()}
    completed_active = any(any(s in ("active_scan_clear","active_scan_concern") for s in row.get("signals",[])) for row in evidence)
    website["safety"]="Known threat reported" if website["label"]=="Dangerous link" else (
        "No known threat reported by the source checked" if any(row.get("source") in safety_sources for row in evidence) else "No threat reported by the completed active scan" if completed_active else "Known-dangerous-link check unavailable")
    product_rating=_rating(reviews,"product")
    if not p:
        product_rating["detail"]="No single identifiable product listing was confirmed."
    product_rating["listing"]=({**{k:p[k] for k in ("name","brand","mpn","gtin","sku","identity_basis","price","currency","stock","published_rating","variants","condition","listing_context") if k in p},**commerce.delivered(p,region),**({"return_days":p["return_days_by_country"][region]} if region in p.get("return_days_by_country",{}) else {})} if p else None)
    signals={signal for row in evidence for signal in row.get("signals",[])}
    warnings=[]
    if "active_scan_concern" in signals:
        warnings.append("A scan flagged a possible security concern. Do not enter payment details until you verify the shop independently.")
        if website["label"] != "Dangerous link":
            website["safety"]="Possible security concern reported"
    if "unencrypted_page" in signals:
        warnings.append("The shop page was not encrypted. Do not enter payment or login details.")
    if "redirected_host" in signals:
        warnings.append("The submitted link opened a different hostname. Check that it is the intended shop.")
    if "recent_domain" in signals:
        warnings.append("Registry data says the domain is less than 90 days old. New shops can be legitimate; verify who runs it.")
    if website["score"] is not None and website["score"]<50:
        warnings.append("The available published shop ratings are mostly negative.")
    if product_rating["score"] is not None and product_rating["score"]<50:
        warnings.append("The available published product ratings are mostly negative.")
    advice = "Check the actual seller, returns policy and secure payment options before buying."
    if website["label"]=="Dangerous link":
        advice="Avoid opening this link or paying. If you already paid, contact your payment provider."
    elif website["score"] is not None and website["score"]<75:
        advice="Read published customer complaints and check the seller's refund policy and payment protection."
    elif offers:
        advice="Compare total prices, shipping, seller and returns before choosing an offer."
    return {"website":website,"product":product_rating,"offers":offers or [],"possible_matches":possible or [],
            "reviews":reviews,"warnings":warnings,"listings":listings or [],"region":region,"region_name":regions.REGIONS[region],"region_source":region_source,
            "seller_country":regions.REGIONS.get((p or {}).get("seller_country",""),""),"coverage":{"reputation_sources":website["sources"],"product_review_sources":product_rating["sources"],
                        "product_identified":bool(p),
                        "threat_check":completed_active or any(row.get("source") in safety_sources for row in evidence),
                        "website_read":any(row.get("source","").startswith("Retailer website") for row in evidence),
                        "registration_check":any(row.get("source")=="Domain registration (RDAP)" for row in evidence),
                        "public_history":any(row.get("source")in ("urlscan.io public sightings","urlscan.io previous scan records") for row in evidence)},
            "advice":advice+" On marketplaces, the actual seller may differ from the site. Social-media advertising and low prices alone do not prove a scam."}


def discover_unconfirmed(url,blocked,settings,*,region="WORLD",index_title=None,focus=(),existing=()):
    from .product_discovery import discover_unconfirmed as discover
    return discover(url,blocked,settings,region=region,index_title=index_title,focus=focus,existing=existing)


def followup_identified(url,p,blocked,settings,*,region="WORLD",focus=(),existing=()):
    from .product_discovery import followup_identified as followup
    return followup(url,p,blocked,settings,region=region,focus=focus,existing=existing)


def collect_discussions(url, blocked, settings):
    """One keyless configured search; directly read only relevant public Reddit threads.

    An anecdote is never a verified review, a fact about the merchant, or a
    positive/negative rating input. No user content, path or product is queried.
    """
    if not searx.enabled(settings) or not safe_public_url(url):
        return []
    try:
        url = normalise(url, blocked)
    except (TypeError, ValueError):
        return []
    domain = hostname(url)
    deny = tuple(dict.fromkeys((*blocked, domain, publisher(domain))))
    found = query_links('"' + domain + '" site:reddit.com/r/', blocked, settings)
    def thread(link):
        parts = urlsplit(link)
        return (parts.scheme == "https" and parts.hostname in ("www.reddit.com", "reddit.com")
                and safe_public_url(link) and re.fullmatch(r"/r/[A-Za-z0-9_]+/comments/[a-z0-9]+(?:/[A-Za-z0-9_-]+)?/?", parts.path))
    def clean_preview(value):
        text = " ".join(str(value or "").split())
        text = re.sub(r"https?://[^\s<>]+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|(?<!\w)(?:u/|@)[A-Za-z0-9_-]+|\+?\d[\d ()-]{7,}\d", "[omitted]", text, flags=re.I)
        return text[:240]
    exact = re.compile(r"(?<![a-z0-9.-])" + re.escape(domain) + r"(?![a-z0-9.-])", re.I)
    links = []
    for item in found[:20]:
        try:
            link = normalise(item["url"], deny)
            if thread(link) and exact.search(str(item.get("title",""))+" "+str(item.get("snippet",""))) and link not in links:
                links.append(link)
        except (TypeError, ValueError, KeyError):
            continue
        if len(links) == 2:
            break
    result = []
    for link in links:
        try:
            final, html = fetch(link, deny, read_seconds=3)
            final = normalise(final, deny)
            if not thread(final) or urlsplit(final).path.rstrip("/") != urlsplit(link).path.rstrip("/"):
                continue
            soup = BeautifulSoup(html, "html.parser")
            if renderers.is_challenge(soup):
                continue
            title = clean_preview(soup.title.get_text(" ", strip=True) if soup.title else "")
            meta = soup.find("meta", attrs={"property":"og:description"})
            preview = clean_preview(meta.get("content") if meta else "")
            if not exact.search(title+" "+preview):
                continue
            facts = ["Public discussion title: "+title] if title else []
            if preview: facts.append("Public discussion preview: "+preview)
            facts.append("Community discussion: individual experiences and allegations are unverified, not representative customer ratings.")
            result.append({"source":"Public community discussion","url":final,"facts":facts,"signals":[]})
        except (ValueError, OSError, TypeError, KeyError):
            continue
        except Exception:
            # A denied or unavailable public thread is not a reason to retry.
            continue
    return result


def compare_seller_reviews(listings, original_url, blocked, settings):
    """Bounded independent reviews for up to two directly read lower offers.

    Separate the alternative retailer from the submitted shop. No reputation
    is implied by a price or brand, and no paid provider or active scan runs.
    """
    if not searx.enabled(settings):
        return []
    origin=publisher(hostname(original_url))
    deny=tuple(dict.fromkeys((*blocked,origin)))
    candidates=[]
    seen=set()
    for row in sorted(listings,key=lambda row: not bool(row.get("listed_saving"))):
        if not row.get("listed_saving") or not safe_public_url(row.get("url","")):
            continue
        host=hostname(row["url"])
        pub=publisher(host)
        if pub==origin or pub in seen: continue
        seen.add(pub)
        candidates.append((row,host))
        if len(candidates)>=2: break
    evidence=[]
    def check(row,domain):
        try:
            leads=_relevant(query_links('"'+domain+'" customer reviews retailer',deny,settings),"domain",None,domain,deny)[:2]
            votes=[]
            for lead in leads:
                vote=_verify(lead,None,domain,deny,"domain")
                if vote and vote.get("kind")=="website" and vote.get("rating") is not None:
                    votes.append(vote)
            rating=_rating(votes,"website")
            return rating,votes
        except Exception:
            return None,[]
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks=[(row,domain,pool.submit(check,row,domain)) for row,domain in candidates]
        for row,domain,task in tasks:
            rating,votes=task.result()
            if rating and votes:
                strong=rating["sources"]>=2 and rating["score"] is not None and rating["score"]>=80 and rating["confidence"]=="Moderate"
                row["seller_review_context"]={"label":"Positive independent ratings" if strong else "Mixed or limited published reviews",
                    "sources":rating["sources"],"supported":strong,"urls":[vote["url"] for vote in votes]}
                for vote in votes:
                    evidence.append({"source":"Alternative seller review context","url":vote["url"],
                                     "facts":[f'Alternative seller {domain}: published customer rating {vote["rating"]:.1f}/5 from {vote["count"]} ratings or reviews. Not independently audited or a safety verdict.']})
    return evidence
