"""Decision-oriented buying advice, independent of reputation and certainty."""
def _result(level,label,reason):
    return {"level":level,"label":label,"reason":reason}


def assess(shopping,evidence,ratings):
    signals={signal for row in evidence for signal in row.get("signals",[])}
    trust=shopping.get("trust",{})
    risk=trust.get("link_safety",{}).get("status")
    identity=trust.get("identity",{}).get("status")
    website=ratings.get("website") or {}
    product=ratings.get("product") or {}
    listing=shopping.get("product",{}).get("listing")
    context=(listing or {}).get("listing_context",{})
    if risk=="known_threat" or "verified_threat" in signals:
        return _result("avoid","Avoid this link","A verified security source flagged the exact web address.")
    if risk=="possible_concern" or signals & {"active_scan_concern","unencrypted_page"}:
        return _result("caution","Check carefully","A security check raised a concern; verify the site before entering payment details.")
    if listing and "verified_product_recall" in signals:
        return _result("caution","Check recall before buying","An official recall names this barcode. Do not buy or use the item until you check the affected model, batch, serial, dates and country.")
    if listing and "possible_product_recall" in signals:
        return _result("caution","Check carefully","A possible recall needs checking against this item's model or batch.")
    if identity=="conflicting" or signals & {"registry_registration_concern","merchant_identity_conflict","redirected_host"}:
        return _result("caution","Check carefully","The website or business details need resolving before paying.")
    if context.get("seller_conflict"):
        return _result("caution","Check carefully","The item lists conflicting sellers; verify who will fulfil the order.")
    if (website.get("grade") or "")[:1] in ("D","E"):
        return _result("caution","Check carefully","Published customer experiences or business warnings raise concerns about the shop.")
    if (product.get("grade") or "")[:1] in ("D","E"):
        return _result("caution","Check carefully","Published feedback raises concerns about the identified product.")
    if (website.get("grade") or "")[:1]=="C":
        return _result("caution","Check carefully","Published customer experiences are mixed; check published reviews and buyer protection.")
    if (product.get("grade") or "")[:1]=="C":
        return _result("caution","Check carefully","Published product experiences are mixed; check whether the reported issues matter to you.")
    if shopping.get("product",{}).get("applicable") and not listing:
        return _result("unknown","Not enough information","The original product could not be confirmed.")
    merchant_marketplace=shopping.get("merchant",{}).get("marketplace",{}).get("status")=="reported"
    if context.get("marketplace") or (shopping.get("mode")=="merchant" and merchant_marketplace):
        return _result("unknown","Check the actual seller","Website reputation does not establish the marketplace seller's reliability.")
    def favourable(row):
        return (row.get("grade") or "")[:1] in ("A","B") and row.get("confidence") in ("Moderate","High")
    if risk=="no_known_threat" and identity=="corroborated" and favourable(website) and (not shopping.get("product",{}).get("applicable") or favourable(product)):
        return _result("normal","Use normal buying precautions","Available reviews and identity checks are favourable; compare seller, total cost and returns.")
    return _result("unknown","Not enough information","Available checks do not establish the shop or product's reliability.")
