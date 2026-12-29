"""Bounded merchant identity/policy research from directly read public sources."""
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
import re
from urllib.parse import urlsplit, urljoin
from bs4 import BeautifulSoup
from . import business_registry, research, renderers, searx
from .fetch import fetch, normalise

# Discovery ranking only; these exact official hosts do not automatically make
# a claim true. A company-record path and a direct corporate/domain association
# are still required for corroboration. Do not trust arbitrary .gov-like names.
OFFICIAL_HOSTS = frozenset({
    "nzx.com","new.nzx.com","beta.nzx.com","asx.com.au","sec.gov",
    "nzbn.govt.nz","companies-register.companiesoffice.govt.nz",
    "find-and-update.company-information.service.gov.uk",
    "abr.business.gov.au","annuaire-entreprises.data.gouv.fr",
})
OFFICIAL_RECORD = re.compile(r"^/(?:companies|company|company-profile|issuers|instruments|business|entreprise|entity)/[^/]+(?:/|$)",re.I)
NOISE_HOSTS = frozenset({"chromewebstore.google.com","addons.mozilla.org","apps.apple.com","play.google.com","microsoftedge.microsoft.com","web.archive.org","github.com","gitlab.com","reddit.com","facebook.com","instagram.com","tiktok.com"})
NOISE_PATH = re.compile(r"(?:^|/)(?:reviews?|ratings?|ratings-and-reviews|extensions?|add-ons?|plugins?|browser-extensions?|apps?|products?|collections?|cart|shop)(?:/|$)",re.I)
IDENTITY_PATH = re.compile(r"(?:^|/)(?:about(?:[-_]us)?|contact(?:[-_]us)?|company|corporate|legal(?:[-_][a-z-]+)?|terms(?:[-_][a-z-]+)?|impressum|mentions[-_]legales)(?:[./]|$)",re.I)
POLICY_PATH = re.compile(r"(?:^|/)(?:returns?(?:[-_][a-z-]+)?|refunds?(?:[-_][a-z-]+)?|warranty(?:[-_][a-z-]+)?|guarantee(?:[-_][a-z-]+)?|marketplace(?:[-_][a-z-]+)?|terms(?:[-_][a-z-]+)?)(?:[./]|$)",re.I)
LEGAL_TERMS = re.compile(r"(?:^|/)(?:terms(?:[-_][a-z-]+)?|legal(?:[-_][a-z-]+)?)(?:[./]|$)",re.I)
CORPORATE_OPERATOR = r"([A-Z0-9][A-Za-z0-9 .,&\x27()/-]{1,106}?\s+(?:Pty\s+Ltd|Limited|Ltd\.?|LLC|Inc\.?|PLC|Corporation|Corp\.?|GmbH|Sarl|SAS|B\.?V\.?|N\.?V\.?))(?![A-Za-z0-9])"
PERSONAL_DETAIL = re.compile(r"\b(?:directors?|shareholders?|founders?|chief executive|chief financial officer|ceo|cfo|registered office address|residential address|personal details|contact details|phone number|mobile number)\b",re.I)


IDENTITY = re.compile(r"\b(?:operated by|owned by|operator of|owns and operates|owns and runs|portfolio of|subsidiary of|trading as)\b",re.I)
HISTORY = re.compile(r"\b(?:acquired|acquisition|relaunched|took over|began operating|begin operating|began trading)\b",re.I)
MARKETPLACE = re.compile(r"\b(?:marketplace|third.party (?:retailers?|sellers?))\b",re.I)
POLICY = re.compile(r"\b(?:refunds?|returns? policy|return(?:ing)? (?:a |an |your |the )?(?:product|item|purchase)|warranty|guarantee|buyer protection|dispute escalation|change of mind)\b",re.I)
NZBN = re.compile(r"\b(?:NZBN|New Zealand Business Number)\s*[:#-]?\s*(\d{13})(?!\d)",re.I)
# Do not retain contact details, raw page text or arbitrary hidden fields.
CONTACT = re.compile(r"(?:[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|(?:\+?\d[ .()-]?){8,}\d|https?://\S+)",re.I)
QUERIES = {
    "identity": "about company operator corporate",
    "policies": "returns policy terms marketplace",
    "complaints": "consumer protection complaints",
}

def _visible(tag):
    return not any(
        parent.name in ("script","style","noscript","svg","footer","nav")
        or (hasattr(parent,"has_attr") and (
            parent.has_attr("hidden") or parent.get("aria-hidden")=="true"
            or re.search(r"display\s*:\s*none|visibility\s*:\s*hidden",str(parent.get("style","")),re.I)))
        for parent in (tag,*tag.parents))


def _paragraph(tag):
    # Do not let hidden child nodes establish a relationship/visible claim.
    return " ".join(t.strip() for t in tag.find_all(string=True,limit=250)
                    if t.strip() and t.parent and _visible(t.parent)) if _visible(tag) else ""


def _context(tag):
    if not _visible(tag):
        return ""
    for p in tag.find_parents(("p","li"),limit=1):
        return _paragraph(p)
    return ""

def marketplace_links(soup,page_url):
    """Only explicit visible retailer claims that purchases cover its store."""
    path=urlsplit(page_url).path
    if path not in ("","/") and not (IDENTITY_PATH.search(path) or POLICY_PATH.search(path)):
        return []
    found=set()
    for anchor in soup.find_all("a",href=True,limit=600):
        label=_paragraph(anchor)
        context=_context(anchor)
        url=anchor.get("href","")
        try:
            parsed=urlsplit(url)
            if (parsed.scheme!="https" or research.hostname(url)!="trademe.co.nz" or not research.safe_public_url(url)
                    or not re.fullmatch(r"/(?:a/marketplace/)?stores/[A-Za-z0-9_-]{1,80}/?",parsed.path)):
                continue
        except ValueError:
            continue
        if re.search(r"\b(?:our|we (?:sell|trade)|purchases? (?:made|from)|returns policy)\b",context,re.I) and re.search(r"\bTrade Me (?:store|shop)\b",label,re.I):
            slug=parsed.path.rstrip("/").rsplit("/",1)[-1]
            found.add("https://www.trademe.co.nz/a/marketplace/stores/"+slug)
    return sorted(found) if len(found)==1 else []


def linked_disclosures(soup,page_url):
    """Find explicitly linked same-origin legal navigation, no guessed URLs."""
    if not research.safe_public_url(page_url) or urlsplit(page_url).scheme!="https":
        return []
    origin=urlsplit(page_url)
    selected={}
    for anchor in soup.find_all("a",href=True,limit=1600):
        # Legal footer navigation is legitimate; hidden and off-site links are not.
        if any(x.has_attr("hidden") or x.get("aria-hidden")=="true" or
               re.search(r"display\s*:\s*none|visibility\s*:\s*hidden",str(x.get("style","")),re.I)
               for x in (anchor,*anchor.parents) if hasattr(x,"has_attr")):
            continue
        label=" ".join(anchor.stripped_strings).casefold()
        try:
            link=urljoin(page_url,anchor["href"])
            parts=urlsplit(link)
            if (parts.scheme!=origin.scheme or parts.hostname!=origin.hostname or
                    not research.safe_public_url(link) or parts.port not in (None,443)):
                continue
        except (TypeError,ValueError):
            continue
        path=parts.path
        if link==page_url or NOISE_PATH.search(path):
            continue
        if LEGAL_TERMS.search(path) and re.search(r"\b(?:terms|conditions|legal)\b",label):
            selected.setdefault("terms",link)
        elif POLICY_PATH.search(path) and re.search(r"\b(?:returns?|refunds?|warranty)\b",label):
            selected.setdefault("policy",link)
        elif IDENTITY_PATH.search(path) and re.search(r"\bcontact\b",label):
            selected.setdefault("contact",link)
        elif IDENTITY_PATH.search(path) and re.fullmatch(r"about(?: us| the company)?",label):
            selected.setdefault("about",link)
    return [selected[key] for key in ("terms","policy","contact","about") if key in selected][:3]


def read_linked_disclosures(evidence,domain,blocked):
    """Two own disclosure reads, within the existing four-read merchant budget."""
    links=[]
    seen={row.get("url") for row in evidence}
    for row in evidence:
        if row.get("source")!="Retailer website" or research.hostname(row.get("url",""))!=domain:
            continue
        for link in row.get("_merchant_links",[]):
            try:
                if (link in seen or not research.safe_public_url(link) or urlsplit(link).scheme!="https"
                        or urlsplit(link).hostname!=urlsplit(row["url"]).hostname):
                    continue
                safe=normalise(link,blocked)
            except (TypeError,ValueError):
                continue
            if not (LEGAL_TERMS.search(urlsplit(safe).path) or POLICY_PATH.search(urlsplit(safe).path)
                    or IDENTITY_PATH.search(urlsplit(safe).path)):
                continue
            seen.add(safe);links.append(safe)
    attempts=links[:2]
    for row in evidence:
        if row.get("source")=="Retailer website" and research.hostname(row.get("url",""))==domain:
            row["_linked_disclosure_attempts"]=attempts
            break
    found=[]
    for link in attempts:
        result=_read(link,True,domain,blocked,linked=True)
        if result:
            found.append({**result,"_linked_disclosure_read":True})
    return found


def _safe_text(value):
    if PERSONAL_DETAIL.search(value):
        return ""
    value=CONTACT.sub("[contact omitted]",value)
    value=" ".join(value.split())
    if len(value)<25:
        return ""
    if len(value)>240:
        return value[:237].rsplit(" ",1)[0].rstrip(".,;:")+"..."
    return value


# Recommendation and promotional sections cannot establish the selected
# listing's seller, even when wrapped in the same product-detail container.
_RECOMMENDATION = re.compile(
    r"recommend|related[-_\s]?(?:products?|items?)|similar[-_\s]?(?:products?|items?)"
    r"|cross[-_\s]?sell|up[-_\s]?sell|you[-_\s]?may[-_\s]?also|carousel", re.I)


def _recommendation(tag):
    return (tag.name in ("aside", "nav", "footer") or
            getattr(tag, "attrs", None) and bool(_RECOMMENDATION.search(
                " ".join(str(tag.get(key, "")) for key in ("class", "id", "aria-label", "role")))))


def _item_text(tag):
    # Also exclude wrappers whose aggregate text contains a recommendation.
    if any(_recommendation(parent) for parent in (tag, *tag.parents)):
        return ""
    if any(_recommendation(child) or child.name in ("h1", "h2", "h3")
           for child in tag.find_all(limit=80)):
        return ""
    return _paragraph(tag)


def _offer_text(tag, parent):
    # No unmarked nested product card or separately headed content area can
    # establish the selected listing's seller. Keep the selected parent itself.
    for node in (tag,*tag.parents):
        if node is parent:
            break
        if (node.name == "article" or
                node.has_attr("itemscope") and str(node.get("itemtype","")).rstrip("/").endswith("/Product") or
                node.find(("h1","h2","h3"))):
            return ""
    else:
        return ""
    return _item_text(tag)


# Positive, explicit return deadline wording. "Refund within N days" is
# ordinarily a processing deadline, not an entitlement to return an item.
_RETURN_ACTION = (r"(?:return(?:\s+(?:(?:your|the|an?|this|any|eligible)\s+)?"
                  r"(?:items?|products?|purchases?|orders?))?"
                  r"(?:\s+to\s+(?:us|(?:our|any)\s+(?:store|warehouse|returns?\s+cent(?:re|er))))?"
                  r"|(?:request|initiate|submit)\s+(?:a\s+|the\s+)?return)")
_RETURN_PURPOSE = r"(?:\s+for\s+(?:(?:a|an)\s+)?(?:(?:full|partial)\s+)?(?:refund|exchange|store credit)(?:\s+or\s+(?:(?:a|an)\s+)?(?:refund|exchange|store credit))?)?"
_DENIED_RETURN_PREFIX = re.compile(
    r"\b(?:(?:no|not|never|without)\s+(?:(?:a|any)\s+)?"
    r"|(?:do(?:es)?\s+not|don['’]t|doesn['’]t|cannot|can['’]t|never)\s+"
    r"(?:offer|provide|allow|accept|have|advertise)\s+(?:(?:a|any)\s+)?)$",re.I)
_RETURN_WINDOWS = (
    re.compile(r"\b([1-9][0-9]{0,2})[ -]days?\s+(?:money[ -]back guarantee|returns?\s+(?:period|policy|window)|"
               r"returns?(?=\s*(?:$|[.,;!:]|(?:on|for|available|accepted|apply|subject to)\b)))\b", re.I),
    re.compile(r"\b(?:you\s+(?:can|may|must|should)\s+"+_RETURN_ACTION+
               r"|(?:items?|products?|purchases?|orders?)\s+(?:can|may|must|should)\s+be\s+returned"
               r"(?:\s+to\s+(?:us|our\s+store))?"
               r"|returns?\s+(?:(?:are|can be|may be|must be|should be)\s+)?(?:accepted|requested|initiated|submitted)"
               r"|we\s+accept\s+returns?"
               r"|return\s+requests?\s+(?:must|may|can|should)\s+be\s+(?:made|submitted))"+_RETURN_PURPOSE+
               r"\s+within\s+([1-9][0-9]{0,2})\s+days?\b",re.I),
    re.compile(r"\byou\s+have\s+([1-9][0-9]{0,2})\s+days?\s+to\s+"+_RETURN_ACTION+r"\b",re.I),
    re.compile(r"(?:^|(?<=[.!?;]))\s*(?:please\s+)?(?:"+_RETURN_ACTION+r"|returns)"+_RETURN_PURPOSE+
               r"\s+within\s+([1-9][0-9]{0,2})\s+days?\b",re.I),
)

def listing_context(soup, record):
    """Item-specific claims only; generic marketplace footer/policy is not seller evidence."""
    context={}
    offers=record.get("offers")
    if isinstance(offers,list):
        offers=offers[0] if len(offers)==1 else None
    sellers=set()
    if isinstance(offers,dict) and "AggregateOffer" not in research.types(offers):
        seller=offers.get("seller")
        name=research.clean(seller.get("name") if isinstance(seller,dict) else seller,80)
        if name and not PERSONAL_DETAIL.search(name):
            sellers.add(name)
    # Explicit seller labels immediately alongside the single product heading.
    # Don't search the entire page for a seller: recommended products, nav and
    # generic marketplace copy are not this item's offer.
    headings=[h for h in soup.find_all("h1",limit=8) if _visible(h) and
              research.norm(_paragraph(h))==research.norm(record.get("name",""))]
    item_claims=[]
    if len(headings)==1:
        parent=headings[0].parent
        # Never widen to the page-level grandparent just to find a seller.
        if parent.name not in ("body","html","main") and not any(
                _recommendation(p) for p in (parent,*parent.parents)):
            for tag in parent.find_all(("p","li","span","div","a"),limit=80):
                text=_offer_text(tag,parent)
                found=re.fullmatch(r"Sold(?: and shipped)? by\s+(.{2,80})",text,re.I)
                if found:
                    name=research.clean(found[1],80)
                    if name and not PERSONAL_DETAIL.search(name):
                        sellers.add(name)
                if tag.name in ("p","li"):
                    item_claims.append(text)
            # A single adjacent explicit item declaration may follow the
            # heading wrapper. Do not walk arbitrary later page sections.
            adjacent=parent.find_next_sibling()
            if adjacent and adjacent.name in ("p","li"):
                item_claims.append(_item_text(adjacent))
        elif parent.name=="main":
            # A matching main-level heading may have its item's explicit
            # declaration directly beside it; do not scan the whole main.
            adjacent=headings[0].find_next_sibling()
            if adjacent and adjacent.name in ("p","li"):
                item_claims.append(_item_text(adjacent))
    if len({research.norm(n) for n in sellers})==1:
        context["seller"]=sorted(sellers)[0]
    elif sellers:
        context["seller_conflict"]=True
    # A product-specific declaration (not a general policy or menu) can
    # establish a marketplace claim. Do not infer it solely from the site.
    for text in item_claims:
        if re.search(r"\b(?:this|the) (?:product|item|listing) is sold(?: and shipped)? by\b.{0,90}\b(?:marketplace|third.party)\b",text,re.I):
            context["marketplace"]=True
            break
    # Only extract a bounded numeric return-window claim in a returns-policy
    # section. Product warranty length and external pages cannot establish it.
    windows=set()
    for h in soup.find_all(("h2","h3","h4","h5","h6"),limit=100):
        if not _item_text(h) or not re.fullmatch(r"(?:returns?|refunds?)\s+(?:policy|and refunds?)",_paragraph(h),re.I):
            continue
        for tag in h.find_next_siblings(limit=8):
            if tag.name in ("h1","h2","h3","h4","h5","h6"):
                break
            # A legitimate policy wrapper may have nested subheadings.
            # Examine bounded paragraphs within it individually, rather than
            # treating unrelated recommendation wrappers as evidence.
            for part in (tag,*tag.find_all(("p","li","dd","div"),limit=40)):
                text=_item_text(part)
                if not text or len(text)>1800:
                    continue
                for pattern in _RETURN_WINDOWS:
                    for m in pattern.finditer(text):
                        # A negated claim is not an advertised entitlement.
                        prefix=text[max(0,m.start()-40):m.start()]
                        if _DENIED_RETURN_PREFIX.search(prefix):
                            continue
                        days=int(m[1])
                        if days<=365:
                            windows.add(days)
    if len(windows)==1:
        context["return_days"]=next(iter(windows))
    return context


def _domain_link(tag,domain):
    try:
        url=tag.get("href","")
        return (urlsplit(url).scheme in ("http","https") and not urlsplit(url).username
                and research.hostname(url)==domain and research.safe_public_url(url))
    except (TypeError,ValueError):
        return False

def _exact_domain(domain):
    return re.compile(r"(?<![A-Za-z0-9.@-])(?:www\.)?"+re.escape(domain)+r"(?![A-Za-z0-9.@-])",re.I)


def _official(url):
    return research.hostname(url) in OFFICIAL_HOSTS


def _official_record(url):
    return urlsplit(url).scheme=="https" and _official(url) and bool(OFFICIAL_RECORD.search(urlsplit(url).path))

def _official_directory(url):
    # Government-operated business programme, not legal registration.
    # Exact host and detail path only, not arbitrary government-like pages.
    return (urlsplit(url).scheme=="https" and research.hostname(url)=="supergold.govt.nz"
            and bool(re.fullmatch(r"/offers/[0-9]{1,12}/?",urlsplit(url).path)))


def _directory_match(soup,domain,url):
    if not _official_directory(url):
        return False
    for anchor in soup.find_all("a",href=True,limit=600):
        if not _visible(anchor) or not _domain_link(anchor,domain):
            continue
        if urlsplit(anchor["href"]).path not in ("","/"):
            continue
        # A dedicated visible "About [business]" section with the
        # business website field, not navigation, promotional banners or text.
        heading=anchor.find_previous("h2")
        if not heading or not _visible(heading) or not heading.get_text(" ",strip=True).startswith("About "):
            continue
        parent=anchor.parent.parent
        if not parent or not _visible(parent):
            continue
        if any(_visible(tag) and tag.get_text(" ",strip=True).casefold()=="website"
               for tag in parent.find_all(("p","span","div","strong","label","dt"),limit=30)):
            return True
    return False


def _structured_legal_names(soup,domain):
    names=set()
    for row in research.records(soup):
        if not research.types(row)&{"Corporation","Organization","OnlineStore","Store"}:
            continue
        target=row.get("url")
        name=row.get("legalName")
        try:
            if (not isinstance(target,str) or not research.safe_public_url(target) or research.hostname(target)!=domain
                    or urlsplit(target).path not in ("","/") or not business_registry.corporate_name(name)):
                continue
        except (TypeError,ValueError):
            continue
        names.add(" ".join(name.split()))
    return names


def _official_mapped_names(soup,domain):
    """Recognise an explicit Website field on an official corporate record.

    A bare hyperlink, navigation menu, news story, or similarly named company
    is insufficient. One unambiguous corporate heading plus an exact public
    website field is a source-level association, not a legitimacy verdict.
    """
    names=set()
    for heading in soup.find_all("h1",limit=4):
        name=re.sub(r"\s+\([A-Z0-9]{1,6}\)$","",_paragraph(heading))
        if business_registry.corporate_name(name):
            names.add(name)
    if len({business_registry.normal_name(n) for n in names})!=1:
        return set()
    label=re.compile(r"^(?:official |company |business |corporate )?website(?: url)?\s*:?$",re.I)
    def exact_link(node):
        return bool(node and _visible(node) and any(
            _visible(a) and _domain_link(a,domain) and urlsplit(a["href"]).path in ("","/")
            for a in node.find_all("a",href=True,limit=8)))
    for row in soup.find_all("tr",limit=150):
        cells=row.find_all(("th","td"),recursive=False,limit=3)
        if len(cells)==2 and label.fullmatch(_paragraph(cells[0])) and exact_link(cells[1]):
            return names
    for term in soup.find_all("dt",limit=80):
        if label.fullmatch(_paragraph(term)) and exact_link(term.find_next_sibling("dd")):
            return names
    return set()


def _corporate_operators(soup,domain,own,page_url):
    """Extract only explicit current corporate operators, not parent or brand names."""
    exact=_exact_domain(domain)
    direct=bool(own and (urlsplit(page_url or "/").path in ("","/") or IDENTITY_PATH.search(urlsplit(page_url).path)))
    if own and not direct:
        return set()
    claims=set()
    for node in soup.find_all(("p","li"),limit=150):
        value=_paragraph(node)
        if not value or len(value)>600 or PERSONAL_DETAIL.search(value) or HISTORY.search(value):
            continue
        # A same-page explicit "this website is operated by..." statement is
        # eligible only on the actual retailer's legal/contact/home page.
        if direct:
            pattern=r"\b(?:this|the|our) (?:website|site|shop|store|online shop) (?:is )?(?:operated|run) by\s+"+CORPORATE_OPERATOR
            matches=re.findall(pattern,value,re.I)
            # Explicit trading operator line on a retailer's own legal/contact
            # publication; company suffix required, no personal trader name.
            if IDENTITY_PATH.search(urlsplit(page_url or "/").path):
                matches.extend(re.findall(r"^"+CORPORATE_OPERATOR+r"\s+(?:T\s*/\s*A|trading as)\s+[A-Za-z0-9]",value,re.I))
            # First-party online sale terms may explicitly define the legal
            # contracting entity using "(Brand, we, us, our)". That is a
            # reported declaration, not independent proof of ownership.
            if page_url and research.hostname(page_url)==domain and LEGAL_TERMS.search(urlsplit(page_url).path):
                definition=r'\s*\(\s*(?:[A-Za-z0-9& .-]{1,45},\s*)?[\x27"“”]?we[\x27"“”]?\s*,\s*[\x27"“”]?us[\x27"“”]?\s*,\s*[\x27"“”]?our[\x27"“”]?\s*\)'
                matches.extend(re.findall(r"^"+CORPORATE_OPERATOR+definition,value,re.I))
                matches.extend(re.findall(r"^We are\s+"+CORPORATE_OPERATOR+r"\s*,?\s*(?:T\s*/\s*A|trading as)\s+[A-Za-z0-9]",value,re.I))

        else:
            matches=[]
        if exact.search(value):
            pattern=exact.pattern+r"(?:\s+(?:website|site|shop))?\s+(?:is\s+)?(?:currently\s+)?(?:operated|run) by\s+"+CORPORATE_OPERATOR
            matches.extend(re.findall(pattern,value,re.I))
            # A reverse-direction name may contain a quoted attribution or a
            # prose prefix. Accept it only when a visible corporate heading
            # supplies the same legal name, rather than guessing from prose.
            prefix=r"^"+CORPORATE_OPERATOR+r"\s+(?:currently\s+)?(?:operates|runs)\s+(?:the\s+)?(?:website\s+)?"+exact.pattern
            heading_names={business_registry.normal_name(_paragraph(h)) for h in soup.find_all("h1",limit=4)}
            matches.extend(n for n in re.findall(prefix,value,re.I) if business_registry.normal_name(n) in heading_names)
        for name in matches:
            ambiguous=re.search(r"\b(?:pretending|impersonating|alleged|reportedly|formerly|never|not|might|maybe|our|their|the company|according to|for example)\b",name,re.I)
            if business_registry.corporate_name(name) and not ambiguous:
                claims.add(" ".join(name.split()))
    return claims


def inspect(soup,domain,own,*,page_url=None):
    names=set()
    numbers=set()
    facts=[]
    signals=set()
    exact=_exact_domain(domain)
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
        disclosure=path in ("", "/") or bool(IDENTITY_PATH.search(path) or POLICY_PATH.search(path))
        paras=[_paragraph(x) for x in soup.find_all(("p","li"),limit=200) if disclosure]
    else:
        paras=[_context(a) for a in soup.find_all("a",href=True,limit=600) if _domain_link(a,domain)]
        # Some legitimate publisher pages spell out the exact merchant domain
        # instead of linking it. Require the literal complete domain in the
        # same substantive visible paragraph; name similarity alone is not enough.
        paras.extend(t for x in soup.find_all(("p","li"),limit=150)
                     if exact.search(t:=_paragraph(x)))
    for value in paras:
        if not value or len(value)>1000:
            continue
        if own:
            numbers.update(NZBN.findall(value))
        attributed=bool(exact.search(value))
        value=_safe_text(value)
        if not value:
            continue
        historical_relationship=HISTORY.search(value) and (
            (attributed and re.search(r"\b(?:acquired|acquisition|relaunched|took over|operating|trading|company|brand|website|retailer)\b",value,re.I))
            or (own and re.search(r"\b(?:company|business|shop|store|website|brand|retailer)\b.{0,35}\b(?:acquired|relaunched|began operating|began trading)\b",value,re.I)))
        if historical_relationship:
            if "merchant_history" not in signals:
                facts.append("Published historical relationship claim (current operator not established): "+value)
                signals.add("merchant_history")
            # Historical ownership/relaunch prose cannot establish today's
            # marketplace, returns terms, identity or operating company.
            continue
        own_relationship = bool(attributed or re.search(
            r"\b(?:this|our|the) (?:website|site|shop|store|business|company) (?:is |was )?(?:operated|owned|run|trading)\b",value,re.I))
        denied_relationship=re.search(r"\b(?:not|never|formerly|previously|no longer)\s+(?:owned|operated|run|part|associated|a subsidiary)\b",value,re.I)
        if ("merchant_identity" not in signals and IDENTITY.search(value) and not denied_relationship
                and (not own or own_relationship)):
            facts.append("Published relationship claim: "+value)
            signals.add("merchant_identity")
        no_marketplace=re.search(r"\b(?:not|never|no longer)\s+(?:an?\s+)?(?:marketplace|third.party seller)",value,re.I)
        if "merchant_marketplace" not in signals and MARKETPLACE.search(value) and not no_marketplace:
            facts.append("Published marketplace/seller information: "+value)
            signals.add("merchant_marketplace")
        own_policy = bool(re.search(r"(?:^|/)(?:terms|returns?|refunds?|warranty|marketplace)(?:[-_./]|$)",path,re.I) or
                          re.search(r"\b(?:return(?:s)? policy|refund policy|buyer protection|change of mind)\b",value,re.I)) if own else False
        if "merchant_policies" not in signals and POLICY.search(value) and (not own or own_policy):
            facts.append("Published buyer-protection or returns information: "+value)
            signals.add("merchant_policies")
    if own:
        corporate=_corporate_operators(soup,domain,True,page_url or "/")
        if len(corporate)==1:
            # The explicitly declared legal operator supersedes a mere brand
            # label, but conflicts between multiple legal claims stay visible.
            legal=_structured_legal_names(soup,domain)
            candidates=legal|corporate
            if len({business_registry.normal_name(n) for n in candidates})==1:
                names=corporate
                facts.append("The retailer explicitly names its corporate operator: "+next(iter(corporate))+".")
                signals.add("merchant_identity")
            else:
                signals.add("merchant_identity_conflict")
        elif len(corporate)>1:
            signals.add("merchant_identity_conflict")
    if own and page_url and research.hostname(page_url)==domain and re.search(r"(?:^|/)contact(?:[-_]us)?(?:[./]|$)",urlsplit(page_url).path,re.I):
        email=False; telephone=False
        for anchor in soup.find_all("a",href=True,limit=500):
            if not _visible(anchor):
                continue
            href=anchor["href"]
            email |= bool(re.fullmatch(r"mailto:[A-Za-z0-9._+-]+@(?:www\.)?"+re.escape(domain),href,re.I))
            telephone |= bool(re.fullmatch(r"tel:[+() .0-9-]{5,30}",href,re.I))
        if email or telephone:
            channels=("an email address on the same website domain" if email else "a phone contact link")
            if email and telephone: channels+=" and a phone contact link"
            facts.append("The retailer contact page publishes "+channels+". Responsiveness was not independently verified.")
            signals.add("merchant_contact")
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
        if research.hostname(url)!=domain or not research.safe_public_url(url) or not IDENTITY_PATH.search(urlsplit(url).path):
            continue
        snippet=str(row.get("snippet",""))[:220]
        for pattern in (REL_AFTER,REL_BEFORE):
            for match in pattern.finditer(snippet):
                host=match.group(1).lower().removeprefix("www.")
                try:
                    normalise("https://"+host+"/",blocked)
                except (TypeError,ValueError):
                    continue
                if (research.publisher(host)!=research.publisher(domain) and not research.deceptive_host(host,domain)
                        and not any(host==g or host.endswith("."+g) for g in research.GENERIC|NOISE_HOSTS)):
                    candidates.add(host)
    return next(iter(candidates)) if len(candidates)==1 else None


def _third_party_directory(url):
    return (research.hostname(url)=="checkbase.co.nz" and urlsplit(url).scheme=="https"
            and research.safe_public_url(url) and bool(re.fullmatch(r"/company/[a-z0-9-]{4,120}/?",urlsplit(url).path)))


def _directory_claim(soup,domain,url):
    """Named corporate directory record, explicitly not official registration."""
    if not _third_party_directory(url):
        return None
    main=soup.find("main")
    if not main:
        return None
    heading=main.find("h1")
    name=_paragraph(heading) if heading else ""
    if not business_registry.corporate_name(name):
        return None
    websites=[anchor for anchor in main.find_all("a",href=True,limit=250)
             if _visible(anchor) and _paragraph(anchor).casefold()=="visit website"
             and _domain_link(anchor,domain) and urlsplit(anchor["href"]).path in ("","/")]
    if not websites:
        return None
    numbers=set()
    for term in main.find_all("dt",limit=60):
        if _paragraph(term).strip().casefold()=="nzbn":
            detail=term.find_next_sibling("dd")
            value=_paragraph(detail).strip() if detail else ""
            if re.fullmatch(r"\d{13}",value):
                numbers.add(value)
    if len(numbers)!=1:
        return None
    number=next(iter(numbers))
    return {"source":"Third-party business directory","url":url,
            "facts":[f"Checkbase lists {name} with NZBN {number} and links this exact website.",
                     "This is a third-party directory claim, not a current official register verification or guarantee of shopping reliability."],
            "signals":["merchant_identity"],"merchant_names":[name],
            "merchant_source_level":"third_party_directory"}


def _source_family(url):
    path=urlsplit(url).path
    if _official(url) or _official_directory(url) or _third_party_directory(url):
        return "identity"
    if POLICY_PATH.search(path):
        return "policies"
    if IDENTITY_PATH.search(path) or path in ("","/"):
        return "identity"
    return "context"


def candidate_rows(rows,domain,blocked,allow_own,operator=None,*,existing=()):
    """Rank actual public source leads before reads, instead of first four results."""
    seen={row.get("url") for row in existing}
    seen.update(link for row in existing for link in row.get("_linked_disclosure_attempts",[]))
    seen_directories={urlsplit(link).path.rstrip("/") for link in seen if isinstance(link,str) and _official_directory(link)}
    declared={business_registry.normal_name(name) for row in existing
              if row.get("source","").startswith(("Retailer website","Merchant website disclosure"))
              for name in row.get("merchant_names",[]) if business_registry.corporate_name(name)}
    choices=[]; own_publisher=research.publisher(domain)
    for index,row in enumerate(rows[:45]):
        try:
            url=normalise(row.get("url"),blocked)
            host=research.hostname(url)
            publisher=research.publisher(host)
        except (TypeError,ValueError):
            continue
        path=urlsplit(url).path
        if (not research.safe_public_url(url) or url in seen or research.deceptive_host(host,domain)
                or any(host==g or host.endswith("."+g) for g in research.GENERIC|NOISE_HOSTS|research.REVIEW_PUBLISHERS)):
            continue
        if _official_directory(url):
            directory_key=path.rstrip("/")
            if directory_key in seen_directories:
                continue
            seen_directories.add(directory_key)
        own=host==domain or host.endswith("."+domain)
        if publisher==own_publisher and (not own or not allow_own):
            # Never use a sibling subdomain as an alternate route around a
            # refusal. Only a reachable retailer may contribute own policy.
            continue
        family=_source_family(url)
        legal_lead=bool(own and host==domain and LEGAL_TERMS.search(path))
        if legal_lead:
            family="identity"
        if own and (family not in ("identity","policies") or path in ("","/") or NOISE_PATH.search(path)):
            continue
        related=bool(operator and host==operator)
        hay=str(row.get("title",""))[:160]+" "+str(row.get("snippet",""))[:220]
        attributed=bool(_exact_domain(domain).search(hay))
        directory_lead=_third_party_directory(url) and (attributed or any(name==business_registry.normal_name(str(row.get("title","")).split("|",1)[0].strip()) or name in business_registry.normal_name(hay) for name in declared))
        if not own and not _official_record(url) and not _official_directory(url) and not directory_lead and not (related and family in ("identity","policies")) and not attributed:
            continue
        # Reviews, directory pages and plugin stores are not reliable sources
        # of operator or buyer-protection claims. Normal retailer About/terms
        # pages, actual corporate disclosures, and official records rank first.
        if not own and NOISE_PATH.search(path) and family=="context":
            continue
        score=(94 if _official_directory(url) else 90 if _official_record(url) and attributed else 82 if directory_lead else 75 if _official(url) and attributed
               else 65 if own else 60 if related else 48 if _official_record(url)
               else 35 if family!="context" else 12)
        if legal_lead:
            score+=10
            if re.search(r"(?:online|sale|order)",path,re.I):
                score+=5
            if re.search(r"\b(?:limited|ltd|llc|gmbh|inc)\b",hay,re.I):
                score+=7
        if related and family=="identity":
            score+=12
            if IDENTITY_PATH.search(path):
                score+=8
        if HISTORY.search(hay) or re.search(r"\b20(?:0\d|1\d|2[0-3])\b",hay):
            score-=10
        if re.search(r"\b(?:legal|company|corporate|operator|terms|refund|returns)\b",hay,re.I):
            score+=4
        seen.add(url)
        choices.append((-score,index,url,own,publisher,family))
    choices.sort()
    # Preserve both identity and policy opportunities; then fill by rank.
    selected=[]; counts={}; used=set()
    def take(row):
        _,_,url,own,publisher,_=row
        if url in used or counts.get(publisher,0)>=2 or len(selected)>=4:
            return
        counts[publisher]=counts.get(publisher,0)+1
        used.add(url)
        selected.append((url,own))
    for family in ("identity","policies"):
        first=next((row for row in choices if row[-1]==family and counts.get(row[-2],0)<2),None)
        if first:
            take(first)
    for row in choices:
        take(row)
    return selected


def _read(url,own,domain,blocked,*,follow=False,linked=False):
    try:
        final,data=(fetch(url,blocked,read_seconds=3,allow_redirects=False) if linked else fetch(url,blocked,read_seconds=3))
        if linked and final!=url:
            return None
        if not research.safe_public_url(final) or research.hostname(final)!=research.hostname(url):
            return None
        soup=BeautifulSoup(data,"html.parser")
        if renderers.is_challenge(soup):
            return None
        if not own and _third_party_directory(final):
            return _directory_claim(soup,domain,final)
        facts,signals,names,numbers=inspect(soup,domain,own,page_url=final)
        if not own and _official_directory(final):
            if not _directory_match(soup,domain,final):
                return None
            # The listed URL independently supports a website association,
            # not the legal operator, registration, service or purchase safety.
            return {"source":"Government business directory","url":final,
                "facts":["The government-operated SuperGold directory lists this exact website as a business website. The listing does not verify the legal operator or guarantee shopping reliability."],
                "signals":["merchant_directory_match"]}
        registry_claims=business_registry.claims(soup,final) if own and research.hostname(final)==domain else {}
        authority_names=set()
        if not own and _official_record(final):
            legal=_structured_legal_names(soup,domain)|_official_mapped_names(soup,domain)
            operators=_corporate_operators(soup,domain,False,final)
            # Require an explicit corporate entity matched to the exact domain
            # on a company record. Mere news articles, index snippets, other
            # names, expired/historical relationships, and registration with no
            # website match may not create this signal.
            if not any("merchant_history"==flag for flag in signals):
                authority_names=legal|operators
            if len({business_registry.normal_name(n) for n in authority_names})==1:
                name=sorted(authority_names)[0]
                facts.append("An official company record associates "+name+" with this exact website.")
                signals=sorted(set(signals)|{"merchant_identity","merchant_domain_corroborated"})
                # The existing GLEIF exact-name lookup can cross-check this
                # corporate entity. No private address, personal records or
                # register identifiers are extracted from third-party pages.
                registry_claims={"ids":{},"names":[name]}
            elif len(authority_names)>1:
                signals=sorted(set(signals)|{"merchant_identity_conflict"})
                facts.append("The official company record reports conflicting corporate identities.")
                authority_names=set()
        if own and research.hostname(final)==domain and not registry_claims.get("names"):
            operator_names=_corporate_operators(soup,domain,True,final)
            if len({business_registry.normal_name(n) for n in operator_names})==1:
                registry_claims={**registry_claims,"names":[sorted(operator_names)[0]]}
        if facts and "merchant_history" in signals:
            date=soup.find("meta",property="article:published_time")
            stamp=date.get("content","") if date else ""
            if isinstance(stamp,str) and re.match(r"^\d{4}-\d{2}-\d{2}(?:T|$)",stamp):
                facts.append("Publisher publication date: "+stamp[:10]+". Historical reports may no longer be current.")
        # One discovered same-host corporate link, never a guessed path or
        # model-produced URL. Caller reserves its read in the global limit.
        if follow and not facts:
            for a in soup.find_all("a",href=True,limit=800):
                # Footer About navigation is allowed, but hidden links are not.
                if any(x.has_attr("hidden") or x.get("aria-hidden")=="true" or re.search(r"display\s*:\s*none|visibility\s*:\s*hidden",str(x.get("style","")),re.I) for x in (a,*a.parents) if hasattr(x,"has_attr")):
                    continue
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
    linked_marketplaces=marketplace_links(soup,final) if own else []
    if linked_marketplaces:
        facts.append("The retailer links its own marketplace storefront from this page; this is a separate buying channel.")
    if not facts and (numbers or registry_claims.get("ids") or registry_claims.get("names")):
        facts=["The page publishes a business name or registration identifier; it has not yet been independently confirmed."]
    if not facts:
        return None
    return {"source":"Merchant website disclosure" if own else "External merchant disclosure",
            "url":final,"facts":facts+["Published claims, not independent confirmation of ownership or reliability."],
            "signals":signals,"merchant_names":names,"merchant_nzbns":numbers,"_registry_claims":registry_claims,
            "merchant_source_level":"official_record" if authority_names else "retailer_disclosure" if own else "external_disclosure",
            "merchant_authority_names":sorted(authority_names),"_marketplace_links":linked_marketplaces}

def collect(url,blocked,settings,focus,allow_own,*,existing=(),actions_done=None):
    # Only configured fixed SearXNG. Never use paid Brave for additional
    # queries, send private paths/clues, or follow an AI-produced URL.
    if not searx.enabled(settings) or not research.safe_public_url(url):
        return []
    try:
        url=normalise(url,blocked)
    except (TypeError,ValueError):
        return []
    domain=research.hostname(url)
    aliases={"merchant_identity":"identity","merchant_policies":"policies","merchant_complaints":"complaints"}
    chosen=list(dict.fromkeys(aliases.get(name,name) for name in focus if isinstance(name,str)))
    chosen=[name for name in chosen if name in QUERIES][:3]
    if not chosen:
        return []
    # Include a mandatory refused-retailer publisher suffix in every external
    # fetch, so even a redirect cannot contact the rejected merchant or sibling
    # host. The public DNS-pinning fetcher enforces this on every hop.
    read_blocked=tuple(dict.fromkeys((*blocked,research.publisher(domain)))) if not allow_own else blocked
    batches=[]
    with ThreadPoolExecutor(max_workers=2) as pool:
        def query_text(name):
            if allow_own and name=="policies":
                return "site:"+domain+" "+QUERIES[name]
            return '"'+domain+'" '+QUERIES[name]
        def mark(name):
            if actions_done is not None and name not in actions_done:
                actions_done.append(name)
        initial=chosen[:2]
        queries=[query_text(name) for name in initial]
        futures=[pool.submit(research.query_links,q,blocked,settings) for q in queries]
        for name,task in zip(initial,futures):
            try:
                batches.append(task.result())
                mark(name)
            except Exception:
                pass
        if not batches:
            raise ValueError("Merchant search unavailable.")
        rows=[row for group in zip_longest(*batches) for row in group if row is not None]
        declared={name for row in existing if row.get("source","").startswith(("Retailer website","Merchant website disclosure"))
                  for name in row.get("merchant_names",[]) if business_registry.corporate_name(name)}
        operator=operator_hypothesis(rows,domain,blocked)
        narrowed=[]
        if operator:
            try:
                # Public, exact-domain hypothesis from the retailer's own
                # indexed legal page only; never treated as a verified claim.
                narrowed=research.query_links("site:"+operator+' "'+domain+'" about company',blocked,settings)
                mark("identity")
            except Exception:
                pass
        elif allow_own and domain.endswith(".nz") and len(declared)==1 and "identity" in chosen and not any(_official_record(row.get("url","")) for row in rows if isinstance(row.get("url"),str)):
            try:
                narrowed=research.query_links('"'+next(iter(declared))+'" (site:nzbn.govt.nz OR site:companies-register.companiesoffice.govt.nz OR site:checkbase.co.nz/company)',blocked,settings)
                mark("identity")
            except Exception:
                pass
        elif not allow_own and domain.endswith(".nz") and "identity" in chosen and not any(
                _official_directory(row.get("url","")) for row in rows if isinstance(row.get("url"),str)) and not any(
                    _source_family(link)=="identity" for link,own in candidate_rows(rows,domain,blocked,allow_own,existing=existing)):
            try:
                narrowed=research.query_links('"'+domain+'" site:supergold.govt.nz/offers',blocked,settings)
                mark("identity")
            except Exception:
                pass
        elif len(chosen)>2:
            # If an operator was not surfaced, use the one remaining query
            # for the optional third typed action. Otherwise the operator
            # follow-up is a higher-value use of the same bounded allowance.
            try:
                narrowed=research.query_links(query_text(chosen[2]),blocked,settings)
                mark(chosen[2])
            except Exception:
                pass
        elif len(queries)<3 and "identity" in chosen and not any(
                (LEGAL_TERMS.search(urlsplit(link).path) and own if allow_own else _source_family(link)=="identity")
                for link,own in candidate_rows(rows,domain,blocked,allow_own,existing=existing)):
            try:
                query=("site:"+domain+" terms conditions online sale company" if allow_own
                       else '"'+domain+'" corporate company register official website')
                narrowed=research.query_links(query,blocked,settings)
                mark("identity")
            except Exception:
                pass
        # A public domain directly named in the original shop's indexed
        # legal/about disclosure is itself a discovery lead. If the scoped
        # search missed its corporate pages, try only that host's homepage,
        # then an actual visible same-host About link within the read cap.
        # The relationship remains tentative until real page evidence.
        if operator and not any(research.hostname(link)==operator and not own
                                for link,own in candidate_rows(narrowed+rows,domain,blocked,allow_own,operator,existing=existing)):
            narrowed=[{"url":"https://"+operator+"/","title":"Possible corporate homepage",
                       "snippet":"Operator domain identified in the retailer's public index."}]+narrowed
        leads=candidate_rows(narrowed+rows,domain,blocked,allow_own,operator,existing=existing)
        # Prefer a surfaced direct corporate About page over a homepage. Only
        # if the homepage itself was discovered may we follow a same-host
        # visible About anchor; count it against our four-read ceiling.
        direct_about=any(operator and research.hostname(link)==operator and IDENTITY_PATH.search(urlsplit(link).path)
                         for link,_ in leads)
        if direct_about:
            leads=[(link,own) for link,own in leads if not
                   (research.hostname(link)==operator and urlsplit(link).path in ("","/"))]
        special=next((link for link,own in leads if operator and research.hostname(link)==operator
                      and not own and urlsplit(link).path in ("","/")),None)
        reserved=sum(len(row.get("_linked_disclosure_attempts",[])) for row in existing)
        remaining=max(0,4-min(2,reserved))
        if special and remaining>=2:
            ordinary=[(link,own) for link,own in leads if link!=special][:max(0,remaining-2)]
            reads=[pool.submit(_read,special,False,domain,read_blocked,follow=True)]
            reads.extend(pool.submit(_read,link,own,domain,read_blocked) for link,own in ordinary)
        else:
            reads=[pool.submit(_read,link,own,domain,read_blocked) for link,own in leads[:remaining]]
        found=[]
        directory_paths=set()
        for task in reads:
            result=task.result()
            if not result:
                continue
            if _official_directory(result.get("url","")):
                key=urlsplit(result["url"]).path.rstrip("/")
                if key in directory_paths:
                    continue
                directory_paths.add(key)
            found.append(result)
        if operator and not any("merchant_identity" in row.get("signals",[]) for row in found):
            for row in rows:
                if operator_hypothesis([row],domain,blocked)==operator:
                    found.append({"source":"Unverified merchant identity lead","url":row["url"],
                                  "facts":["A search index suggests a possible relationship with "+operator+". The underlying page was not verified."],
                                  "signals":[]})
                    break
        # A reachable original site can still serve legal pages that our
        # fetcher cannot read. Preserve one exact-site indexed terms link as a
        # useful manual check, never as evidence of identity or legitimacy.
        if allow_own and not any("merchant_identity" in row.get("signals",[]) for row in found):
            seen_urls={row.get("url") for row in found}
            legal=next((link for link,own in leads if own and research.hostname(link)==domain
                        and LEGAL_TERMS.search(urlsplit(link).path) and link not in seen_urls),None)
            if legal:
                found.append({"source":"Unverified merchant legal terms lead","url":legal,
                              "facts":["A search index lists a possible legal terms page on this shop's website. We could not read and verify the page; check its operator and terms yourself."],
                              "signals":[]})
        return found


def assessment(evidence):
    identity=[]; marketplace=[]; policies=[]; own_policies=[]; history=[]; names=set(); authority_names=set()
    corroborating=[]; registry=[]; conflict=False; read=set(); external=set()
    for row in evidence:
        signals=set(row.get("signals",[]))
        ident=row.get("id")
        if not ident or not signals.intersection({"merchant_identity","merchant_identity_conflict","merchant_marketplace","merchant_policies","registry_domain_match","merchant_history","merchant_domain_corroborated"}):
            continue
        host=research.hostname(row.get("url",""))
        read.add(research.publisher(host))
        if row.get("source") in ("External merchant disclosure","Third-party business directory"):
            external.add(research.publisher(host))
        if signals.intersection({"merchant_identity","merchant_identity_conflict","registry_domain_match","merchant_domain_corroborated"}):
            identity.append(ident)
            names.update(row.get("merchant_names",[]))
            conflict |= "merchant_identity_conflict" in signals
        if "merchant_domain_corroborated" in signals:
            corroborating.append(ident)
            authority_names.update(n for n in row.get("merchant_authority_names",[]) if business_registry.corporate_name(n))
        if "registry_domain_match" in signals:
            registry.append(ident)
        if "merchant_marketplace" in signals:
            marketplace.append(ident)
        if "merchant_policies" in signals:
            policies.append(ident)
            if row.get("source","").startswith(("Retailer website","Merchant website disclosure")):
                own_policies.append(ident)
        if "merchant_history" in signals:
            history.append(ident)
    conflict |= len({research.norm(n) for n in names})>1
    legal_names={business_registry.normal_name(n) for n in names|authority_names if business_registry.corporate_name(n)}
    conflict |= len(legal_names)>1
    source_level=("unknown" if conflict else "registry_linked" if registry else
                  "corroborated" if corroborating and authority_names else "reported" if identity else "unknown")
    # Keep the declared shop name visible. Where legal identity is independently
    # linked, prefer that legal name over a mere shop/brand label.
    if not conflict and authority_names:
        names=authority_names
    return {"identity":{"status":"conflicting" if conflict else ("reported" if identity else "unknown"),"names":sorted(names),"evidence_ids":identity,
                        "source_level":source_level,"corroborated":source_level in ("registry_linked","corroborated"),
                        "corroborating_evidence_ids":list(dict.fromkeys(registry+corroborating)) if not conflict else []},
            "marketplace":{"status":"reported" if marketplace else "unknown","evidence_ids":marketplace},
            "policies":{"status":"reported" if policies else "unknown","evidence_ids":own_policies or policies,
                        "source_level":"retailer" if own_policies else "external" if policies else "unknown"},
            "history":{"status":"reported" if history else "unknown","evidence_ids":history},
            "coverage":{"read_sources":len(read),"independent_sources":0,"external_sources":len(external),"registry_verified":False}}
