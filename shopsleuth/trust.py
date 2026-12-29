"""Separate business identity, link threat checks and customer experience.

No score is a probability of safety. A corporate registration is a cross-check,
not evidence that a seller fulfils orders or that a marketplace seller is safe.
"""
import re
from .threat_feeds import LABELS


def assessment(evidence, merchant, customer_experience):
    identity=merchant.get("identity", {})
    registration=merchant.get("registration", {})
    identity_ids=list(identity.get("evidence_ids", []))
    registry_ids=[row["id"] for row in evidence if row.get("id")
                  and "registry_domain_match" in row.get("signals", [])]
    corroborated=bool(registry_ids or identity.get("corroborated"))
    corroborating=identity.get("corroborating_evidence_ids", [])
    if identity.get("status")=="conflicting":
        business={"status":"conflicting","label":"Business details conflict",
                  "detail":"Sources disagree about who operates this shop. Check the actual seller before buying."}
    elif corroborated:
        business={"status":"corroborated","label":"Business identity supported",
                  "detail":"Cross-checked sources support a connection to the shop. That does not guarantee the seller or purchase is reliable."}
    elif any("merchant_directory_match" in row.get("signals",[]) for row in evidence):
        business={"status":"reported","label":"Website listed by public authority",
                  "detail":"A government directory links to this website. The legal operator and reliability of the shop remain unconfirmed."}
        identity_ids.extend(row["id"] for row in evidence if row.get("id") and "merchant_directory_match" in row.get("signals",[]))
    elif identity.get("status")=="reported":
        business={"status":"reported","label":"Business details reported",
                  "detail":"A source names the business or reports a relationship. We could not independently confirm the operator."}
    elif any(row.get("source")=="Unverified merchant identity lead" for row in evidence):
        leads=[]
        for row in evidence:
            if row.get("source")!="Unverified merchant identity lead" or not row.get("id"):
                continue
            for fact in row.get("facts",[]):
                if not isinstance(fact,str):
                    continue
                found=re.fullmatch(r"A search index suggests a possible relationship with ([a-z0-9.-]{3,120})\. The underlying page was not verified\.",fact)
                if found and "." in found[1]:
                    leads.append((found[1],row["id"]))
        names={host for host,_ in leads}
        business={"status":"unknown","label":"Possible business connection" if len(names)==1 else "Current business not confirmed",
                  "detail":("A search index suggests a connection with "+next(iter(names))+
                            ", but we could not independently confirm the current operator. Check the actual seller before paying."
                            if len(names)==1 else "Search leads were not verified. We cannot confirm who operates this shop.")}
        identity_ids.extend(ident for _,ident in leads)
    elif merchant.get("history",{}).get("status")=="reported":
        business={"status":"unknown","label":"Current business not confirmed",
                  "detail":"Historical operating information was found; we could not confirm the current operator."}
        identity_ids.extend(merchant["history"].get("evidence_ids",[]))
    elif any(row.get("source")=="Unverified merchant legal terms lead" and row.get("id") for row in evidence):
        business={"status":"unknown","label":"Legal terms found, not confirmed",
                  "detail":"We found a possible legal terms page, but could not confirm the operator. Open the terms in Sources and checks before paying."}
        identity_ids.extend(row["id"] for row in evidence if row.get("source")=="Unverified merchant legal terms lead" and row.get("id"))
    elif registration.get("status")=="found":
        business={"status":"reported","label":"Business record found",
                  "detail":"A business is listed in a register, but the register did not confirm it operates this shop."}
        identity_ids.extend(registration.get("evidence_ids",[]))
    else:
        business={"status":"unknown","label":"Business identity not confirmed",
                  "detail":"We did not find enough information about who operates the shop. This is not evidence of a scam."}
    business["evidence_ids"]=list(dict.fromkeys(identity_ids+registry_ids+list(corroborating)))

    threat_ids=[row["id"] for row in evidence if row.get("id") and "verified_threat" in row.get("signals", [])]
    concern_ids=[row["id"] for row in evidence if row.get("id") and "active_scan_concern" in row.get("signals", [])]
    checked_ids=[row["id"] for row in evidence if row.get("id") and
                 (row.get("source") in {"Google Web Risk",*LABELS.values()}
                  or "active_scan_clear" in row.get("signals",[]))]
    if threat_ids:
        risk={"status":"known_threat","label":"Known threat reported",
              "detail":"A configured security source flagged this exact link; avoid opening or paying.","evidence_ids":threat_ids}
    elif concern_ids:
        risk={"status":"possible_concern","label":"Possible security concern",
              "detail":"A scan raised a concern. Verify independently before entering payment or login details.","evidence_ids":concern_ids}
    elif checked_ids:
        risk={"status":"no_known_threat","label":"No known threat reported",
              "detail":"The completed checks found no known threat. This does not establish that a purchase is safe.","evidence_ids":checked_ids}
    else:
        risk={"status":"unavailable","label":"Link safety not checked",
              "detail":"No applicable safety check completed. We cannot draw a conclusion.","evidence_ids":[]}
    # Preserve legacy score shape exactly, with explicit semantics.
    return {"identity":business,"link_safety":risk,"customer_experience":dict(customer_experience)}



def review_concern(shopping):
    rating=shopping.get("website",{})
    score=rating.get("score")
    if score is not None:
        return score<75
    # A single directly-read publisher can inform advice, but isn't a cross-
    # publisher score. Keep the limited source distinct from a safety verdict.
    from .research import review_votes
    votes=review_votes(shopping.get("reviews",[]),"website")
    # A legacy report may lack publisher metadata. Preserve its cautionary
    # advice, but do not use unassociated ratings to assign a new grade.
    if not votes:
        votes=shopping.get("reviews",[])
    rows=[r for r in votes if r.get("kind")=="website"
          and isinstance(r.get("rating"),(int,float)) and isinstance(r.get("count"),int)]
    return rating.get("sources")==1 and any(0<=r["rating"]<3.0 and r["count"]>=10 for r in rows)


def next_step(shopping, signals):
    """One practical next step based on verified evidence, not model judgement."""
    trust=shopping.get("trust", {})
    risk=trust.get("link_safety", {}).get("status")
    identity=trust.get("identity", {}).get("status")
    product=shopping.get("product", {})
    website=shopping.get("website", {})
    if risk=="known_threat" or "verified_threat" in signals:
        return "Do not open this link or pay. If you already paid, contact your payment provider."
    if risk=="possible_concern" or "active_scan_concern" in signals or "unencrypted_page" in signals:
        return "Do not enter payment or login details. Verify the shop through an independent source first."
    if {"verified_product_recall", "possible_product_recall"} & signals:
        return "Check the official recall notice against the exact product model or batch before buying or using it."
    if identity=="conflicting" or {"registry_registration_concern", "redirected_host", "recent_domain", "merchant_identity_conflict"} & signals:
        return "Verify the business name, intended website and actual seller independently before paying."
    if review_concern(shopping):
        return "Read published complaints about delivery and refunds. Check the seller's refund policy and use a payment method with buyer protection."
    if product.get("applicable") and not product.get("listing") and (shopping.get("listings") or shopping.get("possible_matches")):
        return "Verify the seller and returns first. Open possible matches and compare the exact model, pack size and delivered price."
    if identity!="corroborated":
        return "Before paying, verify who runs the shop and check its contact details and returns policy. Use a seller you can verify if unsure."
    if product.get("listing", {}) and product["listing"].get("stock")=="OutOfStock":
        return "The item is listed out of stock. Confirm availability before ordering or compare another seller."
    if product.get("score") is not None and product["score"]<50:
        return "Read recent reviews for this exact product and consider a different model if the reported problems matter to you."
    if shopping.get("offers"):
        return "Compare the matching item prices, delivery costs and refund terms before choosing a seller."
    listing=(product.get("listing") or {}).get("listing_context",{})
    if listing.get("seller_conflict"):
        return "Confirm the seller named at checkout and its return terms before paying."
    if listing.get("marketplace"):
        return "Check the named seller's delivery and return terms before paying."
    if shopping.get("mode")=="merchant" and shopping.get("merchant", {}).get("marketplace", {}).get("status")=="reported":
        return "If you choose a marketplace item, check the seller and their return terms before paying."
    if risk=="unavailable":
        return "Verify the shop address and use a payment method with buyer protection; the link safety check did not complete."
    return "Check the final price, delivery and refund terms. The business identity is supported, but no check guarantees a safe purchase."
