"""Separate website and exact-product reputation, not evidence-quality grades."""
import math

RATING_LABELS = {
    "A": ("Excellent reputation", "Published ratings are very positive."),
    "B": ("Good reputation", "Published ratings are generally positive."),
    "C": ("Mixed reputation", "Published ratings show mixed experiences."),
    "D": ("Poor reputation", "Published ratings suggest frequent negative experiences."),
    "E": ("Very poor reputation", "Published ratings are overwhelmingly negative."),
}
UNRATED = ("Not enough information", "We could not find relevant published ratings to give a fair grade.")


def _result(grade, label, meaning, *, confidence="Low", sources=0, fixed=True, score=None):
    return {"grade": grade, "label": label, "meaning": meaning, "confidence": confidence,
            "sources": sources, "score": score,
            "allowed": ([grade] if fixed else [grade+"-", grade, grade+"+"]) if grade else ["unrated"],
            "basis": "published ratings" if score is not None else "verified findings" if grade else "unrated"}


def _ratings(shopping, kind):
    """Use only independent attributed review records from the research pipeline."""
    rating = shopping.get(kind, {})
    score = rating.get("score")
    count = rating.get("sources", 0)
    if not isinstance(count, int) or count < 0:
        count = 0
    if count >= 2 and isinstance(score, (float, int)) and math.isfinite(score) and 0 <= score <= 100:
        return score, count, "Moderate" if rating.get("confidence") == "Moderate" else "Low"
    if count == 1:
        from .research import review_votes
        votes = [row for row in review_votes(shopping.get("reviews", []),kind) if row.get("kind") == kind
                 and isinstance(row.get("rating"), (int, float)) and math.isfinite(row["rating"])
                 and 0 <= row["rating"] <= 5 and isinstance(row.get("count"), int) and row["count"] >= 10
                 and row.get("source_host")]
        if votes:
            return votes[0]["rating"] * 20, 1, "Low"
    return None, count, "Low"


def _review_grade(shopping, kind):
    score, sources, confidence = _ratings(shopping, kind)
    if score is None:
        return _result(None, *UNRATED, sources=sources)
    grade = "A" if score >= 90 else "B" if score >= 75 else "C" if score >= 60 else "D" if score >= 40 else "E"
    label, meaning = RATING_LABELS[grade]
    return _result(grade, label, meaning, confidence=confidence, sources=sources, fixed=False, score=score)


def assess(shopping, evidence):
    """Assign actual reputation bands; confidence never changes the band."""
    signals = {s for row in evidence for s in row.get("signals", [])}
    trust = shopping.get("trust", {})
    risk = trust.get("link_safety", {}).get("status")
    identity = trust.get("identity", {}).get("status")
    website = _review_grade(shopping, "website")
    if risk == "known_threat" or "verified_threat" in signals:
        website = _result("F", "Dangerous link", "A verified threat source flagged this exact address; do not open it or pay.", confidence="High")
    elif risk == "possible_concern" or signals & {"active_scan_concern", "unencrypted_page"}:
        website = _result("E", "Serious security warning", "A security check raised a serious concern; verify the shop before paying.", confidence="Moderate", sources=website["sources"])
    elif identity == "conflicting" or signals & {"registry_registration_concern", "merchant_identity_conflict"}:
        grade = "E" if website["grade"] == "E" else "D"
        website = _result(grade, "Business details concerning", "Independent business details conflict or indicate a registration concern; verify the seller before paying.", confidence="Moderate", sources=website["sources"])
    product = None
    p = shopping.get("product", {})
    if p.get("applicable"):
        listing = p.get("listing")
        if not listing:
            product = _result(None, "Product not confirmed", "We could not identify the original item; related products are not rated in its place.")
        elif "verified_product_recall" in signals:
            product = _result("E", "Official recall warning", "The barcode appears in an official recall; batch or unit applicability is not established.", confidence="High")
        elif "possible_product_recall" in signals:
            product = _result("E", "Possible recall", "A possible recall needs checking against the exact model or batch.", confidence="Low")
        else:
            product = _review_grade(shopping, "product")
    return {"website": website, "product": product}


def allowed_fields(base):
    result = {"website_grade": base["website"]["allowed"]}
    if base["product"] is not None:
        result["product_grade"] = base["product"]["allowed"]
    return result


def refine(base, commentary):
    """AI may add nuance within each independently supported reputation band."""
    result = {}
    for kind, assessment in base.items():
        if assessment is None:
            result[kind] = None
            continue
        grade = {key:value for key,value in assessment.items() if key != "allowed"}
        proposed = (commentary or {}).get(kind + "_grade")
        if grade["grade"] and proposed in assessment["allowed"] and len(assessment["allowed"]) > 1:
            grade["grade"] = proposed
            grade["basis"] = "ai-assisted"
        result[kind] = grade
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
    elif signals & {"redirected_host","unencrypted_page","active_scan_concern"}:
        add("Shop / scam indicators","medium","Warning signs found")
    elif identity=="corroborated":
        add("Shop / scam indicators","low","Business details supported")
    else:
        add("Shop / scam indicators","unknown","Operator not confirmed")
    def rating(name,r,kind):
        score,count,_confidence = _ratings(shopping, kind)
        one = count == 1 and score is not None
        label="Too few independent ratings" if score is None else "Mostly positive" if score>=75 else "Mixed reviews" if score>=60 else "Mostly negative"
        add(name,"unknown" if score is None else "low" if score>=75 else "medium" if score>=60 else "high",
            "One source: "+label.lower() if one else label)
    rating("Customer experience",shopping.get("website",{}),"website")
    if product.get("applicable"):
        if not product.get("listing"):
            add("Product reviews","unknown","Original product not confirmed")
        else:
            rating("Product reviews",product,"product")
        if product.get("listing") and "verified_product_recall" in signals: add("Product safety","high","Barcode match; unit unconfirmed")
        elif product.get("listing") and "possible_product_recall" in signals: add("Product safety","medium","Possible recall")
        elif "recall_lookup_completed" in signals: add("Product safety","low","No matching recall found")
        else: add("Product safety","unknown","Not checked")
    return rows
