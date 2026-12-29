"""Short, source-specific fallback even when a model is unavailable."""
import math
from .research import publisher, clean

SOURCE_NAMES={"trustpilot.com":"Trustpilot","reviews.io":"REVIEWS.io","sitejabber.com":"Sitejabber",
              "productreview.com.au":"ProductReview","bbb.org":"BBB","consumer.org.nz":"Consumer NZ"}


def _review_sentence(shopping,kind):
    candidates={}
    for row in shopping.get("reviews",[]):
        if row.get("kind")!=kind:
            continue
        value,count,host=row.get("rating"),row.get("count"),row.get("source_host","")
        if not (isinstance(value,(int,float)) and math.isfinite(value) and 0<=value<=5
                and isinstance(count,int) and count>=10 and isinstance(host,str) and host):
            continue
        source=publisher(host)
        if source not in candidates:
            candidates[source]=(value,count,row)
    if not candidates:
        return ""
    # Highlight largest attributed publisher sample, not pool counts or
    # equate different platforms with a probability of shopping safely.
    source,(value,count,row)=max(candidates.items(),key=lambda pair:pair[1][1])
    label=SOURCE_NAMES.get(source,source)
    subject="this website" if kind=="website" else "this identified product"
    text=f"{label} publishes {value:.1f}/5 from {count:,} ratings or reviews for {subject}."
    others=[(name,data) for name,data in candidates.items() if name!=source]
    if others:
        other,(other_value,other_count,_)=max(others,key=lambda pair:pair[1][1])
        text+=f" {SOURCE_NAMES.get(other,other)} publishes {other_value:.1f}/5 from {other_count:,}; these are separate samples."
    elif row.get("topics"):
        allowed=("delivery","refunds","customer service","product description","availability")
        themes=[name for name in allowed if name in row["topics"]]
        if themes:
            text+=" Low-rated excerpts mention "+", ".join(themes[:3])+"."
    return text


def summary(shopping,evidence,assessment):
    """Explicit observations; never claim fraud, safety, or unconfirmed identity."""
    signals={signal for row in evidence for signal in row.get("signals",[])}
    website=assessment["website"]
    product=assessment.get("product")
    if website.get("grade")=="F":
        return "A verified threat source flagged this exact address. Do not open it or pay."
    if website.get("label")=="Serious security warning":
        return "A security check raised a serious concern about this website. Verify the shop independently before entering payment or login details."
    if product and product.get("label") in ("Recall match","Possible recall"):
        return "An official product recall matches this item. Read the recall notice before buying or using it." if product["label"]=="Recall match" else "A possible official recall needs checking against this item's exact model or batch."
    messages=[]
    review=_review_sentence(shopping,"website")
    if review:
        messages.append(review)
    market=next((row.get("marketplace_feedback") for row in evidence if row.get("marketplace_feedback")),None)
    if market and market.get("provider")=="Trade Me":
        percent=market.get("positive_percent")
        if isinstance(percent,(int,float)) and math.isfinite(percent) and 0<=percent<=100:
            messages.append(f"The retailer-linked Trade Me store shows {percent:g}% positive marketplace feedback; this is a different buying channel.")
    advisory=next((row.get("consumer_advisory") for row in evidence if row.get("consumer_advisory")),None)
    if advisory:
        messages.append(f'{advisory["provider"]} issued a {advisory["date"]} warning about {advisory["topic"]}.'+
                        (" The regulator reported a change to the practice." if advisory["remediation_reported"] else " Current conduct has not been established."))
    identity=shopping.get("trust",{}).get("identity",{}).get("status")
    if "redirected_host" in signals:
        messages.append("The link redirected to a different hostname; verify the intended shop.")
    elif "recent_domain" in signals:
        messages.append("The domain is reported as recently registered; verify who operates the shop.")
    if identity=="conflicting" or signals & {"registry_registration_concern","merchant_identity_conflict"}:
        messages.append("Published business details conflict or raise a registration concern.")
    elif product is not None:
        listing=shopping.get("product",{}).get("listing")
        if not listing:
            messages.append("The original product and price remain unconfirmed; other listings are leads, not verified savings.")
        else:
            product_review=_review_sentence(shopping,"product")
            if product_review:
                messages.append(product_review)
            elif not review:
                name=clean(listing.get("name"),100)
                messages.append("The retailer identifies "+name+". Independent feedback for this exact item remains incomplete." if name else "The original product was identified, but independent product feedback remains incomplete.")
            if shopping.get("offers") and not product_review:
                messages.append("A matching lower listed price was found elsewhere; compare the delivered cost.")
    elif identity=="corroborated":
        names=shopping.get("merchant",{}).get("identity",{}).get("names",[])
        name=clean(names[0],80) if len(names)==1 else ""
        messages.append(("Independent business records support "+name+" as the operator." if name else "Independent records support the shop's business identity.")+" That does not establish shopping reliability.")
    elif not market:
        messages.append("The current business operator remains unconfirmed.")
    if not messages:
        return "We could not find relevant independent reviews for this shop. Check the actual seller and payment protection before buying."
    # Prefer substantive observed data over generic reassurance; no report
    # body, raw review prose, source URLs or personal contact information.
    return " ".join(messages)[:800]
