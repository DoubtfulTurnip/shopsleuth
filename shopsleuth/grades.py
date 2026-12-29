"""Evidence-bounded buying grades, not fraud probabilities or safety guarantees."""

LABELS = {
    "A": ("Strong supporting evidence", "Independent business, buyer terms and customer evidence are favourable; still check the purchase."),
    "B": ("Generally reassuring", "Useful independent evidence supports the shop, but important details still need checking."),
    "C": ("Mixed or limited evidence", "There is some useful information, but gaps or mixed experiences warrant caution."),
    "D": ("Significant concerns", "Important concerns need resolving before you buy."),
    "E": ("Serious warning", "A serious link, payment or product warning means you should pause and verify independently."),
    "F": ("Avoid this link", "A known-dangerous-link check flagged this exact address; do not open it or pay."),
}
UNRATED = ("Not enough information", "We could not establish enough reliable information to give this purchase a fair grade.")

def assess(shopping, evidence):
    """Grade strength and concerns across independent dimensions, never count snippets."""
    signals = {s for row in evidence for s in row.get("signals", [])}
    trust = shopping.get("trust", {})
    identity = trust.get("identity", {}).get("status")
    risk = trust.get("link_safety", {}).get("status")
    reviews = shopping.get("website", {})
    product = shopping.get("product", {})
    policies = shopping.get("merchant", {}).get("policies", {})
    score = reviews.get("score") if reviews.get("sources", 0) >= 2 else None
    product_score = product.get("score") if product.get("sources", 0) >= 2 else None
    single_low = any(row.get("kind") == "website" and isinstance(row.get("rating"), (int, float))
                     and row.get("rating") < 3 and row.get("count", 0) >= 10
                     for row in shopping.get("reviews", []))
    listing = product.get("listing") or {}
    context = listing.get("listing_context", {})
    missing_product = product.get("applicable") and (not listing or context.get("seller_conflict") or context.get("marketplace"))
    if product_score is not None and 50 <= product_score < 75:
        missing_product = True
    own_policy = policies.get("status") == "reported" and policies.get("source_level") == "retailer"
    recent_or_redirect = bool(signals & {"recent_domain", "redirected_host"})
    if risk == "known_threat" or "verified_threat" in signals:
        grade, confidence, fixed = "F", "High", True
    elif risk == "possible_concern" or signals & {"active_scan_concern", "unencrypted_page", "verified_product_recall"}:
        grade, confidence, fixed = "E", "Moderate", True
    elif identity == "conflicting" or signals & {"registry_registration_concern", "merchant_identity_conflict", "possible_product_recall"}:
        grade, confidence, fixed = "D", "Moderate", True
    elif (score is not None and score < 50) or (product_score is not None and product_score < 50):
        grade, confidence, fixed = "D", "Moderate" if (score is not None and score < 50 and reviews.get("confidence") == "Moderate") or (product_score is not None and product_score < 50 and product.get("confidence") == "Moderate") else "Low", False
    elif missing_product or recent_or_redirect or single_low or (score is not None and score < 75):
        if identity in ("corroborated", "reported") or score is not None or single_low:
            grade, confidence, fixed = "C", "Low", False
        else:
            grade, confidence, fixed = None, "Low", True
    elif identity == "corroborated" and own_policy and risk == "no_known_threat" and score is not None and score >= 90 and reviews.get("confidence") == "Moderate" and (not product.get("applicable") or product_score is not None and product_score >= 80):
        grade, confidence, fixed = "A", "Moderate", False
    elif identity == "corroborated" and score is not None and score >= 75 and reviews.get("confidence") == "Moderate" and risk == "no_known_threat":
        grade, confidence, fixed = "B", "Moderate", False
    elif identity == "corroborated" or (score is not None) or (identity == "reported" and own_policy):
        grade, confidence, fixed = "C", "Low", False
    else:
        grade, confidence, fixed = None, "Low", True
    label, meaning = LABELS.get(grade, UNRATED)
    # The AI may nuance an already-supported tier, never turn uncertainty
    # into a positive assessment or soften a concrete safety warning.
    allowed = [grade] if fixed and grade else [grade+"-",grade,grade+"+"] if grade else ["unrated"]
    return {"grade":grade,"label":label,"meaning":meaning,"confidence":confidence,
            "allowed":allowed,"basis":"evidence"}

def refine(base, commentary):
    result = {key:value for key,value in base.items() if key != "allowed"}
    proposed = (commentary or {}).get("grade")
    if result["grade"] and proposed in base["allowed"]:
        result["grade"] = proposed
        result["basis"] = "ai-assisted"
    return result


def breakdown(shopping,evidence):
    """Qualitative warning bars. No invented probabilities or cross-category inference."""
    signals={s for item in evidence for s in item.get("signals",[])}
    trust=shopping.get("trust",{})
    identity=trust.get("identity",{}).get("status")
    product=shopping.get("product",{})
    rows=[]
    def add(name,level,label):
        rows.append({"name":name,"level":level,"label":label})
    for name, provider, category in (("Malware","URLhaus active malware feed","malware"),
                                      ("Phishing","PhishTank verified phishing feed","social engineering")):
        relevant=[r for r in evidence if r.get("source") in (provider,"Google Web Risk")]
        matched=False; checked=False
        for row in relevant:
            facts=" ".join(row.get("facts",[]))
            if row.get("source")==provider:
                if "verified_threat" in row.get("signals",[]): matched=True
                elif "No exact link match" in facts: checked=True
            elif facts.startswith("The submitted URL matched:"):
                categories=facts.split(":",1)[1].strip().rstrip(".").split(", ")
                if category in categories or (name=="Malware" and "unwanted software" in categories): matched=True
                else: checked=True
            elif facts.startswith("The submitted URL did not match the threat categories checked."):
                checked=True
        add(name,"high" if matched else "low" if checked else "unknown",
            "Known match reported" if matched else "No known match" if checked else "Not checked")
    if identity=="conflicting" or signals & {"merchant_identity_conflict","registry_registration_concern"}:
        add("Shop / scam indicators","high","Business details conflict")
    elif signals & {"recent_domain","redirected_host","unencrypted_page","active_scan_concern"}:
        add("Shop / scam indicators","medium","Warning signs found")
    elif identity=="corroborated":
        add("Shop / scam indicators","low","Business details supported")
    else:
        add("Shop / scam indicators","unknown","Operator not confirmed")
    def rating(name,r,kind):
        score=r.get("score") if r.get("sources",0)>=2 else None
        one=None
        if score is None and r.get("sources")==1:
            one=next((row for row in shopping.get("reviews",[]) if row.get("kind")==kind and
                isinstance(row.get("rating"),(int,float)) and 0<=row["rating"]<=5 and row.get("count",0)>=10),None)
            if one: score=one["rating"]*20
        label="Too few independent ratings" if score is None else "Mostly positive" if score>=75 else "Mixed reviews" if score>=50 else "Mostly negative"
        add(name,"unknown" if score is None else "low" if score>=75 else "medium" if score>=50 else "high",
            "One source: "+label.lower() if one else label)
    rating("Customer experience",shopping.get("website",{}),"website")
    if product.get("applicable"):
        rating("Product reviews",product,"product")
        if "verified_product_recall" in signals: add("Product safety","high","Recall match reported")
        elif "possible_product_recall" in signals: add("Product safety","medium","Possible recall")
        elif "recall_lookup_completed" in signals: add("Product safety","low","No matching recall found")
        else: add("Product safety","unknown","Not checked")
    return rows
