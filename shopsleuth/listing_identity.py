"""Select one page-attributed product from bounded, untrusted markup.

No scripts run and no URL discovered here is fetched. A product group,
catalogue or recommendation list is not a selected product.
"""
import json
import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from .fetch import normalise
from .classification import SENSITIVE

MAX_RECORDS = 120
MAX_SCRIPT = 200_000
TRACKING = {"gclid", "fbclid", "msclkid", "dclid"}
VARIANT_KEYS = {"variant", "variant_id", "sku", "pid", "product_id", "color", "colour", "size", "model", "style"}
COLLECTION = {"collections","collection","category","categories","catalog","catalogue","search","browse","shop","sale"}
PRODUCT_ROUTE = {"p","product","products","item","items","dp","ip","pd","product-detail","productdetails"}


def kinds(record):
    raw = record.get("@type", [])
    raw = raw if isinstance(raw, list) else [raw]
    return {re.sub(r"^https?://schema[.]org/", "", x) for x in raw[:8] if isinstance(x,str)}


def page_key(value, base=None):
    """Identity comparison only: ignore known generic tracking, not variant data."""
    if not isinstance(value,str) or not value or len(value)>2048 or value.startswith("#"):
        return ""
    try:
        raw=urljoin(base or "",value)
        if urlsplit(raw).fragment:
            return ""
        parts=urlsplit(normalise(raw))
        from .research import safe_public_url
        clean=urlunsplit((parts.scheme,parts.netloc,parts.path,"",""))
        if not safe_public_url(clean):
            return ""
        pairs=parse_qsl(parts.query,keep_blank_values=True,max_num_fields=16)
        kept=[]
        for key, val in pairs:
            if key.lower().startswith("utm_") or key.lower() in TRACKING:
                continue
            if key.lower() not in VARIANT_KEYS or not re.fullmatch(r"[A-Za-z0-9._+-]{1,64}",val) or SENSITIVE.search(val):
                return ""
            kept.append((key,val))
        # Duplicate variant parameters may be interpreted differently by sellers.
        if len({key for key,_ in kept})!=len(kept):
            return ""
        return urlunsplit((parts.scheme,parts.netloc,parts.path,urlencode(sorted(kept)),""))
    except (TypeError,ValueError):
        return ""


def same_listing(first, second, *, allow_https_upgrade=False):
    """Compare listing identity; optionally recognise a direct HTTPS upgrade.

    Callers must not use the optional upgrade as authority for any other
    operation, community eligibility, outbound request or scan.
    """
    a,b=page_key(first),page_key(second)
    if not a or not b:
        return False
    if a==b:
        return True
    return allow_https_upgrade and a.startswith("http://") and b=="https://"+a[len("http://"):]


def _json(tag):
    raw=tag.get_text() or ""
    if len(raw)>MAX_SCRIPT:
        return None
    try:
        return json.loads(raw)
    except (ValueError,RecursionError):
        return None


def _sequence(value):
    return value if isinstance(value,list) else [value] if value is not None else []


def _graph(soup):
    """Bounded top-level graph, not indiscriminate recursive product mining."""
    rows=[]
    tags=soup.find_all("script",type="application/ld+json",limit=13)
    if len(tags)>12:
        return None
    for tag in tags:
        if len(rows)>=MAX_RECORDS:
            return None
        data=_json(tag)
        for node in _sequence(data):
            if not isinstance(node,dict):
                continue
            rows.append(node)
            graph=node.get("@graph")
            if isinstance(graph,list):
                if len(graph)>MAX_RECORDS-len(rows):
                    return None
                rows.extend(x for x in graph if isinstance(x,dict))
    return rows if len(rows)<=MAX_RECORDS else None


def _urls(row,base):
    out=set()
    for value in (*_sequence(row.get("url")), *_sequence(row.get("mainEntityOfPage"))):
        if isinstance(value,dict):
            value=value.get("url") or value.get("@id")
        key=page_key(value,base)
        if key:
            out.add(key)
    return out


def _url_claim(row):
    return bool(row.get("url") or row.get("mainEntityOfPage"))


def _meta(soup,name):
    tags=soup.find_all("meta", attrs={"property":name},limit=3)
    values={x.get("content","").strip() for x in tags if isinstance(x.get("content"),str)}
    return values.pop() if len(values)==1 else ""


def _canonical(soup,base):
    tags=soup.find_all("link", rel="canonical", limit=3)
    values={page_key(x.get("href"),base) for x in tags}
    values.discard("")
    return next(iter(values),"") if len(values)==1 else ""


def _collection(url,rows,*,attributed=False):
    if url:
        path=urlsplit(url).path.lower().strip("/").split("/")
        # A nested product route or shop detail can be a listing, but only
        # with a positive URL claim; do not accept generic catalogue markup.
        detail=attributed and (any(part in PRODUCT_ROUTE for part in path[1:-1])
                              or (path[0]=="shop" and len(path)==2))
        if path==[""] or (path[0] in COLLECTION and not detail) or (len(path)==1 and path[0] in ("products","items")):
            return True
    return any(kinds(row)&{"CollectionPage","SearchResultsPage"} for row in rows)


def _dedupe(rows):
    # Identical declarations are common; conflicting values are not folded.
    result=[]
    seen=set()
    for row in rows:
        try:
            key=json.dumps(row,sort_keys=True,separators=(",",":"))
        except (ValueError,RecursionError,TypeError):
            continue
        if len(key)<=MAX_SCRIPT and key not in seen:
            seen.add(key)
            result.append(row)
    return result


def _structured(soup,url):
    rows=_graph(soup)
    if rows is None:
        return None,True
    if not rows:
        return None,False
    by_id={}
    conflicts=set()
    for row in rows:
        identifier=row.get("@id")
        if isinstance(identifier,str) and len(identifier)<=2048 and len(row)>1:
            if identifier in by_id and by_id[identifier]!=row:
                conflicts.add(identifier)
            else:
                by_id[identifier]=row

    def resolve(row):
        if isinstance(row,dict) and len(row)==1 and isinstance(row.get("@id"),str):
            identifier=row["@id"]
            return by_id.get(identifier) if identifier not in conflicts else None
        return row if isinstance(row,dict) else None

    candidates=[]
    groups=[row for row in rows if "ProductGroup" in kinds(row)]
    main_entities=[]
    for row in rows:
        if kinds(row)&{"WebPage","ItemPage"} and not kinds(row)&{"CollectionPage","SearchResultsPage"}:
            if _url_claim(row) and url and page_key(url) not in _urls(row,url):
                continue
            for candidate in _sequence(row.get("mainEntity"))[:16]:
                candidate=resolve(candidate)
                if candidate and "Product" in kinds(candidate):
                    main_entities.append(candidate)
        if "Product" in kinds(row) and row.get("name"):
            candidates.append(row)
    for group in groups:
        variants=_sequence(group.get("hasVariant"))
        if len(variants)>MAX_RECORDS:
            return None,True
        for value in variants:
            row=resolve(value)
            if row and "Product" in kinds(row) and row.get("name"):
                # Never inherit offers, ratings or variant identity from the group.
                merged={**{k:group[k] for k in ("brand","category") if k in group},**row}
                candidates=[x for x in candidates if x!=row]
                candidates.append(merged)
    candidates.extend(row for row in main_entities
                      if not any(x==row or x.get("@id") and x.get("@id")==row.get("@id") for x in candidates))
    candidates=_dedupe(candidates)
    main_ids={row.get("@id") for row in main_entities if isinstance(row.get("@id"),str)}
    target=page_key(url) if url else ""
    is_collection=_collection(url,rows)
    selected=[]
    for row in candidates:
        if isinstance(row.get("@id"),str) and row["@id"] in conflicts:
            continue
        linked=_urls(row,url)
        all_offers=_sequence(row.get("offers"))
        if len(all_offers)>16:
            continue
        offers=[resolve(o) for o in all_offers]
        offers=[o for o in offers if o is not None]
        matching_offers=[o for o in offers if target and target in _urls(o,url)]
        if target and _url_claim(row) and target not in linked and not matching_offers:
            continue
        if target and any(_url_claim(o) for o in offers) and not matching_offers and target not in linked:
            continue
        main=any(row==m or (isinstance(row.get("@id"),str) and row["@id"] in main_ids) for m in main_entities)
        explicit=bool(target and (target in linked or matching_offers))
        if _collection(url,rows,attributed=explicit) and not (main and explicit):
            continue
        if url and not (explicit or main):
            path=set(urlsplit(url).path.lower().strip("/").split("/"))
            title=soup.title.get_text(" ",strip=True).casefold() if soup.title else ""
            name=row.get("name","")
            explicit_page_title=isinstance(name,str) and len(name)>3 and name.casefold() in title
            # A different descriptive title and slug are contrary evidence.
            # A generic route alone is not a reason to accept recommendations.
            name_words=set(re.findall(r"[a-z0-9]+",name.casefold())) if isinstance(name,str) else set()
            name_words={w for w in name_words if len(w)>=3}
            evidence_words=set(re.findall(r"[a-z0-9]+",title+" "+urlsplit(url).path.lower()))
            if title and not explicit_page_title and name_words and not name_words & evidence_words:
                continue
            if not (path & PRODUCT_ROUTE or explicit_page_title or _meta(soup,"og:type")=="product"):
                continue
            if any(kinds(node)&{"ItemList"} for node in rows):
                continue
        # A grouped variant must have explicit matching variant URL or the
        # page's mainEntity; the group's default item is not a selection.
        grouped=bool(groups or row.get("isVariantOf"))
        if grouped and not (explicit or main and not (url and urlsplit(url).query)):
            continue
        if target and urlsplit(target).query and not explicit:
            continue
        if url and not target:
            continue
        if matching_offers:
            offers=matching_offers
        elif target and any(_url_claim(o) for o in offers):
            offers=[o for o in offers if not _url_claim(o) or target in _urls(o,url)]
        result={**row,"offers":offers[0] if len(offers)==1 else offers}
        for field in ("brand","model"):
            if isinstance(result.get(field),dict):
                resolved=resolve(result[field])
                if resolved:
                    result[field]=resolved
        if len(offers)==1 and isinstance(offers[0].get("seller"),dict):
            seller=resolve(offers[0]["seller"])
            if seller:
                result["offers"]={**offers[0],"seller":seller}
        selected.append((2 if explicit or main else 1,result))
    if not selected:
        # A structured ProductGroup/other products veto lower-evidence guesses.
        return None,bool(candidates or groups or is_collection)
    highest=max(score for score,_ in selected)
    winners=_dedupe([row for score,row in selected if score==highest])
    if len(winners)!=1 or (highest==1 and len(candidates)!=1):
        return None,True
    return winners[0],True


def _og(soup,url):
    if _meta(soup,"og:type").lower()!="product":
        return None
    claimed=_meta(soup,"og:url") or _canonical(soup,url)
    if url and (not page_key(url) or _collection(url,[],attributed=bool(claimed and page_key(claimed,url)==page_key(url))) or
                claimed and page_key(claimed,url)!=page_key(url) or
                urlsplit(page_key(url)).query and not claimed):
        return None
    return {"name":_meta(soup,"og:title"),"brand":_meta(soup,"product:brand"),
            "sku":_meta(soup,"product:retailer_item_id"),"mpn":_meta(soup,"product:mpn"),
            "offers":{"price":_meta(soup,"product:price:amount"),
                      "priceCurrency":_meta(soup,"product:price:currency"),
                      "availability":_meta(soup,"product:availability")}}


def _microdata(soup,url):
    roots=[tag for tag in soup.find_all(attrs={"itemscope":True},limit=100)
           if any(t.rsplit("/",1)[-1]=="Product" for t in str(tag.get("itemtype","")).split())]
    if len(roots)!=1 or url and not page_key(url):
        return None
    root=roots[0]
    def value(tag):
        explicit=tag.get("content") or tag.get("href") or tag.get("value") or tag.get("datetime")
        return explicit or " ".join(tag.stripped_strings)[:200]
    def fields(scope,names):
        data={}
        for tag in scope.find_all(attrs={"itemprop":True},limit=100):
            parent=tag.find_parent(attrs={"itemscope":True})
            if parent is not scope:
                continue
            for field in str(tag["itemprop"]).split():
                if field in names and not tag.has_attr("itemscope"):
                    if field in data and data[field]!=value(tag):
                        return {}
                    data[field]=value(tag)
        return data
    p=fields(root,{"name","brand","sku","mpn","gtin","gtin8","gtin12","gtin13","gtin14","color","size","material","model","url","category"})
    if not p.get("url") and isinstance(root.get("itemid"),str):
        p["url"]=root["itemid"]
    brands=[tag for tag in root.find_all(attrs={"itemscope":True},limit=30)
            if tag.find_parent(attrs={"itemscope":True}) is root and "brand" in str(tag.get("itemprop","")).split()]
    if not p.get("brand") and len(brands)==1:
        p["brand"]=fields(brands[0],{"name"}).get("name","")
    if url and (_collection(url,[],attributed=bool(p.get("url") and page_key(p["url"],url)==page_key(url))) or
                p.get("url") and page_key(p["url"],url)!=page_key(url) or
                urlsplit(page_key(url)).query and not p.get("url")):
        return None
    offers=[tag for tag in root.find_all(attrs={"itemscope":True},limit=30)
            if tag.find_parent(attrs={"itemscope":True}) is root and "offers" in str(tag.get("itemprop","")).split()
            and any(t.rsplit("/",1)[-1]=="Offer" for t in str(tag.get("itemtype","")).split())]
    if len(offers)==1:
        offer=fields(offers[0],{"price","priceCurrency","availability","itemCondition","url"})
        claims=[value(tag) for tag in offers[0].find_all(attrs={"itemprop":True},limit=100)
                if tag.find_parent(attrs={"itemscope":True}) is offers[0] and "url" in str(tag["itemprop"]).split()]
        if offers[0].get("itemid"):
            claims.append(offers[0]["itemid"])
        if not url or not claims or all(page_key(claim,url)==page_key(url) for claim in claims):
            p["offers"]=offer
    return p if p.get("name") else None


def _app_state(soup,url):
    # Known JSON data container, single explicitly addressed product only.
    # Arbitrary embedded state, scripts, collections and variant defaults ignored.
    if not url or not page_key(url):
        return None
    tag=soup.find("script",id="__NEXT_DATA__",type="application/json")
    data=_json(tag) if tag else None
    if not isinstance(data,dict):
        return None
    props=data.get("props")
    page=props.get("pageProps") if isinstance(props,dict) else None
    product=page.get("product") if isinstance(page,dict) else None
    if (not isinstance(product,dict) or not product.get("name") or _collection(url,[],attributed=page_key(product.get("url"),url)==page_key(url)) or product.get("variants") or
            product.get("hasVariant") or page_key(product.get("url"),url)!=page_key(url) or
            not any(product.get(key) for key in ("sku","mpn","gtin","gtin13"))):
        return None
    return {key:product[key] for key in ("name","brand","sku","mpn","gtin","gtin13","color","size","material","model","category","offers","url") if key in product}


def select(soup,url=None):
    """Return exactly one product record and its markup provenance, or None."""
    row,structured=_structured(soup,url)
    if row:
        return row,"structured product"
    if structured:
        return None,""
    for parser,basis in ((_microdata,"product microdata"),(_og,"product page metadata"),(_app_state,"addressed product data")):
        row=parser(soup,url)
        if row and row.get("name"):
            return row,basis
    return None,""
