"""Strict structured offer shipping and returns: published amounts, never checkout."""
from decimal import Decimal, InvalidOperation
from . import regions
import re

def _items(value,limit=8):
    rows=value if isinstance(value,list) else [value]
    return rows if len(rows)<=limit and all(isinstance(x,dict) for x in rows) else []

def _amount(value,currency):
    if (not isinstance(value,dict) or value.get("currency")!=currency or set(value)-{"@type","value","currency"}
            or value.get("@type","MonetaryAmount") not in ("MonetaryAmount","https://schema.org/MonetaryAmount","http://schema.org/MonetaryAmount")):
        return None
    raw=value.get("value")
    if isinstance(raw,bool) or not re.fullmatch(r"[0-9]{1,7}(?:[.][0-9]{1,2})?",str(raw)):
        return None
    try: return Decimal(str(raw))
    except InvalidOperation: return None

def _countries(details):
    result=set()
    for row in _items(details):
        if set(row)-{"@type","addressCountry"}: return set()
        raw=row.get("addressCountry")
        values=raw if isinstance(raw,list) else [raw]
        if len(values)>16: return set()
        for value in values:
            code=regions.country_code(value)
            if not code: return set()
            result.add(code)
    return result

def shipping_rates(offer,currency):
    """Only one unqualified country-wide rate; no guessing free shipping."""
    if any(key in offer for key in ("validForMemberTier","eligibleQuantity","eligibleTransactionVolume","eligibleCustomerType","priceSpecification","eligibleRegion","ineligibleRegion")):return {}
    rows=_items(offer.get("shippingDetails"))
    if not rows: return {}
    rates={}; uncertain=set()
    for row in rows:
        dest=_countries(row.get("shippingDestination"))
        # A region-bound conflicting rule suppresses the corresponding country.
        if not dest:
            raw=_items(row.get("shippingDestination"))
            blocked=set()
            for value in raw:
                country=value.get("addressCountry")
                code=regions.country_code(country)
                if code:blocked.add(code)
            if not blocked:return {}
            uncertain.update(blocked)
            continue
        rate=_amount(row.get("shippingRate"),currency)
        if (set(row)-{"@type","shippingDestination","shippingRate","deliveryTime","doesNotShip"}
                or row.get("doesNotShip",False) is not False or rate is None):
            uncertain.update(dest);continue
        for code in dest: rates.setdefault(code,set()).add(rate)
    return {code:format(next(iter(values)),".2f") for code,values in rates.items() if code not in uncertain and len(values)==1}

def published_return_days(offer,region):
    """Only an unambiguous finite purchase-return window explicitly for the market."""
    rows=_items(offer.get("hasMerchantReturnPolicy"))
    values=set()
    for row in rows:
        raw=row.get("applicableCountry")
        countries=raw if isinstance(raw,list) else [raw]
        if region not in {regions.country_code(value) for value in countries[:16]}: continue
        if (row.get("returnPolicyCategory") not in ("https://schema.org/MerchantReturnFiniteReturnWindow","MerchantReturnFiniteReturnWindow")
                or any(k in row for k in ("validForMemberTier","seasonalOverride","returnPolicySeasonalOverride","merchantReturnLink","itemCondition","customerRemorseReturnFees"))):
            return None
        days=row.get("merchantReturnDays")
        if isinstance(days,bool) or not str(days).isdigit() or not 0<int(days)<=365: return None
        values.add(int(days))
    return next(iter(values)) if len(values)==1 else None

def delivered(listing,region):
    currency=listing.get("currency")
    rate=listing.get("shipping_rates",{}).get(region)
    if (region=="WORLD" or not currency or listing.get("stock")!="InStock" or
            listing.get("condition")!="NewCondition" or not listing.get("price") or rate is None):
        return {}
    try:
        subtotal=Decimal(listing["price"]);shipping=Decimal(rate)
        if not all(x.is_finite() for x in (subtotal,shipping)) or subtotal<=0 or shipping<0:return {}
    except (ValueError,TypeError,InvalidOperation):return {}
    return {"shipping_rate":format(shipping,".2f"),"listed_delivery_total":format(subtotal+shipping,".2f")}

def compare_delivery(original,other,region):
    first,second=delivered(original,region),delivered(other,region)
    if not second: return {}
    if (not first or original.get("currency")!=other.get("currency") or
            original.get("seller_country")!=region or other.get("seller_country")!=region):
        return second
    saving=Decimal(first["listed_delivery_total"])-Decimal(second["listed_delivery_total"])
    return {**second,"delivery_comparison":"lower" if saving>0 else "higher" if saving<0 else "same",
            "delivery_saving":format(saving,".2f") if saving>0 else None}
