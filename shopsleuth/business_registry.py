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
CHINA_REGISTER = "https://www.gsxt.gov.cn/index.html"
US_STATE_DIRECTORY = "https://www.sba.gov/counseling/launch-your-business/state-registration-lookup"
USCC_ALPHABET = "0123456789ABCDEFGHJKLMNPQRTUWXY"
USCC_WEIGHTS = (1,3,9,27,19,26,16,17,20,29,25,13,8,24,10,30,28)
STATE_APIS = {
    "us_ny": ("https://data.ny.gov/resource/n9v6-gdp6.json", "dos_id", "current_entity_name",
              "dos_id,current_entity_name,entity_type"),
    "us_co": ("https://data.colorado.gov/resource/4ykn-tg5h.json", "entityid", "entityname",
              "entityid,entityname,entitytype,entitystatus"),
}
STATE_APIS["us_tx"]=("https://data.texas.gov/resource/9cir-efmm.json",
    "secretary_of_state_sos_or_coa_file_number","taxpayer_name",
    "secretary_of_state_sos_or_coa_file_number,taxpayer_name,taxpayer_organizational_type,record_type_code,right_to_transact_business_code")
STATE_LABELS = {"ny":"us_ny","new york":"us_ny","co":"us_co","colorado":"us_co","tx":"us_tx","texas":"us_tx"}
LABELS = {"gleif": "Global LEI register", "companies_house": "UK Companies House",
          "abn": "Australian Business Register", "siren": "French public business register",
          "us_ny": "New York Department of State", "us_co": "Colorado Secretary of State", "us_tx": "Texas Comptroller of Public Accounts"}
LINKS = {"gleif": "https://www.gleif.org/en/lei-data/gleif-api/",
         "companies_house": "https://find-and-update.company-information.service.gov.uk/",
         "abn": "https://abr.business.gov.au/", "siren": "https://annuaire-entreprises.data.gouv.fr/",
         "us_ny": "https://data.ny.gov/Economic-Development/Active-Corporations-Beginning-1800/n9v6-gdp6",
         "us_co": "https://data.colorado.gov/Business/Business-Entities-in-Colorado/4ykn-tg5h",
         "us_tx": "https://data.texas.gov/dataset/Active-Franchise-Taxpayers/9cir-efmm"}
FIXTURES = {"gleif": "506700GE1G29325QX363", "companies_house": "00000006",
            "abn": "74172177893", "siren": "356000000", "us_ny":"4424185", "us_co":"19931114689", "us_tx":"0806762076"}
KEYS = {"companies_house": "COMPANIES_HOUSE_API_KEY", "abn": "ABN_LOOKUP_GUID"}

# Name queries use explicit corporate legal names, never arbitrary trading
# names, brand names, shopper hints, AI guesses or search-result snippets.
CORPORATE = re.compile(r"\b(?:limited|ltd[.]?|incorporated|inc[.]?|corporation|corp[.]?|"
    r"llc|l[.]l[.]c[.]?|llp|plc|gmbh|ag|bv|nv|sarl|sas|sasu|s[.]?a[.]?|s[.]?l[.]?|spa|srl|ab|oy|aps|"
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
    "uscc": re.compile(r"(?:\bUSCC|Unified Social Credit Code|统一社会信用代码)\s*[:：#-]?\s*([A-Z0-9]{18})(?![A-Z0-9])", re.I),
    "us_ny": re.compile(r"\b(?:New York|NYS)\s+(?:Department of State|DOS)\s*(?:ID|number|no[.]?)\s*[:#-]?\s*([0-9]{1,10})(?![0-9])", re.I),
    "us_tx": re.compile(r"\bTexas\s+(?:Secretary of State|SOS)\s*(?:file\s*)?(?:ID|number|no[.]?)\s*[:#-]?\s*([0-9]{10})(?![0-9])", re.I),
    "us_co": re.compile(r"\bColorado\s+(?:Secretary of State|SOS)\s*(?:entity\s*)?(?:ID|number|no[.]?)\s*[:#-]?\s*([0-9]{11})(?![0-9])", re.I),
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
    if name=="uscc":
        # GB 32100-2015: market-regulated enterprises only (91), not
        # individually operated businesses or other personal registrations.
        return (bool(re.fullmatch(r"91[0-9]{6}["+USCC_ALPHABET+r"]{10}",value))
                and USCC_ALPHABET[(31-sum(USCC_ALPHABET.index(c)*w for c,w in zip(value,USCC_WEIGHTS))%31)%31]==value[-1])
    if name=="us_ny":
        return bool(re.fullmatch(r"[1-9][0-9]{0,9}",value))
    if name=="us_tx":
        return bool(re.fullmatch(r"[0-9]{10}",value)) and int(value)>0
    if name=="us_co":
        return bool(re.fullmatch(r"[0-9]{11}",value))
    if name=="siren":
        return bool(re.fullmatch(r"\d{9}",value)) and sum(sum(map(int,str(int(c)*(2 if i%2 else 1)))) for i,c in enumerate(value))%10==0
    return False


def claims(soup,url):
    """Volatile claims from own-site structured organisation or legal text."""
    host=research.hostname(url)
    ids={name:set() for name in (*LABELS,"nzbn","uscc")}
    names,countries,us_states=set(),set(),set()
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
        if country=="US" and corporate_name(name):
            state=address.get("addressRegion")
            if isinstance(state,str) and len(state)<=40:
                us_states.add(STATE_LABELS.get(state.strip().casefold(),"unsupported"))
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
                        "siren":"siren","nzbn":"nzbn","new zealand business number":"nzbn",
                        "uscc":"uscc","unified social credit code":"uscc","统一社会信用代码":"uscc",
                        "new york dos id":"us_ny","nys dos id":"us_ny",
                        "colorado secretary of state entity id":"us_co","colorado sos entity id":"us_co",
                        "texas secretary of state file number":"us_tx","texas sos file number":"us_tx"}.get(label.casefold().strip())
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
    result={"ids":{name:sorted(values) for name,values in ids.items() if values},"names":sorted(names)}
    if us_states:
        result["us_states"]=sorted(us_states)
    if countries.intersection({"US","CN"}):
        result["registry_countries"]=sorted(countries.intersection({"US","CN"}))
    return result


def _state_request(name,number,advertised_name=None):
    url,id_field,name_field,fields=STATE_APIS[name]
    params={"$select":fields,"$limit":2}
    if number:
        if not valid_id(name,number):
            return None
        params[id_field]=number
    elif corporate_name(advertised_name):
        value=" ".join(advertised_name.split()).upper().replace("'","''")
        params["$where"]="upper("+name_field+")='"+value+"'"
    else:
        return None
    rows=provider_json(url,params=params,deadline=5,maximum=32*1024,array_response=True)
    if not isinstance(rows,list) or len(rows)!=1 or not isinstance(rows[0],dict):
        return None
    row=rows[0]
    if not valid_id(name,row.get(id_field)) or (number and row.get(id_field)!=number):
        return None
    if not number and normal_name(row.get(name_field))!=normal_name(advertised_name):
        return None
    return row


def _china_search(code):
    # Exact registration number from the merchant's own public disclosure.
    # GLEIF is NOT the complete government register.
    if not valid_id("uscc",code):
        return None
    data=provider_json(GLEIF_API,params={"filter[entity.registeredAs]":code,
        "filter[entity.legalAddress.country]":"CN","page[size]":10},deadline=5,maximum=512*1024)
    rows=data.get("data")
    if not isinstance(rows,list) or len(rows)!=1 or data.get("meta",{}).get("pagination",{}).get("total")!=1:
        return None
    row=rows[0]
    if not isinstance(row,dict):
        return None
    attrs=row.get("attributes",{})
    if not isinstance(attrs,dict) or not valid_id("gleif",row.get("id")) or attrs.get("lei")!=row["id"]:
        return None
    return attrs if _china_match(attrs,code) else None


def _china_match(data,code):
    entity=data.get("entity",{})
    return (isinstance(entity,dict) and entity.get("registeredAs")==code
            and entity.get("jurisdiction")=="CN"
            and entity.get("registeredAt",{}).get("id")=="RA000092")


def _request(name,number,key=None):
    if name in STATE_APIS:
        return _state_request(name,number)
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
    data=_request(name,FIXTURES[name],key)
    if name in STATE_APIS and (not data or not _record(name,data)):
        raise ValueError("No usable public corporate record returned.")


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
    if name=="us_ny":
        if data.get("entity_type") not in {"DOMESTIC BUSINESS CORPORATION","FOREIGN BUSINESS CORPORATION",
            "DOMESTIC LIMITED LIABILITY COMPANY","FOREIGN LIMITED LIABILITY COMPANY","DOMESTIC BENEFIT CORPORATION"}:
            return None
        company=data.get("current_entity_name")
        status="listed in the active corporations dataset"
    elif name=="us_co":
        if data.get("entitytype") not in {"DPC","FPC","DLLC","FLLC"}:
            return None
        company=data.get("entityname")
        status={"Good Standing":"good standing","Delinquent":"delinquent","Administratively Dissolved":"administratively dissolved",
                "Dissolved":"dissolved","Withdrawn":"withdrawn"}.get(data.get("entitystatus"))
    elif name=="us_tx":
        # Comptroller publication: corporate types only, SOS/COA file numbers,
        # never taxpayer identifiers, individual owners or Comptroller-only IDs.
        if data.get("taxpayer_organizational_type") not in {"C","CF","CI","CL","CT","L"} or data.get("record_type_code") not in {"U","V"}:
            return None
        company=data.get("taxpayer_name")
        status={"A":"active right to transact business in Texas", "D":"active; eligible for termination or withdrawal",
                "N":"right to transact forfeited","I":"franchise tax involuntarily ended",
                "U":"franchise tax not established"}.get(data.get("right_to_transact_business_code"))
    elif name=="companies_house":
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
    return (company,status) if (corporate_name(company) if name in STATE_APIS else normal_name(company)) and status else None


def lookup(name,number,advertised_name,key=None,reserve_security=None,*,china_code=None):
    if china_code is not None and (name!="gleif" or not valid_id("uscc",china_code)):
        return None
    if number is None and not (china_code or ((name=="gleif" or name in STATE_APIS) and corporate_name(advertised_name))):
        return None
    if number is not None and not valid_id(name,number):
        return None
    if reserve_security is not None and not reserve_security(name):
        raise SecurityAllowance()
    try:
        if name in STATE_APIS:
            data=_state_request(name,number,advertised_name)
        elif number:
            data=_request(name,number,key)
        elif china_code:
            data=_china_search(china_code)
        else:
            data=_gleif_search(advertised_name)
    except ProviderHTTPError as exc:
        if exc.status==404:
            return None
        raise
    if not data or (china_code and not _china_match(data,china_code)):
        return None
    record=_record(name,data)
    if not record:
        return {"source":LABELS[name],"url":LINKS[name],"signals":[],
                "facts":["A register entry was returned, but public corporate identity or status could not be confirmed."]}
    company,status=record
    if key and (key in company or base64.b64encode((key+":").encode("ascii")).decode("ascii") in company):
        return None
    if advertised_name and normal_name(company)!=normal_name(advertised_name):
        # Chinese legal names may legitimately differ from published English
        # translations. Compare only exact registry-provided alternate names.
        alternate=[]
        if china_code:
            entity=data.get("entity",{})
            for field in ("otherNames","transliteratedOtherNames"):
                rows=entity.get(field)
                if isinstance(rows,list):
                    alternate.extend(normal_name(row.get("name")) for row in rows[:30] if isinstance(row,dict))
        if normal_name(advertised_name) not in alternate:
            message=("The Chinese registration number matches a GLEIF record, but the published company name could not be matched exactly. Translations may differ; confirm the legal name before paying."
                     if china_code else "The register returned a different legal name from the shop's published legal name. Check the actual business before paying.")
            return {"source":LABELS[name],"url":LINKS[name],"signals":[],"facts":[message]}
    identifier=number or (data.get(STATE_APIS[name][1]) if name in STATE_APIS else data.get("lei"))
    fact=("The register lists "+company+" ("+identifier+"); status: "+status+"."
          if advertised_name else "The advertised registration identifier "+identifier+" is listed for "+company+"; status: "+status+".")
    if china_code:
        fact+=" The GLEIF record matches Chinese Unified Social Credit Code "+china_code+"."
    signals=["registry_record_found"]
    # A direct identifier with an explicit non-active corporate status merits
    # a caution, never a scam verdict or a claim about website ownership.
    if number and name in STATE_APIS and status in {"delinquent","administratively dissolved","dissolved","withdrawn",
            "right to transact forfeited","franchise tax involuntarily ended","active; eligible for termination or withdrawal"}:
        signals.append("registry_registration_concern")
    return {"source":LABELS[name],"url":LINKS[name],"signals":signals,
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
    us_states={n for c in claimed for n in c.get("us_states",[])}
    countries={n for c in claimed for n in c.get("registry_countries",[])}
    china_codes={n for c in claimed for n in c.get("ids",{}).get("uscc",[]) if valid_id("uscc",n)}
    configured,eligible=False,False
    for name in LABELS:
        key=provider_setting(KEYS[name],settings) if name in KEYS else None
        enabled=bool(key) if name in KEYS else bool((settings or {}).get(name))
        if not enabled:
            continue
        configured=True
        numbers={n for c in claimed for n in c.get("ids",{}).get(name,[]) if valid_id(name,n)}
        if len(numbers)>1 or len(unique_names)>1 or (name=="gleif" and len(china_codes)>1):
            gaps.append(LABELS[name]+": conflicting published business details; no lookup sent.")
            continue
        number=next(iter(numbers),None)
        china_code=next(iter(china_codes),None) if name=="gleif" else None
        if number is None and not (china_code or (advertised_name and
                (name=="gleif" or (name in STATE_APIS and us_states=={name})))):
            continue
        eligible=True
        try:
            row=lookup(name,number,advertised_name,key,reserve_security,**({"china_code":china_code} if china_code else {}))
            if row:
                result.append(row)
            else:
                gaps.append(LABELS[name]+": no unique matching record found; this does not indicate fraud.")
        except SecurityAllowance:
            gaps.append(LABELS[name]+": ShopSleuth allowance used; no request sent.")
        except Exception:
            gaps.append(LABELS[name]+": register lookup unavailable.")
    if configured and (china_codes or "CN" in countries):
        result.append({"source":"China national enterprise register","url":CHINA_REGISTER,"signals":[],"_reference_only":True,
            "facts":["China's official register can be searched using the published legal name or Unified Social Credit Code. ShopSleuth has not searched this register directly; the global LEI check covers only businesses in that database."]})
    if configured and "US" in countries and not any(row["source"] in {LABELS[name] for name in STATE_APIS} and row["signals"] for row in result):
        result.append({"source":"US state business registers","url":US_STATE_DIRECTORY,"signals":[],"_reference_only":True,
            "facts":["US company registrations are generally held by individual states. Use the official state directory if a direct lookup was not available. No state record is implied by this link."]})
    if configured and not eligible and not gaps:
        gaps.append("No exact business details were found for the enabled international registers. Not all businesses are covered.")
    return result,gaps
