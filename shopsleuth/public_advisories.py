"""One bounded public consumer-regulator notice, never a current scam verdict."""
from datetime import datetime,date
import re
from urllib.parse import urlsplit
from bs4 import BeautifulSoup
from . import research, renderers, searx
from .fetch import fetch

REGULATORS={
    "comcom.govt.nz":("New Zealand Commerce Commission",r"/news-and-media/news-and-events/\d{4}/[a-z0-9-]+/?"),
    "accc.gov.au":("Australian Competition and Consumer Commission",r"/media-release/[a-z0-9-]+/?"),
    "ftc.gov":("US Federal Trade Commission",r"/news-events/news/press-releases/\d{4}/\d{2}/[a-z0-9-]+/?"),
    "gov.uk":("UK Competition and Markets Authority",r"/government/news/[a-z0-9-]+/?"),
}
TOPICS={
    "subscription billing":r"\b(?:subscriptions?|recurring billing|membership billing)\b",
    "delivery or fulfilment":r"\b(?:non-delivery|delivery|fulfilment|fulfillment|undelivered)\b",
    "refunds or returns":r"\b(?:refunds?|returns?|consumer guarantees)\b",
    "pricing or advertising":r"\b(?:pricing|advertising|misleading price|discounts?)\b",
}


HELP = {
    "NZ":("New Zealand Consumer Protection","https://www.consumerprotection.govt.nz/general-help/ways-to-buy-and-pay/online-shopping/report-a-scam"),
    "AU":("Australian Scamwatch","https://www.scamwatch.gov.au/stop-check-protect/what-to-do-if-youve-been-scammed"),
    "GB":("UK Government fraud guidance","https://www.gov.uk/report-suspicious-emails-websites-phishing"),
    "US":("US Federal Trade Commission","https://consumer.ftc.gov/articles/what-do-if-you-were-scammed"),
}

def consumer_help(region):
    selected=HELP.get(region)
    return {"name":selected[0],"url":selected[1],"region":region} if selected else None

def publication_date(main,text):
    """Accept only an explicitly published date or a labelled article time."""
    candidates=set()
    for node in main.find_all("time",limit=12):
        # Article metadata may separately mark update dates; never substitute.
        label=" ".join(str(node.get("itemprop","")).split()).casefold()
        preceding=" ".join(str(node.parent.get_text(" ",strip=True) if node.parent else "").split())[:120].lower()
        if "datepublished" not in label and not re.match(r"^published\b",preceding):continue
        value=node.get("datetime")
        try:
            if isinstance(value,str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:T[^ ]{1,25})?",value):
                candidates.add(date.fromisoformat(value[:10]))
        except ValueError:pass
    match=re.search(r"\bPublished\s*:?\s*(\d{1,2}\s+[A-Za-z]+\s+\d{4}|[A-Za-z]+\s+\d{1,2},\s*\d{4})\b",text,re.I)
    if match:
        for fmt in ("%d %B %Y","%B %d, %Y","%d %b %Y","%b %d, %Y"):
            try:candidates.add(datetime.strptime(match.group(1),fmt).date());break
            except ValueError:pass
    if len(candidates)==1:
        value=next(iter(candidates))
        if date(1995,1,1)<=value<=date.today():return value.isoformat()
    return None

def _provider(url):
    if not research.safe_public_url(url) or urlsplit(url).scheme!="https":
        return None
    entry=REGULATORS.get(research.hostname(url))
    if not entry or not re.fullmatch(entry[1],urlsplit(url).path):
        return None
    return entry[0]


def read(url,domain,blocked):
    domain=domain.lower().removeprefix("www.")
    provider=_provider(url)
    if not provider:
        return None
    deny=tuple(dict.fromkeys((*blocked,domain,research.publisher(domain))))
    try:
        url=research.normalise(url,deny)
        final,data=fetch(url,deny,read_seconds=3)
        final=research.normalise(final,deny)
        if _provider(final)!=provider or research.hostname(final)!=research.hostname(url):
            return None
        page=BeautifulSoup(data,"html.parser")
        if renderers.is_challenge(page):
            return None
        main=page.find("main") or page.find("article")
        if main is None:
            return None
        from .merchant import _paragraph
        heading=main.find("h1")
        title=_paragraph(heading) if heading else ""
        if not re.search(r"\bwarn(?:ed|ing)\b",title,re.I):
            return None
        # A regulator warning notice needs explicit issuance, exact domain,
        # and date in visible article content. Do not infer from a headline,
        # search result, another company name, or a legal allegation alone.
        paragraphs=[_paragraph(node) for node in main.find_all(("p","time","span"),limit=180)]
        text=" ".join(p for p in paragraphs if p)[:20000]
        exact=re.compile(r"(?<![a-z0-9.-])(?:www\.)?"+re.escape(domain)+r"(?![a-z0-9.-])",re.I)
        issued=re.compile(r"\b(?:issued|issue(?:s)?|sent) (?:a |the )?warning(?: letter)?\b",re.I)
        if not exact.search(text) or not issued.search(text):
            return None
        # The exact website must occur in the warning-issuance paragraph,
        # or its distinct brand name must appear in the visible headline.
        # A related-information link elsewhere in an unrelated news article
        # is not an enforcement notice about the submitted shop.
        brand=re.sub(r"[^a-z0-9]","",research.publisher(domain).split(".")[0].casefold())
        # Word boundaries avoid matching a longer, similarly named brand
        # while permitting spaces or hyphens in a domain-derived brand.
        headline_brand=(len(brand)>=5 and re.search(r"(?<![a-z0-9])"+r"[\s-]*".join(map(re.escape,brand))+r"(?![a-z0-9])",title,re.I))
        paragraph_link=any(exact.search(paragraph) and issued.search(paragraph) for paragraph in paragraphs)
        if not paragraph_link and not headline_brand:
            return None
        if research.hostname(final)=="gov.uk" and not re.search(r"Competition and Markets Authority|\bCMA\b",text,re.I):
            return None
        stamp=publication_date(main,text)
        if not stamp:return None
        topic=next((name for name,pattern in TOPICS.items() if re.search(pattern,title,re.I)),None)
        if topic is None:
            return None
        # This indicates reported corrective action only, not a current audit
        # or guarantee the practice cannot recur.
        corrected=bool(re.search(r"\b(?:stopped using pre-selected fields|stopped pre-selecting|ceased the practice|changed its practice)\b",text,re.I))
        facts=[f"{provider} published a warning on {stamp} about {topic} and explicitly identifies this website. This is a dated regulator warning, not a court verdict or a current threat finding."]
        if corrected:
            facts.append("The regulator reported that the practice was changed. Current conduct has not been independently verified.")
        return {"source":"Official consumer regulator notice","url":final,"facts":facts,
                "consumer_advisory":{"provider":provider,"date":stamp,"topic":topic,"remediation_reported":corrected}}
    except (ValueError,TypeError,OSError):
        return None


def collect(url,blocked,settings,region):
    if not research.safe_public_url(url) or not searx.enabled(settings):
        return []
    domain=research.hostname(url)
    host=("comcom.govt.nz" if domain.endswith(".nz") else "accc.gov.au" if domain.endswith(".au")
          else "gov.uk" if domain.endswith(".uk") else "ftc.gov" if domain.endswith(".us") else {"NZ":"comcom.govt.nz","AU":"accc.gov.au","GB":"gov.uk","US":"ftc.gov"}.get(region))
    if not host:
        return []
    try:
        rows=research.query_links('site:'+host+' "'+domain+'" consumer warning',blocked,settings)
        attempts=0;seen=set()
        for row in rows[:20]:
            link=row.get("url","")
            if link not in seen and research.hostname(link)==host and _provider(link):
                seen.add(link);attempts+=1
                result=read(link,domain,blocked)
                if result:return [result]
                if attempts>=2:break
    except (ValueError,TypeError,OSError):
        pass
    return []
