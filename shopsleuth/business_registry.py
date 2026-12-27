"""Bounded official business-register checks, never proof of website ownership."""
import base64
import re
from urllib.parse import urlsplit

from . import nzbn, research, regions
from .db import SecurityAllowance
from .sources import ProviderHTTPError, provider_json, provider_setting

GLEIF_API = "https://api.gleif.org/api/v1/lei-records"
UK_API = "https://api.company-information.service.gov.uk/company/"
AU_API = "https://abr.business.gov.au/json/AbnDetails.aspx"
FR_API = "https://recherche-entreprises.api.gouv.fr/search"
LABELS = {"gleif": "Global LEI register", "companies_house": "UK Companies House",
          "abn": "Australian Business Register", "siren": "French public business register"}
LINKS = {"gleif": "https://www.gleif.org/en/lei-data/gleif-api/",
         "companies_house": "https://find-and-update.company-information.service.gov.uk/",
         "abn": "https://abr.business.gov.au/", "siren": "https://annuaire-entreprises.data.gouv.fr/"}
FIXTURES = {"gleif": "506700GE1G29325QX363", "companies_house": "00000006",
            "abn": "74172177893", "siren": "356000000"}
KEYS = {"companies_house": "COMPANIES_HOUSE_API_KEY", "abn": "ABN_LOOKUP_GUID"}

# Name queries use explicit corporate legal names, never arbitrary trading
# names, brand names, shopper hints, AI guesses or search-result snippets.
CORPORATE = re.compile(r"\b(?:limited|ltd[.]?|incorporated|inc[.]?|corporation|corp[.]?|"
    r"llc|llp|plc|gmbh|ag|bv|nv|sarl|sas|sasu|s[.]?a[.]?|s[.]?l[.]?|spa|srl|ab|oy|aps|"
    r"as|a/s|kabushiki kaisha)$|(?:株式会社|有限公司|有限会社|股份有限公司)$", re.I)
ORG_TYPES = {"Organization","LocalBusiness","Store","OnlineStore","Corporation"}
LEGAL_PATH = re.compile(r"(?:^|/)(?:about(?:[-_]us)?|terms(?:[-_][a-z-]+)?|"
                        r"legal(?:[-_][a-z-]+)?|company|contact(?:[-_]us)?|"
                        r"impressum|mentions[-_]legales)(?:[./]|$)", re.I)
PATTERNS = {
    "nzbn": re.compile(r"\b(?:NZBN|New Zealand Business Number)\s*[:#-]?\s*((?:\d[ ]?){12}\d)(?!\d)", re.I),
    "gleif": re.compile(r"\b(?:LEI(?:\s+code)?|Legal Entity Identifier)\s*[:#-]?\s*([A-Z0-9]{18}\d{2})(?![A-Z0-9])", re.I),
    "companies_house": re.compile(r"\b(?:Companies House(?:\s+(?:company|registration))?\s*(?:number|no[.]?)?|UK company(?:\s+registration)?\s*(?:number|no[.]?))\s*[:#-]?\s*((?:[A-Z]{2})?\d{6,8})(?![A-Z0-9])", re.I),
    "abn": re.compile(r"\b(?:ABN|Australian Business Number)\s*[:#-]?\s*(\d{2}\s?\d{3}\s?\d{3}\s?\d{3})(?!\d)", re.I),
    "siren": re.compile(r"\bSIREN\s*[:#-]?\s*(\d{3}\s?\d{3}\s?\d{3})(?!\d)", re.I),
}
UK_GENERIC = re.compile(r"\bcompany(?:\s+registration)?\s*(?:number|no[.]?)\s*[:#-]?\s*((?:[A-Z]{2})?\d{6,8})(?![A-Z0-9])", re.I)
UK_STATUSES = {"active":"active","dissolved":"dissolved","liquidation":"in liquidation",
    "receivership":"in receivership","administration":"in administration",
    "voluntary-arrangement":"voluntary arrangement","insolvency-proceedings":"insolvency proceedings",
    "converted-closed":"converted or closed","removed":"removed","closed":"closed",
    "registered":"registered","open":"open"}
UK_TYPES = {"ltd","plc","private-unlimited","private-unlimited-nsc",
    "private-limited-guarant-nsc","private-limited-guarant-nsc-limited-exemption",
    "private-limited-shares-section-30-exemption","llp"}
LEI_STATUS = {"ISSUED":"current","LAPSED":"not renewed","RETIRED":"retired",
              "ANNULLED":"annulled","MERGED":"merged","DUPLICATE":"duplicate"}


def normal_name(value):
    if not isinstance(value,str) or len(value)>128:
        return ""
    value=" ".join(value.split())
    if not value or not all(c.isalpha() or c.isdigit() or c in " .,&'()-/" for c in value):
        return ""
    return value.casefold() if not research.PRIVATE.search(value) else ""


def corporate_name(value):
    return bool(normal_name(value) and CORPORATE.search(value.strip()))


def valid_id(name,value):
    if not isinstance(value,str):
        return False
    if name=="nzbn":
        return nzbn.valid_number(value)
    if name=="gleif":
        if not re.fullmatch(r"[A-Z0-9]{18}[0-9]{2}",value):
            return False
        return int("".join(str(ord(c)-55) if c.isalpha() else c for c in value))%97==1
    if name=="companies_house":
        return bool(re.fullmatch(r"(?:\d{8}|(?:SC|NI|OC|SO|NC)\d{6})",value))
    if name=="abn":
        return bool(re.fullmatch(r"\d{11}",value)) and sum((int(d)-(i==0))*w for i,(d,w) in enumerate(zip(value,(10,1,3,5,7,9,11,13,15,17,19))))%89==0
    if name=="siren":
        return bool(re.fullmatch(r"\d{9}",value)) and sum(sum(map(int,str(int(c)*(2 if i%2 else 1)))) for i,c in enumerate(value))%10==0
    return False


def claims(soup,url):
    """Volatile claims from own-site structured organisation or legal text."""
    host=research.hostname(url)
    ids={name:set() for name in (*LABELS,"nzbn")}
    names,countries=set(),set()
    def add(name,value):
        if isinstance(value,str):
            value=re.sub(r"\s+","",value).upper()
            if valid_id(name,value):
                ids[name].add(value)
    for row in research.records(soup):
        target=row.get("url")
        if (not research.types(row)&ORG_TYPES or not isinstance(target,str)
                or not research.safe_public_url(target) or research.hostname(target)!=host):
            continue
        name=row.get("legalName")
        if corporate_name(name):
            names.add(" ".join(name.split()))
        address=row.get("address")
        country=regions.country_code(address.get("addressCountry")) if isinstance(address,dict) else ""
        if country:
            countries.add(country)
        add("gleif",row.get("leiCode"))
        identifiers=row.get("identifier")
        identifiers=identifiers if isinstance(identifiers,list) else [identifiers]
        for item in identifiers[:12]:
            if not isinstance(item,dict) or "PropertyValue" not in research.types(item):
                continue
            label=item.get("propertyID")
            if isinstance(label,str):
                mapped={"lei":"gleif","legal entity identifier":"gleif","companies house":"companies_house",
                        "uk company number":"companies_house","abn":"abn","australian business number":"abn",
                        "siren":"siren","nzbn":"nzbn","new zealand business number":"nzbn"}.get(label.casefold().strip())
                if mapped:
                    add(mapped,item.get("value"))
    path=urlsplit(url).path
    nodes=soup.find_all("footer",limit=8)
    if path in ("","/") or LEGAL_PATH.search(path):
        nodes+=soup.find_all(("p","li"),limit=150)
    for node in nodes:
        def hidden(tag):
            return any(parent.name in ("script","style","noscript","svg","nav")
                       or parent.has_attr("hidden") or parent.get("aria-hidden")=="true"
                       or re.search(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)",str(parent.get("style","")),re.I)
                       for parent in [tag,*tag.parents] if hasattr(parent,"has_attr"))
        if hidden(node):
            continue
        value=" ".join(t.strip() for t in node.find_all(string=True,limit=250)
                       if t.strip() and t.parent is not None and not hidden(t.parent))
        if not value or len(value)>1800:
            continue
        for name,pattern in PATTERNS.items():
            for number in pattern.findall(value):
                add(name,number)
        if host.endswith(".uk") or countries=={"GB"}:
            for number in UK_GENERIC.findall(value):
                add("companies_house",number)
    return {"ids":{name:sorted(values) for name,values in ids.items() if values},"names":sorted(names)}


def _request(name,number,key=None):
    if not valid_id(name,number):
        raise ValueError("Invalid register identifier.")
    if name=="gleif":
        data=provider_json(GLEIF_API+"/"+number,deadline=5,maximum=256*1024)["data"]
        if data.get("id")!=number or data.get("attributes",{}).get("lei")!=number:
            raise ValueError("Register record identifier did not match.")
        return data["attributes"]
    if name=="companies_house":
        if not isinstance(key,str) or not re.fullmatch(r"[!-~]{8,512}",key):
            raise ValueError("A Companies House API key is required.")
        auth=base64.b64encode((key+":").encode("ascii")).decode("ascii")
        data=provider_json(UK_API+number,headers={"Authorization":"Basic "+auth},deadline=5,maximum=256*1024)
        if data.get("company_number")!=number:
            raise ValueError("Register record identifier did not match.")
        return data
    if name=="abn":
        if not isinstance(key,str) or not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",key):
            raise ValueError("An ABN Lookup registration GUID is required.")
        data=provider_json(AU_API,params={"abn":number,"guid":key,"callback":"callback"},
                           jsonp_callback="callback",deadline=5,maximum=256*1024)
        if data.get("Message") or data.get("Abn")!=number:
            raise ValueError("ABN Lookup did not confirm the requested identifier.")
        return data
    data=provider_json(FR_API,params={"q":number,"per_page":2},deadline=5,maximum=256*1024)
    rows=data.get("results")
    if not isinstance(rows,list) or data.get("total_results")!=1 or len(rows)!=1 or rows[0].get("siren")!=number:
        raise ValueError("Register record identifier did not match.")
    return rows[0]


def _gleif_search(name):
    # API filter is not necessarily exact. Require a unique full legal name
    # in a complete bounded result set, never fuzzy or partial matching.
    data=provider_json(GLEIF_API,params={"filter[entity.legalName]":name,"page[size]":10},
                       deadline=5,maximum=512*1024)
    rows=data.get("data")
    if not isinstance(rows,list) or len(rows)>10 or data.get("meta",{}).get("pagination",{}).get("total")!=len(rows):
        return None
    matches=[]
    for row in rows:
        if not isinstance(row,dict):
            continue
        attrs=row.get("attributes",{})
        if (valid_id("gleif",row.get("id")) and attrs.get("lei")==row["id"]
                and normal_name(attrs.get("entity",{}).get("legalName",{}).get("name"))==normal_name(name)):
            matches.append(attrs)
    return matches[0] if len(matches)==1 else None


def probe(name,key=None):
    _request(name,FIXTURES[name],key)


def _record(name,data):
    """Only corporate names and fixed documented status; no personal data."""
    if name=="gleif":
        entity=data.get("entity",{})
        registration=data.get("registration",{})
        company=entity.get("legalName",{}).get("name")
        status=LEI_STATUS.get(registration.get("status"))
        active=entity.get("status")
        if (not corporate_name(company) or entity.get("category")!="GENERAL" or not status
                or active not in {"ACTIVE","INACTIVE"} or registration.get("corroborationLevel")!="FULLY_CORROBORATED"):
            return None
        return company,"entity "+active.lower()+"; LEI record "+status
    if name=="companies_house":
        if data.get("type") not in UK_TYPES or data.get("partial_data_available"):
            return None
        company,status=data.get("company_name"),UK_STATUSES.get(data.get("company_status"))
    elif name=="abn":
        if data.get("EntityTypeCode") not in {"PRV","PUB"}:
            return None
        company,status=data.get("EntityName"),{"Active":"active","Cancelled":"cancelled"}.get(data.get("AbnStatus"))
    else:
        if data.get("statut_diffusion")!="O" or not re.fullmatch(r"5\d{3}",str(data.get("nature_juridique"))):
            return None
        company,status=data.get("nom_raison_sociale"),{"A":"active","C":"ceased"}.get(data.get("etat_administratif"))
    return (company,status) if normal_name(company) and status else None


def lookup(name,number,advertised_name,key=None,reserve_security=None):
    if number is None and (name!="gleif" or not corporate_name(advertised_name)):
        return None
    if number is not None and not valid_id(name,number):
        return None
    if reserve_security is not None and not reserve_security(name):
        raise SecurityAllowance()
    try:
        data=_request(name,number,key) if number else _gleif_search(advertised_name)
    except ProviderHTTPError as exc:
        if exc.status==404:
            return None
        raise
    if not data:
        return None
    record=_record(name,data)
    if not record:
        return {"source":LABELS[name],"url":LINKS[name],"signals":[],
                "facts":["A register entry was returned, but public corporate identity or status could not be confirmed."]}
    company,status=record
    if key and (key in company or base64.b64encode((key+":").encode("ascii")).decode("ascii") in company):
        return None
    if advertised_name and normal_name(company)!=normal_name(advertised_name):
        return {"source":LABELS[name],"url":LINKS[name],"signals":[],
                "facts":["The register returned a different legal name from the shop's published legal name. Check the actual business before paying."]}
    identifier=number or data.get("lei")
    fact=("The register lists "+company+" ("+identifier+"); status: "+status+"."
          if advertised_name else "The advertised registration identifier "+identifier+" is listed for "+company+"; status: "+status+".")
    return {"source":LABELS[name],"url":LINKS[name],"signals":["registry_record_found"],
            "facts":[fact,"The register does not establish that this website belongs to the business. Registration alone does not establish shopping reliability."]}


def enabled_registers(settings):
    return {name for name in LABELS if (provider_setting(KEYS[name],settings)
            if name in KEYS else (settings or {}).get(name))}


def collect(evidence,settings,reserve_security):
    """One capped lookup per enabled register. Claims are never persisted."""
    claimed=[row.pop("_registry_claims",{}) for row in evidence]
    names={n for c in claimed for n in c.get("names",[]) if corporate_name(n)}
    unique_names={normal_name(n) for n in names}
    advertised_name=next(iter(names)) if len(unique_names)==1 else None
    result,gaps=[],[]
    configured,eligible=False,False
    for name in LABELS:
        key=provider_setting(KEYS[name],settings) if name in KEYS else None
        enabled=bool(key) if name in KEYS else bool((settings or {}).get(name))
        if not enabled:
            continue
        configured=True
        numbers={n for c in claimed for n in c.get("ids",{}).get(name,[]) if valid_id(name,n)}
        if len(numbers)>1 or len(unique_names)>1:
            gaps.append(LABELS[name]+": conflicting published business details; no lookup sent.")
            continue
        number=next(iter(numbers),None)
        if number is None and not (name=="gleif" and advertised_name):
            continue
        eligible=True
        try:
            row=lookup(name,number,advertised_name,key,reserve_security)
            if row:
                result.append(row)
            else:
                gaps.append(LABELS[name]+": no unique matching record found; this does not indicate fraud.")
        except SecurityAllowance:
            gaps.append(LABELS[name]+": ShopSleuth allowance used; no request sent.")
        except Exception:
            gaps.append(LABELS[name]+": register lookup unavailable.")
    if configured and not eligible and not gaps:
        gaps.append("No exact business details were found for the enabled international registers. Not all businesses are covered.")
    return result,gaps
