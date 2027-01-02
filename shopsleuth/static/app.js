const form = document.querySelector("#investigate");
const status = document.querySelector("#status");
const panel = document.querySelector("#progress-panel");
const report = document.querySelector("#report");
let refreshNext = false;
const csrf = document.querySelector('meta[name="csrf-token"]').content;

function append(parent, tag, text, className) {
  const element = document.createElement(tag);
  if (text) element.textContent = text;
  if (className) element.className = className;
  parent.append(element);
  return element;
}

function showProgress(state, title, detail, hostname) {
  if (!panel || !status) return;
  if (!panel.hidden && panel.dataset.state === state && status.textContent.includes(title) && panel.dataset.detail === detail) return;
  panel.dataset.detail = detail;
  panel.dataset.state = state;
  const runtime = document.querySelector("#check-runtime");
  if (runtime) runtime.hidden = !["starting", "queued", "running", "waiting"].includes(state);
  panel.hidden = false;
  const content = document.createDocumentFragment();
  append(content, "strong", title);
  if (hostname) append(content, "span", hostname, "progress-site");
  if (detail) append(content, "p", detail);
  if (state === "done") {
    const link = append(content, "a", "View report", "report-jump");
    link.href = "#headline";
    link.addEventListener("click", () => document.querySelector("#headline")?.focus({preventScroll: true}));
  }
  status.replaceChildren(content);
}

function safeEvidenceLink(parent, text, url) {
  try {
    const target = new URL(url);
    if (["http:", "https:"].includes(target.protocol) && !target.username && !target.password) {
      const link = append(parent, "a", text);
      link.href = target.href;
      link.rel = "noreferrer noopener";
      link.target = "_blank";
      return link;
    }
  } catch (_) {}
  return append(parent, "span", text);
}

function disclosure(parent, title) {
  const details = append(parent, "details", "", "report-disclosure");
  append(details, "summary", title);
  return append(details, "div", "", "disclosure-content");
}

function money(currency, amount) {
  const number = Number(amount);
  if (typeof currency !== "string" || !/^[A-Z]{3}$/.test(currency) ||
      amount === null || amount === "" || !Number.isFinite(number) || number < 0)
    return String(currency || "") + " " + String(amount || "");
  try {
    return new Intl.NumberFormat("en-NZ", {style:"currency", currency, currencyDisplay:"code"})
      .format(number).replace(/\u00a0/g, " ");
  } catch (_) {
    return currency + " " + amount;
  }
}

function deliveryDetails(parent,row,original,compact=false) {
  if(row?.listed_delivery_total && row.currency && row.shipping_rate!==undefined) {
    append(parent,"small","Item + listed delivery: "+money(row.currency,row.listed_delivery_total));
    if(row.delivery_comparison==="lower") append(parent,"strong","Subtotal saving "+money(row.currency,row.delivery_saving),"value-saving");
    else if(row.delivery_comparison==="higher") append(parent,"small","Published item + delivery costs more than the original.");
    else if(row.delivery_comparison==="same") append(parent,"small","Published item + delivery costs the same.");
    if(!compact) append(parent,"small","Taxes, duties and checkout total not verified.");
  } else if(row?.listed_saving && original) append(parent,"small","Delivery cost not confirmed.");
  if(!compact && Number.isInteger(row?.return_days)) append(parent,"small","Seller lists "+row.return_days+" days for returns in this shopping country; check conditions.");
}

function bestAlternative(parent, shopping) {
  const original = shopping.product?.listing;
  if (!original || !original.currency || !Number.isFinite(Number(original.price))) return;
  const candidates = (Array.isArray(shopping.listings) ? shopping.listings : shopping.offers || [])
    .filter(row => row.currency === original.currency && Number.isFinite(Number(row.price)) &&
      Number(row.price) > 0 && Number(row.price) < Number(original.price) &&
      Number(row.listed_saving || row.saving) > 0 && row.stock !== "OutOfStock" && !["higher","same"].includes(row.delivery_comparison));
  if (!candidates.length) return;
  // Local matching listings are preferred, not compared across currencies.
  const local = shopping.region !== "WORLD" ? candidates.filter(row => row.region === "local") : [];
  const best = [...(local.length ? local : candidates)].sort((a,b) => Number(a.price)-Number(b.price))[0];
  const section = append(parent, "section", "", "best-alternative");
  append(section, "h3", local.length ? "Lowest matching local price we found" : "Lower-priced matching listing");
  const row = append(section, "div", "", "best-alternative-price");
  append(row, "strong", money(best.currency, best.price));
  append(row, "span", "Listed saving " + money(best.currency, best.listed_saving || best.saving));
  const link = safeEvidenceLink(section, "View listing at " + best.retailer, best.url);
  link.classList.add("button", "secondary");
  deliveryDetails(section,best,original);
  return true;
}

function regionalListings(parent, shopping, priceApplicable = true) {
  const section = append(parent, "section", "", "shopping-list");
  append(section, "h3", priceApplicable ? "Alternative listings by country" : "Possible product references by country");
  if (!priceApplicable) append(section, "p", "The original product was not verified. These are research leads, not confirmed cheaper or identical items.");
  const marketMessages = {
    seller: "Shopping country detected from the seller's listed country: ",
    candidate_domain: "Search market inferred from the original public website country domain; product not confirmed: ",
    currency_domain: "Shopping country estimated from the listed currency and website: ",
    currency: "Shopping country estimated from the listed currency: ",
    domain: "Shopping country estimated from the website's country domain: ",
    locale: "Shopping country estimated from the listing's declared locale: ",
    domain_unverified: "Shopping market estimated from the website country domain; listing not verified: "
  };
  const worldwideMessage = shopping.region_source === "conflict" ?
    "The listing gives conflicting country clues. Searching worldwide instead." :
    shopping.region_source === "unknown" ?
      "Not enough information to estimate a shopping country. Searching worldwide instead." :
      "Worldwide search. Choose a shopping country to separate local results.";
  append(section, "p", shopping.region === "WORLD" ? worldwideMessage :
      ((marketMessages[shopping.region_source] || "Shopping in ") + shopping.region_name + "."));
  if (shopping.seller_country) append(section, "p", "The submitted listing's seller reports " + shopping.seller_country + ".");
  append(section, "small", priceApplicable ?
    "A shopping country is not proof of stock, product origin or delivery. Alternative seller countries are shown only when listed by the seller." :
    "Groups use the seller's listed country or the estimated listing market. Seller location, stock and delivery may not be confirmed.");
  const groups = shopping.region === "WORLD" ? [["worldwide","Worldwide sellers"],["unknown","Seller country not confirmed"]] :
    [["local","In " + shopping.region_name],["worldwide","Other countries"],["unknown","Seller country not confirmed"]];
  for (const [key,title] of groups) {
    const group = append(section, "div", "", "shopping-market");
    append(group, "h4", !priceApplicable && key === "local" ? "Listings for " + shopping.region_name : title);
    const rows = shopping.listings.filter(item => item.region === key);
    const leads = shopping.possible_matches.filter(item => (item.region || "unknown") === key);
    if (!rows.length && !leads.length) append(group, "p", "No matching listing verified in this group.");
    for (const offer of rows) {
      const row = append(group, "article", "", "shopping-row");
      safeEvidenceLink(row, offer.retailer, offer.url);
      if (!priceApplicable) append(row, "small", offer.name || "Independent product listing");
      append(row, "strong", (priceApplicable ? "Matching product" : "Possible product reference") + (offer.price && offer.currency ? " · " + money(offer.currency, offer.price) : " · Price not confirmed"));
      if (!priceApplicable && candidateVariant(offer)) append(row, "small", candidateVariant(offer));
      if (!priceApplicable) append(row, "small", candidateLocation(offer));
      else if (offer.seller_country) append(row, "small", "Seller lists " + offer.seller_country);
      if (priceApplicable && offer.listed_saving) append(row, "small", "Listed item price lower by " + money(offer.currency, offer.listed_saving) + " (not including shipping)");
      if (offer.stock === "OutOfStock") append(row, "small", "Listed as out of stock");
      append(row, "small", offer.delivery_listed ? "Delivery to your chosen country is listed. Check at checkout." : "Delivery to your chosen country and total cost are not confirmed.");
      deliveryDetails(row,offer,shopping.product?.listing);
      append(row, "small", offer.note);
    }
    for (const match of leads) {
      const row = append(group, "article", "", "shopping-row");
      safeEvidenceLink(row, match.retailer, match.url);
      append(row, "strong", priceApplicable ? "Possible similar or shared-model product" : (match.title || "Possible product reference"));
      if (!priceApplicable) append(row, "small", candidateLocation(match));
      else if (match.seller_country) append(row, "small", "Seller lists " + match.seller_country);
      append(row, "small", match.reason);
      append(row, "small", "Not verified identical, cheaper or a dropshipping source.");
    }
  }
}

function evidenceCitations(parent, ids, evidence) {
  const known = new Set(evidence.map(item => item.id));
  const valid = Array.isArray(ids) ? [...new Set(ids)].filter(id => typeof id === "string" && /^E\d+$/.test(id) && known.has(id)) : [];
  if (!valid.length) return;
  const links = append(parent, "span", "", "research-citations");
  for (const id of valid) {
    const source = evidence.find(item => item.id === id);
    const name = source?.source || "Source";
    const link = append(links, "a", name);
    link.href = "#evidence-" + id;
    link.setAttribute("aria-label", "View source: " + name);
    link.addEventListener("click", () => {
      const details = report.querySelector(".shopping-details");
      if (details) details.open = true;
    });
  }
}

function merchantContext(parent, merchant, evidence, trustIdentity) {
  if (!merchant || typeof merchant !== "object") return;
  const section = append(parent, "section", "", "research-context");
  append(section, "h3", "Who is behind the shop?");
  const fields = append(section, "dl");
  const identity = merchant.identity || {};
  const identityNames = Array.isArray(identity.names) ? identity.names.filter(name => typeof name === "string").slice(0, 6) : [];
  const quotes = ids => {
    const row = evidence.find(item => ids?.includes(item.id) && Array.isArray(item.facts));
    const claim = row?.facts.find(fact => /Published (relationship claim|buyer-protection or returns information):|Third-party organization name claim:/.test(fact));
    return claim ? " “" + claim.split(": ").slice(1).join(": ") + "”" : "";
  };
  const data = [
    ["Business identity", trustIdentity?.status === "corroborated" && typeof trustIdentity.detail === "string" ?
      trustIdentity.label + ". " + trustIdentity.detail : identity.status === "conflicting" ? "Sources report conflicting business identities. Verify the business before paying." :
      identity.status === "reported" ? (identityNames.length ? "Published business name: " + identityNames.join(", ") + ". Not independently confirmed." : "A source reports a relationship or registration; the business name is not confirmed." + quotes(identity.evidence_ids)) :
        "No business identity confirmed.", identity.evidence_ids],
    ["Marketplace sellers", merchant.marketplace?.status === "reported" ?
      "Marketplace sales are reported for this website. That does not establish who sells this item." :
      "It is not confirmed whether the platform has third-party sellers.", merchant.marketplace?.evidence_ids],
    ["Returns and buyer protection", merchant.policies?.status === "reported" ?
      "A source reports policy information. Check which terms apply to your purchase." + (merchant.policies?.source_level === "retailer" ? quotes(merchant.policies?.evidence_ids) : " An external source is not confirmation of the shop’s current terms.") : "Returns or buyer protection terms could not be verified.", merchant.policies?.evidence_ids]
  ];
  for (const [label, text, ids] of data) {
    const row = append(fields, "div");
    append(row, "dt", label);
    const dd = append(row, "dd", text);
    evidenceCitations(dd, ids, evidence);
  }
  const coverage = merchant.coverage || {};
  if (coverage.read_sources) {
    append(section, "small", coverage.read_sources + " source(s) read" +
      (coverage.external_sources ? " · " + coverage.external_sources + " external disclosure(s)" : "") +
      (coverage.independent_sources ? " · " + coverage.independent_sources + " published rating source(s)" : ""));
  }
  const registration = merchant.registration?.evidence_ids || [];
  const registryNote = append(section, "small", coverage.registry_verified ?
    "Business register lists this website. Registration is not a guarantee of reliability." :
    registration.length ? "Business registration record found. We could not confirm the website belongs to that business." :
    merchant.registration?.status === "not_enabled" ? "Business register checks are not enabled." :
    merchant.registration?.status === "unavailable" ? "An enabled business register could not be reached." :
    merchant.registration?.status === "unconfirmed" ? "A register returned information, but the business or its website could not be confirmed." :
    merchant.registration?.status === "no_match" ? "No matching register record found. This does not mean the business is fraudulent." :
    merchant.registration?.status === "limited" ? "The configured register allowance has been reached." :
    merchant.registration?.status === "conflicting" ? "Published business details conflict, so we did not search the register." :
    merchant.registration?.status === "no_eligible_details" ? "The sources did not provide enough exact details to search the enabled registers." :
    "Business registration could not be confirmed. Not all businesses are covered by the available registers.");
  evidenceCitations(registryNote, registration, evidence);
}

// These checks describe distinct things. Review ratings must never be interpreted
// as an identity or security score, even for reports saved by older versions.
function trustDimensions(shopping, evidence) {
  const merchant = shopping.merchant || {};
  const identity = merchant.identity || {};
  const names = Array.isArray(identity.names) ? identity.names.filter(n => typeof n === "string").slice(0, 3) : [];
  const signals = new Set(evidence.flatMap(row => Array.isArray(row.signals) ? row.signals : []));
  const safety = shopping.website?.safety || "";
  let business = {status: "unknown", label: "Operator not confirmed",
    detail: "We could not confirm who runs this shop. Missing information does not prove fraud."};
  if (identity.status === "conflicting" || signals.has("merchant_identity_conflict")) {
    business = {status: "conflicting", label: "Conflicting business details",
      detail: "Check which business actually operates the website before paying."};
  } else if (merchant.coverage?.registry_verified || signals.has("registry_domain_match")) {
    business = {status: "corroborated", label: "Website listed in a business register",
      detail: "A public register links the website to a business. This does not guarantee safe shopping."};
  } else if (identity.status === "reported") {
    business = {status: "reported", label: names.length ? "Business name reported" : "Business relationship reported",
      detail: (names.length ? names.join(", ") + ". " : "") + "The current operator is not independently confirmed."};
  } else if (merchant.history?.status === "reported") {
    business = {status: "reported", label: "Historical information only",
      detail: "Past operating or ownership information was found. The current operator is not confirmed."};
  }
  let link = {status: "unavailable", label: "Link check unavailable",
    detail: "No completed security check was reported. This does not mean the link is unsafe."};
  if (signals.has("verified_threat") || safety === "Known threat reported") {
    link = {status:"known_threat", label:"Threat reported", detail:"A configured threat source reported this link. Avoid opening it or paying."};
  } else if (signals.has("active_scan_concern") || safety === "Possible security concern reported") {
    link = {status:"possible_concern", label:"Possible security concern", detail:"Check the shop independently before entering personal or payment details."};
  } else if (/^No (known )?threat reported/.test(safety)) {
    link = {status:"no_known_threat", label:"No threat reported", detail:"The sources checked did not report a threat. This does not establish safety."};
  }
  const trust = shopping.trust || {};
  function supplied(value, fallback, allowed) {
    return value && allowed.includes(value.status) && typeof value.label === "string" && value.label &&
      typeof value.detail === "string" && value.detail ? value : fallback;
  }
  return {
    identity: business.status === "conflicting" ? business :
      supplied(trust.identity, business, ["corroborated", "reported", "conflicting", "unknown"]),
    link: ["known_threat","possible_concern"].includes(link.status) ? link :
      supplied(trust.link_safety, link, ["known_threat", "possible_concern", "no_known_threat", "unavailable"])
  };
}

function trustOverview(parent, shopping, evidence, detailsParent) {
  const {identity, link} = trustDimensions(shopping, evidence);
  const checks = append(parent, "section", "", "trust-overview");
  checks.setAttribute("aria-label", "Business identity and link safety");
  for (const [label, check] of [["Business identity", identity], ["Link safety check", link]]) {
    const item = append(checks, "section", "", "trust-check");
    item.dataset.status = check.status;
    append(item, "h3", label);
    append(item, "strong", check.label, "trust-label");
    if (["known_threat","possible_concern","conflicting"].includes(check.status))
      append(item, "p", check.detail, "trust-detail");
    else if (check.status === "no_known_threat")
      append(item, "small", "Not a safety guarantee.");
    if (detailsParent) append(detailsParent, "p", label + ": " + check.detail);
  }
}

function reviewCard(cards, rating, title) {
  rating = rating || {};
  const card = append(cards, "section", "", "shopping-card review-card");
  append(card, "h3", title);
  const count = Number.isInteger(rating.sources) && rating.sources > 0 ? rating.sources : 0;
  const scored = Number.isFinite(rating.score) && rating.score >= 0 && rating.score <= 100 && count >= 2;
  const published = rating.listing?.published_rating;
  const retailerRating = Number.isFinite(published?.rating) && published.rating >= 0 && published.rating <= 5 &&
    Number.isInteger(published.count) && published.count > 0;
  if (scored) {
    // Familiar five-point review scale, not a risk/legitimacy percentage.
    // The backend supplies a rounded /100 value.
    const display = (Math.round(rating.score / 2) / 10).toFixed(1);
    append(card, "strong", display + "/5", "shopping-score");
    append(card, "p", rating.label, "shopping-label");
    append(card, "p", count + " published rating sources.", "review-source-count");
  } else if (retailerRating && count === 0) {
    append(card, "strong", published.rating.toFixed(1) + "/5", "shopping-score");
    append(card, "p", "Retailer-reported rating", "shopping-label");
    append(card, "p", published.count + " shop ratings; not independently verified.", "review-source-count");
  } else {
    append(card, "strong", count === 1 ? "One rating source" : "Not enough reviews", "review-unrated");
    if (count === 1) append(card, "p", rating.detail);
  }
  return card;
}

function candidateVariant(row) {
  const variants = row.variants && typeof row.variants === "object" ? row.variants : {};
  const details = ["color", "size", "model", "material"]
    .map(key => variants[key]).filter(value => typeof value === "string" && value);
  if (row.mpn && typeof row.mpn === "string" && !variants.model) details.push("Model " + row.mpn);
  if (Number.isInteger(row.pack_count) && row.pack_count > 0) details.push(row.pack_count + " pack");
  return [...new Set(details)].join(" · ");
}

function candidateLocation(row) {
  if (row.seller_country) return "Seller lists " + row.seller_country;
  if (row.listing_market_source === "currency_domain" && typeof row.listing_market === "string" && row.listing_market)
    return "Estimated listing market: " + row.listing_market + "; seller country not confirmed";
  return "Seller country not confirmed";
}

function uncertainProducts(parent, shopping) {
  const lead = shopping.product?.lead;
  const listingRows = Array.isArray(shopping.listings) ? shopping.listings : [];
  const possibleRows = Array.isArray(shopping.possible_matches) ? shopping.possible_matches : [];
  // Display independent candidate prices separately from the unconfirmed
  // original. An index/URL-based lead is not a verified product or a saving.
  if (!lead && !listingRows.length && !possibleRows.length) return;
  const section = append(parent, "section", "", "candidate-products");
  append(section, "h3", "Possible product matches");
  append(section, "small", "Original item not confirmed; no saving claimed.");
  if (lead?.title && !listingRows.length && !possibleRows.length)
    append(section, "strong", lead.title, "candidate-title");
  const rows = [...listingRows.map(item => ({item, observed:true})),
    ...possibleRows.map(item => ({item, observed:false}))];
  const order = {local:0, worldwide:1, unknown:2};
  rows.sort((a,b) => Number(b.observed)-Number(a.observed) ||
    (order[a.item.region] ?? 2) - (order[b.item.region] ?? 2));
  const preview = append(section, "div", "", "candidate-preview");
  const localObserved = listingRows.some(item => item.region === "local" && item.price && item.currency);
  const localReference = possibleRows.find(item => item.listing_market_source === "domain_only" && item.listing_market === shopping.region_name);
  if (shopping.region && shopping.region !== "WORLD" && !localObserved) {
    append(section, "small", "No local price verified.");
    if (localReference) {
      const localRow = append(preview, "article", "", "shopping-row");
      append(localRow, "strong", localReference.title || localReference.retailer);
      append(localRow, "small", "Possible local listing (website region only); price and delivery unverified.");
      safeEvidenceLink(localRow, "View at " + (localReference.retailer || "source"), localReference.url);
    }
  }
  for (const {item, observed} of rows.filter(({item}) => !localReference || item.url !== localReference.url).slice(0, 1)) {
    const row = append(preview, "article", "", "shopping-row");
    append(row, "strong", item.name || item.title || item.retailer);
    const inline = append(row, "div", "", "candidate-inline");
    if (observed && item.currency && item.price) {
      append(inline, "strong", money(item.currency, item.price), "candidate-price");
      append(inline, "small", "Listed by this retailer");
      if (item.stock === "OutOfStock") append(row, "small", "Listed out of stock.");
    } else append(inline, "small", "Price not confirmed");
    safeEvidenceLink(inline, "View at " + (item.retailer || "source"), item.url);
    const place=item.region==="worldwide" && shopping.region && shopping.region!=="WORLD" ? "Overseas market · " : "";
    append(row, "small", item.seller_country ? place + item.seller_country + " · seller-listed" :
      item.listing_market_source === "currency_domain" && item.listing_market ? place + item.listing_market + " · estimated market" :
      "Seller country not confirmed");
  }
  return true;
}

function shoppingOverview(parent, detailsParent, shopping, evidence) {
  const productApplicable = shopping.mode !== "merchant" && shopping.product?.applicable !== false;
  const priceApplicable = productApplicable && shopping.price_applicable !== false && Boolean(shopping.product?.listing);
  const investigationDetails = append(detailsParent, "section", "", "report-explanation");
  append(investigationDetails, "h3", "Shop details and checks");
  trustOverview(parent, shopping, evidence, investigationDetails);
  const dangerous = parent.closest("#report")?.dataset.outcome === "avoid";
  const metricsParent = dangerous ? detailsParent : parent;
  const overview = append(metricsParent, "div", "", "shopping-overview");
  overview.dataset.mode = productApplicable ? "product" : "merchant";
  const cards = append(overview, "div", "", "shopping-cards");
  const listing = productApplicable ? shopping.product?.listing : null;
  const showProductReviews = productApplicable && Boolean(listing);
  cards.dataset.mode = priceApplicable ? "product" : showProductReviews ? "product-limited" : "merchant";
  reviewCard(cards, shopping.trust?.customer_experience || shopping.website, "Customer experience");
  if (showProductReviews) reviewCard(cards, shopping.product, "Product reviews");
  if (priceApplicable) {
    const price = append(cards, "section", "", "shopping-card");
    append(price, "h3", "Price comparison");
    if (listing?.price && listing.currency) {
      append(price, "strong", money(listing.currency, listing.price), "shopping-score");
      append(price, "p", listing.name);
      if (listing.stock === "InStock") append(price, "small", "Listed in stock; checkout unverified.");
      deliveryDetails(price,listing);
    } else {
      append(price, "strong", "Price not confirmed", "shopping-score");
      if (listing?.name) append(price, "p", listing.name);
    }
    if ((parent === detailsParent && !dangerous) || !bestAlternative(overview, shopping)) {
      append(price, "p", shopping.offers.length ? "Lower-priced listings found. Compare listings below." : "No cheaper identical product was verified.");
    }
  }
  if (productApplicable && !listing && !priceApplicable && parent !== detailsParent && !uncertainProducts(metricsParent, shopping)) {
    append(metricsParent, "p", "Product not confirmed.", "field-help");
  }
  merchantContext(investigationDetails, shopping.merchant, evidence, shopping.trust?.identity);
  const reviewDetails = shopping.trust?.customer_experience || shopping.website;
  if (reviewDetails?.detail) append(investigationDetails, "p", "Shop reviews: " + reviewDetails.detail);
  if (productApplicable && shopping.product?.detail) append(investigationDetails, "p", "Product reviews: " + shopping.product.detail);
  if (productApplicable && shopping.product?.lead && !listing) {
    const lead = shopping.product.lead;
    const section = append(investigationDetails, "section", "", "research-context");
    append(section, "h3", "Possible product");
    append(section, "p", lead.title);
    append(section, "small", lead.basis === "public_url_slug" ? "The public URL suggests this product; the shop page could not be verified." :
      "A search index listed this title, but the shop page could not be verified.");
    evidenceCitations(section, lead.evidence_ids, evidence);
  }
  if (productApplicable && shopping.product?.hint && !listing) {
    const hint = shopping.product.hint;
    const section = append(investigationDetails, "section", "", "research-context");
    append(section, "h3", "Product details you supplied");
    append(section, "p", [hint.name, hint.brand, hint.mpn, hint.gtin].filter(value => typeof value === "string" && value).join(" · "));
    append(section, "small", "These details are a research lead, not a verified product identity.");
  }
  if (priceApplicable && Array.isArray(shopping.price_history) && shopping.price_history.length) {
    const section = append(investigationDetails, "section", "", "shopping-list price-history");
    append(section, "h3", "Your observed prices");
    append(section, "p", "Your observations from the last seven days for the same verified listing and variant. Delivery and checkout totals were not confirmed.");
    const summary=shopping.price_history_summary;
    if(summary && summary.count>=2) {
      append(section,"strong",summary.direction==="same"?"Same listed price as your first observation":
        "Listed price "+summary.direction+" by "+money(summary.currency,summary.change)+" since your first observation.");
      append(section,"small","Observed range: "+money(summary.currency,summary.minimum)+" to "+money(summary.currency,summary.maximum)+". Not a claimed sale or continuous price history.");
    }
    const groups = new Map();
    for (const item of shopping.price_history) {
      if (typeof item.currency !== "string" || typeof item.price !== "string") continue;
      if (!groups.has(item.currency)) groups.set(item.currency, []);
      groups.get(item.currency).push(item);
    }
    for (const [currency, observations] of groups) {
      append(section, "h4", currency);
      const ledger = append(section, "ul", "", "price-observations");
      for (const item of observations) {
        const row = append(ledger, "li");
        const observed = new Date(typeof item.observed_at === "number" ? item.observed_at * 1000 : item.observed_at);
        append(row, "strong", money(currency, item.price));
        append(row, "small", (item.retailer || "Retailer") + (Number.isNaN(observed.getTime()) ? "" : " · " + observed.toLocaleDateString("en-NZ")));
      }
    }
  }
  if (!productApplicable) append(detailsParent, "p", "This is a shop-level check. Paste a specific product link if you want product reviews and price comparisons.", "field-help");
  if (productApplicable) {
    const recallSignals = evidence.filter(item => Array.isArray(item.signals) &&
      (item.signals.includes("verified_product_recall") || item.signals.includes("possible_product_recall")));
    if (recallSignals.length) {
      const verified = recallSignals.some(item => item.signals.includes("verified_product_recall"));
      const caution = append(parent, "section", "", "research-context recall-warning");
      caution.dataset.verified = String(verified);
      append(caution, "h3", verified ? "Official recall warning" : "Possible product recall");
      append(caution, "p", verified ? "The barcode appears in an official recall notice; this individual unit is not confirmed affected. Check the model, batch, serial, dates and country before buying or using it." :
        "A similar product or model appears in a recall notice. Confirm the exact item and variant with the official source.");
      for (const item of recallSignals) safeEvidenceLink(caution, "Read official recall notice: " + item.source, item.url);
      append(caution, "small", "No recall found is not a guarantee of safety.");
      parent.insertBefore(caution, parent.querySelector(".trust-overview") || null);
    }
  }
  const next = append(parent, "section", "", "shopping-next");
  append(next, "h3", "Further advice");
  append(next, "p", dangerous ? "Do not open this link or pay. If you already paid, contact your payment provider." : shopping.advice);
  if (shopping.warnings?.length) {
    const warnings = append(next, "ul", "", "shopping-warnings");
    for (const warning of shopping.warnings) append(warnings, "li", warning);
  }
  parent.insertBefore(next, parent.querySelector(".trust-overview") || null);
  const coverage = shopping.coverage || {};
  const checks = [];
  if (coverage.website_read) checks.push("Shop page read");
  if (coverage.threat_check) checks.push("Known-dangerous-link check");
  if (coverage.registration_check) checks.push("Domain registration checked");
  if (coverage.public_history) checks.push("Public website history checked");
  if (coverage.merchant_identity) checks.push("Business identity evidence");
  if (coverage.merchant_policies) checks.push("Buyer protection evidence");
  if (coverage.independent_merchant_sources) checks.push(coverage.independent_merchant_sources + " independent source(s) read");
  if (productApplicable && coverage.product_identified) checks.push("Product identity found");
  if (coverage.reputation_sources) checks.push(coverage.reputation_sources + " shop rating source(s)");
  if (productApplicable && coverage.product_review_sources) checks.push(coverage.product_review_sources + " product rating source(s)");
  if (checks.length) {
    append(investigationDetails, "h3", "Checks completed");
    const checked = append(investigationDetails, "div", "", "research-coverage");
    for (const check of checks) append(checked, "span", check);
  } else append(investigationDetails, "p", "Too little information was available.");
  if (listing?.identity_basis) append(investigationDetails, "p", "Product identified from " + listing.identity_basis + " on the returned listing. Retailer information is not independently verified.");
  if (listing?.sku) append(investigationDetails, "p", "Retailer SKU: " + listing.sku);
  append(investigationDetails, "small", "Review scores are published ratings, not a probability of safety. More independent evidence can improve confidence.");
  if (productApplicable && Array.isArray(shopping.listings) &&
      (shopping.listings.length || shopping.possible_matches.length)) regionalListings(disclosure(detailsParent, priceApplicable ? "Compare all alternative listings" : "See all possible product references"), shopping, priceApplicable);

  else if (priceApplicable && shopping.offers.length) {
    const list = append(disclosure(detailsParent, "Compare all matching listings"), "section", "", "shopping-list");
    append(list, "h3", "Cheaper matching listings");
    for (const offer of shopping.offers) {
      const row = append(list, "article", "", "shopping-row");
      safeEvidenceLink(row, offer.retailer, offer.url);
      append(row, "strong", money(offer.currency, offer.price) + " · Save " + money(offer.currency, offer.saving));
      append(row, "small", offer.note);
    }
  }

  if (listing?.published_rating || shopping.reviews.length) {
    const list = append(detailsParent, "section", "", "shopping-list");
    append(list, "h3", "Published ratings");
    if (listing?.published_rating) append(list, "p", "Original shop lists " + listing.published_rating.rating.toFixed(1) + "/5 from " + listing.published_rating.count + " ratings or reviews. Not independently audited.");
    for (const review of shopping.reviews) {
      if (!productApplicable && review.kind !== "website") continue;
      const row = append(list, "article", "", "shopping-row");
      safeEvidenceLink(row, review.source_host, review.url);
      append(row, "strong", (review.kind === "website" ? "Shop: " : "Product: ") + review.rating.toFixed(1) + "/5");
      append(row, "small", review.count + " published " + (review.count_kind || "ratings or reviews") + ". Authenticity not verified.");
      if(review.source_kind==="rating_directory") append(row,"small","Rating directory; may republish other sources.");
      if(review.source_kind==="retailer_listing_rating") append(row,"small","Published on a retailer listing, not an independent review service.");
      if(Number.isInteger(review.sample_count)) {
        append(row,"small",review.sample_count+" distinct excerpts read; "+review.dated_count+" dated, "+review.recent_count+" within the past year. Not the aggregate sample.");
        if(review.recurring_topics?.length) append(row,"small","Repeated low-rated themes: "+review.recurring_topics.join(", ")+".");
      }
    }
  }
  if (productApplicable && !Array.isArray(shopping.listings) && shopping.possible_matches.length) {
    const list = append(disclosure(detailsParent, "Possible similar or shared-model products"), "section", "", "shopping-list");
    append(list, "h3", "Possible similar or shared-model products");
    append(list, "p", "These may help identify a manufacturer or relabelled item, but are not proof of an identical product, dropshipping or a scam.");
    for (const match of shopping.possible_matches) {
      const row = append(list, "article", "", "shopping-row");
      safeEvidenceLink(row, match.retailer, match.url);
      append(row, "small", match.reason);
    }
  }
  if (form) {
    const again = append(detailsParent, "button", "Check again with fresh sources", "secondary refresh-investigation");
    again.type = "button";
    again.addEventListener("click", () => { if (!form.querySelector("button").disabled) { revealSearch(false); refreshNext = true; form.requestSubmit(); } });
  }
}


// Compact shopping advice. Detailed sources, ratings and diagnostics remain
// available below; absence of proof must never be displayed as a green light.
function shopperBrief(parent, result, threat) {
  const shopping = result.shopping;
  const {identity, link} = trustDimensions(shopping, result.evidence);
  const listing = shopping.product?.listing;
  const context = listing?.listing_context || {};
  const rating = shopping.trust?.customer_experience || shopping.website || {};
  const facts = append(parent, "dl", "", "shopper-brief");
  const fact = (label, body) => {
    const row = append(facts, "div", "", "brief-fact");
    row.dataset.kind=label.toLowerCase();
    append(row, "dt", label);
    const dd=append(row, "dd");
    // Emphasise useful amounts without treating a review rating as safety.
    const value = label==="Reviews" ? body.match(/^([0-5]\.[0-9]\/5)(.*)$/) :
      label==="Product" ? body.match(/^(.*?)([A-Z]{3} [0-9,.]+)(.*)$/) : null;
    if (value && label==="Reviews") {
      append(dd,"strong",value[1]); dd.append(document.createTextNode(value[2]));
    } else if (value) {
      dd.append(document.createTextNode(value[1])); append(dd,"strong",value[2]); dd.append(document.createTextNode(value[3]));
    } else dd.textContent=body;
  };
  if (!threat) {
    let shop = identity.status === "corroborated" ? "Independent sources support the business behind this site." :
      identity.status === "conflicting" ? "Business details disagree." :
      "We could not independently confirm who runs this shop.";
    if (link.status === "no_known_threat") shop += " No known threat was reported.";
    if (link.status === "possible_concern") shop += " A security check raised a concern.";
    if (link.status === "unavailable") shop += " Link safety was not checked.";
    fact("Shop", shop);
    if (listing) {
      let price = listing.price && listing.currency ? money(listing.currency, listing.price) + " listed" : "Price not confirmed";
      if (listing.stock === "OutOfStock") price += ", out of stock";
      const cheaper = (shopping.offers || []).length || (shopping.listings || []).some(row => Number(row.listed_saving)>0);
      if (!cheaper && listing.price && listing.currency) price += "; no cheaper identical item verified";
      fact("Product", listing.name + " · " + price);
      if (context.seller) fact("Seller", context.seller + " (named on the listing)");
      else if (context.marketplace || context.seller_conflict) fact("Seller", "Confirm the actual seller before paying.");
    } else if (shopping.mode !== "merchant" && shopping.product?.applicable !== false) {
      fact("Product", "Original listing could not be confirmed.");
    }
    const usableReview = r => Number.isFinite(r?.rating) && r.rating >= 0 && r.rating <= 5 &&
      Number.isInteger(r.count) && r.count > 0;
    const single = rating.sources === 1 ? (shopping.reviews || []).find(r => r.kind === "website" && usableReview(r)) : null;
    const product = shopping.product || {};
    let shopReview = Number.isFinite(rating.score) && rating.sources >= 2 ?
      (Math.round(rating.score / 2) / 10).toFixed(1) + "/5 across " + rating.sources + " sources" :
      single ? single.rating.toFixed(1) + "/5 from " + single.count + " reviews on one site" : "No reliable shop rating found";
    let productReview = Number.isFinite(product.score) && product.sources >= 2 ?
      (Math.round(product.score / 2) / 10).toFixed(1) + "/5 across " + product.sources + " sources" :
      usableReview(listing?.published_rating) ? listing.published_rating.rating.toFixed(1) + "/5 reported by the retailer" :
      null;
    fact("Reviews", shopReview + (listing ? ". " + (productReview ? "Product: " + productReview : "No reliable product rating found") : "") + ".");
    if (context.return_days && Number.isInteger(context.return_days)) fact("Returns", context.return_days + " days advertised. Conditions apply.");
    if (listing && !bestAlternative(parent, shopping)) {
      if (shopping.offers?.length) fact("Prices", "Matching lower-listed prices are available in the details.");
    }
    if (!listing && shopping.mode !== "merchant" && shopping.product?.applicable !== false) uncertainProducts(parent, shopping);
  } else {
    fact("Safety", "A security source flagged this exact link. Do not open it or pay.");
  }
  const actionable = append(parent, "section", "", "shopping-next");
  const flags = new Set(result.evidence.flatMap(row => row.signals || []));
  append(actionable, "h3", flags.has("verified_product_recall") || flags.has("possible_product_recall") ? "Product recall: check before buying" : "What to do");
  // Historical reports may describe general marketplace boilerplate as if
  // it applied to this item. Keep that claim in the old evidence only.
  let advice = shopping.advice || "Check the seller, final price and returns before paying.";
  if (!context.marketplace && shopping.mode !== "merchant" && /marketplace sellers may differ/i.test(advice)) {
    advice = "Check the seller, final price and returns before paying.";
  }
  if (threat) advice = "Do not open this link or pay. If you already paid, contact your payment provider.";
  else if (flags.has("unencrypted_page") || link.status === "possible_concern") advice = "Do not enter payment or login details. Verify the shop independently.";
  else if (flags.has("verified_product_recall") || flags.has("possible_product_recall")) advice = "Check the official recall notice for this exact model or batch before buying or using it.";
  append(actionable, "p", advice);
  parent.insertBefore(actionable, facts);
  for (const warning of shopping.warnings || []) {
    if (/published information indicates a marketplace/i.test(warning) && shopping.mode !== "merchant" && !context.marketplace) continue;
    if (!threat && /company status|details conflict|redirected|organization names conflict/i.test(warning))
      append(actionable, "p", warning, "brief-warning");
  }
}


function reviewContext(assessment, shopping, kind) {
  if(!assessment || !assessment.grade || !Number.isFinite(assessment.score)) return "";
  const names={"trustpilot.com":"Trustpilot","reviews.io":"REVIEWS.io","sitejabber.com":"Sitejabber","productreview.com.au":"ProductReview"};
  const rows=(shopping.reviews || []).filter(row=>row.kind===kind && typeof row.source_host==="string" &&
    /^[a-z0-9.-]+$/i.test(row.source_host) && Number.isFinite(row.rating) && row.rating>=0 && row.rating<=5 && Number.isInteger(row.count) && row.count>=10);
  const original=kind==="website" ? rows.filter(row=>row.source_kind!=="rating_directory") : rows;
  const eligible=original.length ? original : rows;
  eligible.sort((a,b)=>b.count-a.count);
  const shown=eligible[0];
  if(!shown) return "";
  const base=Object.keys(names).find(host=>shown.source_host===host || shown.source_host.endsWith("."+host));
  return (base?names[base]:shown.source_host)+": "+shown.rating.toFixed(1)+"/5 from "+shown.count.toLocaleString("en-NZ")+" "+(shown.count_kind || "reviews or ratings")+(shown.source_kind==="rating_directory"?" (rating directory; sample unverified)":"");
}


function reputationGrades(parent, assessment, shopping) {
  const heading=append(parent,"h2","Reputation ratings","rating-heading");
  const grid=append(parent,"div","","reputation-grades");
  const categories=[["website","Website reputation"],["product","Product reputation"]];
  for(const [kind,title] of categories) {
    const rating=assessment[kind];
    if(!rating || typeof rating!=="object") continue;
    const grade=typeof rating.grade==="string" && /^[A-F][+-]?$/.test(rating.grade) ? rating.grade : null;
    const hero=append(grid,"section","","grade-hero");
    hero.dataset.grade=grade ? grade[0] : "unknown";
    hero.dataset.rating=kind;
    const mark=append(hero,"div","","grade-mark");
    mark.setAttribute("aria-label",grade ? title+" grade "+grade : title+" not rated");
    append(mark,"span",grade || "-","grade-letter");
    const copy=append(hero,"div","","grade-copy");
    append(copy,"span",title,"section-label");
    append(copy,"h3",grade ? rating.label : rating.label || "Not rated");
    append(copy,"p",rating.meaning || "Not enough information to rate.");
    const review=reviewContext(rating,shopping,kind);
    if(review) append(copy,"small",review,"grade-observation");
    const confidence=rating.confidence==="High"?"Strong":rating.confidence==="Moderate"?"Moderate":"Limited";
    const sources=rating.sources===1?"1 review source":rating.sources>1?rating.sources+" review sources":null;
    append(copy,"small",(rating.label==="Official recall warning" ? "Confidence: Strong barcode match; unit unknown" : "Confidence: "+confidence)+(sources?" • "+sources:""),"grade-meta");
    if(kind==="website" && shopping.product?.listing?.listing_context?.marketplace)
      append(copy,"small","This rates the website, not every marketplace seller.","grade-meta");
  }
  append(parent,"small","Ratings reflect published reviews and known warnings, not a guarantee of safety.","field-help");
  return heading;
}


function warningBreakdown(parent, items) {
  if (!Array.isArray(items) || !items.length) return;
  const section=append(parent,"section","","warning-breakdown");
  append(section,"h3","What we found");
  append(section,"p","Bars show warning levels, not the chance of a scam.","field-help");
  const list=append(section,"div","","warning-bars");
  for(const item of items.slice(0,6)) {
    if (!item || !["unknown","low","medium","high"].includes(item.level)) continue;
    const row=append(list,"div","","warning-bar");
    row.dataset.level=item.level;
    append(row,"span",item.name,"warning-name");
    const bar=append(row,"div","","warning-track");
    bar.setAttribute("aria-hidden","true");
    for(let i=0;i<3;i++) append(bar,"span","","warning-segment");
    append(row,"span",item.label,"warning-label");
  }
}

function betterValue(parent,shopping,threat,flags) {
  if (!shopping || shopping.mode==="merchant" || shopping.product?.applicable===false ||
      threat || flags.has("verified_product_recall") || flags.has("possible_product_recall")) return;
  const original=shopping.product?.listing;
  const rows=(shopping.listings || []).filter(row => row && row.url && row.name);
  const exact=rows.filter(row=>!row.candidate && original && row.currency===original.currency &&
    (Number(row.delivery_saving)>0 || Number(row.listed_saving)>0 && !["higher","same"].includes(row.delivery_comparison)) && Number(row.price)>0 && row.stock!=="OutOfStock");
  const candidates=rows.filter(row=>row.candidate);
  const otherCurrency=rows.filter(row=>!row.candidate && original && row.currency && row.currency!==original.currency &&
      Number(row.price)>0 && row.stock!=="OutOfStock");
  const list=original ? [...exact,...otherCurrency] : candidates;
  const knownURLs=new Set(list.map(row=>row.url));
  const leads=(shopping.possible_matches || []).filter(row=>row && row.url && !knownURLs.has(row.url));
  if (!list.length && !leads.length) {
    const section=append(parent,"section","","value-section");
    append(section,"h3","Other buying options");
    append(section,"p",original?"No cheaper matching listing was verified.":"No independently read matching listing was found.","field-help");
    return;
  }
  const section=append(parent,"section","","value-section");
  append(section,"h3",exact.length?"Better-value matching products":original&&list.length?"Matching products elsewhere":"Possible product alternatives");
  append(section,"p",exact.length?"Same identified item. Compare listed prices, delivery and seller terms; different currencies are not compared.":
    original&&list.length?"Matching products in other currencies; we cannot compare the final cost.":original?"No cheaper identical listing was verified. These related references may help you compare.":"The original product or price was unconfirmed. These are possible matches, not confirmed savings.","field-help");
  if(original?.listed_delivery_total && list.some(row=>row.delivery_comparison)) {
    append(section,"small","Original item + listed delivery: "+money(original.currency,original.listed_delivery_total)+". Taxes, duties and checkout not verified.");
  } else if(list.some(row=>row.listed_delivery_total)) {
    append(section,"small","Listed delivery totals do not include any unconfirmed taxes, import duties or checkout charges.");
  }
  const markets=[["local","In your shopping country"],["worldwide","Worldwide alternatives"],["unknown","Seller country not confirmed"]];
  const marketGroups=append(section,"div","","value-markets");
  for(const [region,label] of markets) {
    const group=list.filter(row=>(["local","worldwide"].includes(row.region)?row.region:"unknown")===region);
    group.sort((a,b)=>Number(Boolean(b.delivery_saving))-Number(Boolean(a.delivery_saving)) || Number(Boolean(b.seller_review_context?.supported))-Number(Boolean(a.seller_review_context?.supported)) ||
      (a.currency===b.currency?Number(a.listed_delivery_total||a.price)-Number(b.listed_delivery_total||b.price):0));
    if (!group.length) continue;
    const market=append(marketGroups,"div","","value-market");
    append(market,"h4",label);
    const grid=append(market,"div","","value-grid");
    for(const row of group.slice(0,2)) {
      const card=append(grid,"article","","value-card");
      const media=append(card,"div","","value-media");
      if(typeof row.thumbnail_url==="string" && /^\/api\/jobs\/[a-zA-Z0-9_-]+\/thumbnail\/\d+$/.test(row.thumbnail_url)){
        const img=append(media,"img");
        img.src=row.thumbnail_url; img.alt=""; img.loading="lazy";
        img.addEventListener("error",()=>{img.remove();append(media,"span","Image unavailable");});
      } else append(media,"span","Image unavailable");
      const body=append(card,"div","","value-copy");
      append(body,"strong",row.name);
      append(body,"span",row.retailer,"value-retailer");
      append(body,"strong",row.currency && Number(row.price)>0 ? money(row.currency,row.price) : "Price not confirmed",row.currency && Number(row.price)>0 ? "value-price":"value-unpriced");
      if(row.candidate) append(body,"small","Independently read candidate; exact original item not confirmed.","value-reputation");
      if(row.similar_image) append(body,"small","Similar product image; not proof of an identical item.","value-reputation");
      if(Number(row.listed_saving)>0 && !row.candidate && row.currency===original?.currency && !row.delivery_comparison) append(body,"span","Listed item saving "+money(row.currency,row.listed_saving),"value-saving");
      else if(original && row.currency!==original.currency) append(body,"small","Different currency; saving not confirmed.");
      if(!row.candidate) deliveryDetails(body,row,original,true);
      append(body,"small",row.seller_review_context?.supported?"Positive independent published ratings":
        row.seller_review_context?.label || "Seller reputation not independently confirmed","value-reputation");
      const link=safeEvidenceLink(body,"View listing",row.url);
      link.classList.add("button","secondary");
    }
  }
  if(leads.length) {
    const related=append(section,"div","","value-leads");
    append(related,"h4","More places to check");
    append(related,"p","These are possible references, not confirmed matches or prices.","field-help");
    for(const row of leads.slice(0,2)) {
      const item=append(related,"div","","value-lead");
      safeEvidenceLink(item,row.title || row.retailer || "View product reference",row.url);
      if(row.retailer && row.title && row.title!==row.retailer) append(item,"small",row.retailer);
    }
  }
}

function showReport(result, context) {
  report.replaceChildren();
  const threat = result.recommendation === "Avoid" || result.decision?.label === "Avoid this link" ||
    (result.shopping && trustDimensions(result.shopping, result.evidence).link.status === "known_threat");
  report.dataset.outcome = threat ? "avoid" : "limited";
  const summary = append(report, "div", "", "report-summary");
  const meta = append(summary, "div", "", "report-meta");
  append(meta, "p", result.shopping?.mode === "merchant" ? "Shop investigation" : "Check results", "section-label");
  const confidence = result.decision?.confidence || result.confidence;
  if (!result.shopping) append(meta, "span", (confidence === "High" ? "Strong evidence" :
    confidence === "Moderate" ? "Several findings" : "Limited evidence"), "confidence");
  const flags = new Set(result.evidence.flatMap(row => row.signals || []));
  const warningFlags = ["verified_product_recall","possible_product_recall","active_scan_concern","unencrypted_page","redirected_host","registry_registration_concern","merchant_identity_conflict","recent_domain"];
  const ratings = result.shopping?.website || {};
  const lowReviews = Number.isFinite(ratings.score) && ratings.score < 75 || ratings.sources === 1 &&
    (result.shopping?.reviews || []).some(r => r.kind === "website" && r.rating < 3 && r.count >= 10);
  const reviewHeadline = !threat && result.decision?.label === "Check carefully" && lowReviews &&
    !warningFlags.some(flag=>flags.has(flag)) && trustDimensions(result.shopping,result.evidence).identity.status === "corroborated";
  report.dataset.tone = threat ? "danger" : result.decision?.label === "Check carefully" || result.recommendation === "Caution" || warningFlags.some(flag=>flags.has(flag)) ? "caution" : "neutral";
  const generalHeadline = result.shopping && result.decision?.label === "Some useful evidence" ?
    (trustDimensions(result.shopping,result.evidence).identity.status === "corroborated" ? "Shop identified; check the purchase" : "Verify the shop before buying") : "";
  const dualReport = result.reputation_grades && typeof result.reputation_grades.website === "object";
  const oldGrade = result.buying_grade && typeof result.buying_grade === "object";
  const gradeReport = dualReport || oldGrade;
  if(gradeReport && result.shopping?.product?.applicable!==false && result.shopping?.mode!=="merchant") {
    const original=result.shopping?.product?.listing;
    const target=original?.name ? original.name+(original.price && original.currency?" · "+money(original.currency,original.price):"") : "Original product not confirmed";
    append(summary,"p",target,"grade-target");
  }
  if(oldGrade && !dualReport) append(summary,"p","This older report predates separate website and product ratings. Check again for the new ratings.","field-help");
  // Saved reports before this fix could conflate a barcode match with unit applicability.
  const barcodeRecall = flags.has("verified_product_recall") && Boolean(result.shopping?.product?.listing);
  const websiteSecurityConcern = threat || result.reputation_grades?.website?.label === "Serious security warning" || (result.shopping && trustDimensions(result.shopping,result.evidence).link.status === "possible_concern");
  if (barcodeRecall && result.reputation_grades?.product?.label === "Recall match") {
    result = {...result, reputation_grades: {...result.reputation_grades, product: {
      ...result.reputation_grades.product, grade:"E", label:"Official recall warning",
      meaning:"The barcode appears in an official recall; batch or unit applicability is not established."
    }}, research_summary:websiteSecurityConcern ? result.research_summary : "An official recall names this product barcode, but affected units are not confirmed. Check the official notice before buying or using it.",
      warning_breakdown: (result.warning_breakdown || []).map(row => row.label === "Recall match reported" ? {...row,label:"Barcode match; unit unconfirmed"} : row)};
  }
  const guidance = barcodeRecall && !threat && websiteSecurityConcern ? {level:"caution", label:"Check carefully", reason:"A website security concern needs checking before payment. An official product recall also names this barcode; check whether your unit is affected."} : barcodeRecall && !threat ? {level:"caution", label:"Check recall before buying",
    reason:"An official recall names this barcode. Do not buy or use the item until you check the affected model, batch, serial, dates and country."} : result.buying_guidance;
  let recommendationHeading = null;
  if(dualReport && guidance && ["avoid","caution","normal","unknown"].includes(guidance.level)) {
    const card=append(summary,"section","","buying-guidance");
    card.dataset.level=guidance.level;
    append(card,"span","Buying recommendation","section-label");
    recommendationHeading=append(card,"h2",guidance.label || "Not enough information");
    append(card,"p",guidance.reason || "The available checks are inconclusive.");
    if (barcodeRecall || flags.has("possible_product_recall")) {
      for (const item of result.evidence.filter(row => row.signals?.some(s => s==="verified_product_recall" || s==="possible_product_recall"))) {
        safeEvidenceLink(card, "Read official recall notice: " + item.source, item.url);
      }
    }
    report.dataset.tone=guidance.level==="avoid"?"danger":guidance.level==="caution"?"caution":"neutral";
  }
  const gradesHeading=dualReport ? reputationGrades(summary,result.reputation_grades,result.shopping) : null;
  const headline = dualReport ? recommendationHeading || gradesHeading : append(summary, "h2", reviewHeadline ? "Check customer reviews first" : threat ? "Avoid this link" : generalHeadline ? generalHeadline : result.decision?.label || (result.shopping ? (result.recommendation === "Avoid" ? "Avoid this link" : result.recommendation === "Caution" ? "Be cautious about this link" : "Check before you buy") : result.recommendation));
  headline.id = "headline";
  headline.tabIndex = -1;
  const safetyConcern = threat || result.recommendation === "Caution" ||
    (result.shopping && ["possible_concern","known_threat"].includes(trustDimensions(result.shopping, result.evidence).link.status)) ||
    result.evidence.some(item => item.signals?.some(signal => ["verified_product_recall","possible_product_recall","unencrypted_page","redirected_host","registry_registration_concern"].includes(signal)));
  const aiSummary = result.ai_explanation?.summary;
  // The brief is based on deterministic evidence when the original product
  // was not verified. Preserve this protection for historical saved reports.
  const originalUnconfirmed = result.shopping && result.shopping.mode !== "merchant" &&
    result.shopping.product?.applicable !== false && !result.shopping.product?.listing;
  const candidatePrice = result.shopping?.listings?.some(item => item.price && item.currency);
  const priceLanguage = typeof aiSummary === "string" && /[$£€¥]|\b(?:NZD|AUD|USD|GBP|EUR|CNY|CAD|JPY|dollars?|cents?|price[ds]?|costs?|cheaper|saving[s]?)\b/i.test(aiSummary);
  const restrictAi = Boolean(originalUnconfirmed || priceLanguage);
  const showAiSummary = Boolean(aiSummary && !safetyConcern && !restrictAi);
  const safeSummary = originalUnconfirmed && !safetyConcern && (candidatePrice || aiSummary) ?
    (candidatePrice ? "We could not verify the original product or price. We found a possible match at another retailer, but cannot confirm it is identical or cheaper."
      : "We could not verify the original product or price. Check the exact product and seller before paying.") : result.summary;
  if (!result.shopping) {
    append(summary, "p", showAiSummary ? aiSummary : safeSummary, "decision-summary");
    if (showAiSummary) append(summary, "small", "AI-assisted summary; check the sources if unsure.", "summary-attribution");
  }
  if (result.decision?.detail && result.decision.detail !== result.summary && !result.shopping) {
    const reason = append(summary, "p", result.decision.detail);
    evidenceCitations(reason, result.decision.evidence_ids, result.evidence);
  }
  const evidenceParent = append(report, "details", "", "shopping-details");
  append(evidenceParent, "summary", gradeReport ? "View all sources" : "See all sources and checks");
  if (result.shopping?.consumer_help?.url) {
    const help=append(evidenceParent,"section","","research-context");
    append(help,"h3","Already paid and worried?");
    append(help,"p","Contact your bank or payment provider promptly. This official guidance is for the shopping country, not necessarily where you live.");
    safeEvidenceLink(help,result.shopping.consumer_help.name,result.shopping.consumer_help.url);
  }
  if (result.ai_status === "unavailable") {
    append(evidenceParent, "p", "AI analysis was unavailable. The report uses the evidence we could gather.", "field-help");
  }
  if (result.shopping && gradeReport) {
    const review = append(summary,"section","","grade-review");
    const validNewAi = typeof aiSummary==="string" && (dualReport ? result.ai_explanation?.website_grade : result.ai_explanation?.grade) && !safetyConcern &&
      !/[$€£]|\b(?:NZD|AUD|USD|GBP|EUR|CNY|CAD|JPY)\b/i.test(aiSummary) && (!originalUnconfirmed || /(?:not|couldn.t|unable|unconfirmed|cannot) (?:[^.]{0,50})?(?:confirm|verify|establish|identify|verified|confirmed)/i.test(aiSummary));
    append(review,"h3",validNewAi ? "AI assessment" : "Evidence summary");
    append(review,"p",validNewAi ? aiSummary : (dualReport && typeof result.research_summary==="string" ? result.research_summary : safeSummary));
    if(validNewAi) append(review,"small","AI interprets the collected sources; it can be wrong.","field-help");
    else if(result.ai_status==="unavailable" || result.ai_status==="not_configured") append(review,"small","AI analysis was unavailable for this report.","field-help");
    if(!validNewAi) {
      const action=append(summary,"div","","shopping-next");
      append(action,"h3","What to do");
      append(action,"p",threat?"Do not open this link or pay. If you already paid, contact your payment provider.":
        websiteSecurityConcern ? "Verify the shop independently before entering payment or login details." : barcodeRecall || flags.has("possible_product_recall") ? "Check the affected model, batch, serial, dates and country in the official notice before buying or using the item." : result.shopping.advice || "Check the actual seller, delivery and refund terms before paying.");
    }
    warningBreakdown(summary,result.warning_breakdown);
    betterValue(summary,result.shopping,threat,flags);
    // Full original details remain available after the single source control.
    if(validNewAi) { const used=append(evidenceParent,"section","","report-explanation"); append(used,"h3","Sources used in AI assessment"); evidenceCitations(used,result.ai_explanation.evidence_ids,result.evidence); }
    shopperBrief(evidenceParent,result,threat);
    shoppingOverview(evidenceParent,evidenceParent,result.shopping,result.evidence);
  } else if (result.shopping) {
    shopperBrief(summary, result, threat);
    shoppingOverview(evidenceParent, evidenceParent, result.shopping, result.evidence);
  }
  if (result.ai_explanation && !gradeReport) {
    const explanation = append(evidenceParent, "section", "", "report-explanation");
    append(explanation, "h3", "AI-assisted assessment");
    if (restrictAi) append(explanation, "p", "The original listing and comparison prices are shown separately using the verified evidence above. AI helped interpret the sources; no unconfirmed price or match is stated here.");
    else if (!showAiSummary || result.shopping) append(explanation, "p", aiSummary);
    else append(explanation, "p", "Evidence-based assessment: " + result.summary);
    append(explanation, "small", "AI interprets the sources and may be wrong. Supporting sources:");
    evidenceCitations(explanation, result.ai_explanation.evidence_ids, result.evidence);
    // The verdict and practical next step remain ahead of the AI commentary.
  } else if (result.ai_status === "not_configured") {
    append(evidenceParent, "p", "AI analysis is not configured. The report uses the evidence we could gather.", "field-help");
  }
  if (context?.product_clues) {
    const clues = append(evidenceParent, "section", "", "private-context");
    append(clues, "h3", "Your saved product clues");
    const messages = {
      used: "Your product details helped guide research. They do not verify the original listing.",
      not_needed: "Your product details were saved. The original listing identified the product, so no fallback search was needed.",
      not_used: "Your product details were saved, but could not be used in this investigation."
    };
    append(clues, "p", messages[context.product_clues] || "Your product details were saved privately.");
  }
  if (context && (context.source && context.source !== "Not specified" || context.notes)) {
    const privateContext = append(evidenceParent, "section", "", "private-context");
    append(privateContext, "h3", "Your private notes and source");
    if (context.source && context.source !== "Not specified") append(privateContext, "p", "Seen on: " + context.source);
    if (context.notes) append(privateContext, "p", context.notes, "private-notes");
  }
  const grid = append(evidenceParent, "div", "", "report-grid");
  const evidence = append(grid, "section", "", "report-evidence");
  append(evidence, "h3", "Sources reviewed");
  if (!result.evidence.length) append(evidence, "p", "We found no evidence to help assess this shop.");
  for (const item of result.evidence) {
    const block = append(evidence, "article", "", "evidence");
    if (typeof item.id === "string" && /^E\d+$/.test(item.id)) block.id = "evidence-" + item.id;
    const heading = append(block, "div", "", "evidence-heading");
    // Internal evidence numbers remain anchor IDs only, never visible labels.
    // Even a malformed upstream evidence record must never become an unsafe link.
    let target;
    try {
      const candidate = new URL(item.url);
      if (["http:", "https:"].includes(candidate.protocol) && !candidate.username && !candidate.password) target = candidate;
    } catch {
      // The source label remains readable without a navigable URL.
    }
    if (target) {
      const link = append(heading, "a", item.source);
      link.href = target.href;
      link.rel = "noreferrer";
      append(block, "span", target.hostname, "evidence-origin");
    } else append(heading, "strong", item.source);
    const facts = append(block, "ul", "", "evidence-list");
    for (const fact of item.facts) append(facts, "li", fact);
    append(block, "small", "Checked " + new Date(item.checked).toLocaleString("en-NZ"));
  }
  if (result.shopping && result.decision?.detail && result.decision.detail !== result.summary) {
    const rationale = append(evidence, "p", result.decision.detail);
    evidenceCitations(rationale, result.decision.evidence_ids, result.evidence);
  }
  const limitations = append(grid, "section", "", "report-limits");
  append(limitations, "h3", "What could not be checked");
  const gaps = append(limitations, "ul");
  // Keep original evidence and diagnostic details; explain common technical terms for shoppers.
  for (const gap of result.limitations) {
    const item = append(gaps, "li", gap);
    let explanation = "";
    if (/HTTP 429|rate limit/i.test(gap)) explanation = "The shop is limiting requests. This does not tell us whether it is safe.";
    else if (/threat intelligence/i.test(gap)) explanation = "This check looks for links already reported as dangerous. A missing check is not a safety result.";
    else if (/public-network safety check/i.test(gap)) explanation = "We only open public websites, not private network addresses.";
    if (explanation) append(item, "small", explanation, "field-help limitation-help");
  }
  report.hidden = false;
}

async function api(path, options) {
  const result = await fetch(path, options);
  if (result.status === 401) throw new Error("Your session expired. Reload the page to sign in again.");
  if (!result.ok) {
    const data = await result.json().catch(() => ({}));
    throw new Error(data.error || "The request could not be completed.");
  }
  return result.status === 204 ? null : result.json();
}

// Optional requests are independent from the polling loop. A response from
// an earlier GET can never rewind a question already completed on the server.
const questionPanel = document.querySelector("#question-intake");
const questionForm = document.querySelector("#intake-form");
const questionInput = document.querySelector("#question-input");
const questionMessage = document.querySelector("#question-message");
const questionLate = document.querySelector("#question-late");
const questionDraft = document.querySelector("#question-draft");
const draftActions = document.querySelector("#question-draft-actions");
const questionUseNext = document.querySelector("#question-use-next");
const questionReuseCopy = document.querySelector("#question-reuse-copy");
const questionActions = questionForm?.querySelector(".question-actions");
const precheckDetails = document.querySelector("#precheck-details");
const precheckFields = [...(precheckDetails?.querySelectorAll("[data-intake-field]") || [])];
const precheckConflict = document.querySelector("#precheck-conflict");
let lateMode = false;
let checkFinished = false;
let preservedDraft = null;
function precheckValues() {
  return Object.fromEntries(precheckFields.map(field => [field.dataset.intakeField, field.value.trim()]).filter(([,value]) => value));
}
function clearPrecheck() {
  for (const field of precheckFields) field.value = "";
  updatePrecheckConflict();
}
function updatePrecheckConflict() {
  if (precheckConflict) precheckConflict.hidden = !(Object.keys(precheckValues()).length && scanConsent?.checked);
  const sourceHelp = document.querySelector("#source-help");
  if (sourceHelp) sourceHelp.hidden = !Object.keys(precheckValues()).length;
}
const questionTitle = document.querySelector("#question-title");
const questionHelp = document.querySelector("#question-help");
const questionFields = { source: "Where did you see it?" };
const storageKey = "shopsleuth.activeCheck";
let activeJob = null;
let currentQuestion = null;
let questionBusy = false;
let closedState = false;
let completedCount = 0;
let lastPollState = null;
let requestGeneration = 0;
let checkStarted = null;
const checkRuntime = document.querySelector("#check-runtime");
const elapsedLabel = document.querySelector("#check-elapsed");
const savedLabel = document.querySelector("#check-saved");
function updateElapsed() {
  if (!elapsedLabel || checkStarted === null || checkRuntime.hidden) return;
  const seconds = Math.floor((Date.now() - checkStarted) / 1000);
  elapsedLabel.textContent = "Elapsed on this page: " + Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
}
if (checkRuntime) setInterval(updateElapsed, 1000);

function readCurrentAnswer() {
  return questionInput?.querySelector(":checked")?.value || "";
}
function closeQuestions(message, preserveDraft = true, mayHaveSaved = false) {
  if (!questionPanel || closedState) return;
  closedState = true;
  const hadFocus = questionForm.contains(document.activeElement);
  const raw = preserveDraft ? readCurrentAnswer().trim() : "";
  const draft = raw && currentQuestion === "source" ? questionInput.querySelector(":checked")?.closest("label")?.textContent.trim() || raw : raw;
  preservedDraft = draft && currentQuestion ? {field:currentQuestion, value:raw} : null;
  questionForm.hidden = true;
  if (questionReuseCopy) questionReuseCopy.disabled = !checkFinished;
  if (draft) {
    questionTitle.textContent = mayHaveSaved ? "Keep your draft" : "Your answer wasn't saved";
    questionLate.querySelector('label[for="question-draft"]').textContent = mayHaveSaved ?
      "Your draft (save status uncertain)" : "Your unsaved answer (not used)";
    questionMessage.textContent = message || "Questions have closed. Your unsaved answer was not used; you can copy it for another check.";
    questionDraft.value = draft;
    questionLate.hidden = false;
    questionPanel.hidden = false;
  } else {
    questionPanel.hidden = true;
  }
  questionInput.replaceChildren();
  currentQuestion = null;
  if (hadFocus) {
    if (draft) questionTitle.focus({preventScroll:true});
    else { status.tabIndex = -1; status.focus({preventScroll:true}); }
  }
}

// Sealing intake is still the immutable privacy boundary. Keep the question
// editable on-screen as a local draft only; a later check is always explicit.
function switchToDraft() {
  if (!currentQuestion || closedState || !draftActions) return;
  closedState = true;
  lateMode = true;
  questionActions.hidden = true;
  draftActions.hidden = false;
  questionUseNext.disabled = !checkFinished;
  questionPanel.querySelector(".question-caption").textContent = "Optional draft";
  questionHelp.textContent = "Research has moved on. Take your time; this draft stays on this page and is not used for the current report.";
  questionMessage.textContent = "You can use this answer in another check once the report is ready.";
}

function finishQuestionDraft() {
  checkFinished = true;
  if (questionReuseCopy) questionReuseCopy.disabled = false;
  if (questionUseNext) questionUseNext.disabled = false;
  if (!lateMode) return;
  // A passive, empty question shouldn't get in the way of a completed report.
  if (!readCurrentAnswer().trim() && !questionPanel.contains(document.activeElement)) {
    questionPanel.hidden = true;
    currentQuestion = null;
    lateMode = false;
  } else {
    questionMessage.textContent = "Your report is ready. This draft was not used. Choose Use in another check if you want to include it.";
  }
}

function reuseQuestionDraft() {
  if (!checkFinished || !precheckDetails) return;
  const draft = lateMode ? {field:currentQuestion,value:readCurrentAnswer().trim()} : preservedDraft;
  const field = draft && precheckFields.find(input => input.dataset.intakeField === draft.field);
  if (!field || !draft.value) {
    questionMessage.textContent = "Enter an answer before using it in another check.";
    return;
  }
  field.value = draft.value;
  preservedDraft = null;
  currentQuestion = null;
  questionDraft.value = "";
  lateMode = false;
  questionPanel.hidden = true;
  revealSearch(false);
  updatePrecheckConflict();
  field.focus({preventScroll:true});
  field.scrollIntoView({block:"nearest", behavior:"instant"});
}

function showQuestion(state, moveFocus = false) {
  if (!questionPanel || closedState) return;
  if (questionBusy) { lastPollState = state; return; }
  if (state && Object.keys(state.completed || {}).length < completedCount) return;
  if (!state || !state.open || !questionFields[state.question]) {
    const uncertain = state?.completed?.[currentQuestion] === "answer";
    if (currentQuestion && !uncertain && !checkFinished && state && !state.open) {
      switchToDraft();
      return;
    }
    closeQuestions(uncertain ? "A response was saved, but we couldn't confirm it matches this draft. Copy it if you want to keep it." :
      "The check has moved on. This answer was not used. You can copy it for your own reference.", true, uncertain);
    return;
  }
  const count = Object.keys(state.completed || {}).length;
  if (count < completedCount) return;
  completedCount = count;
  const saved = Object.values(state.completed || {}).filter(value => value === "answer").length;
  if (savedLabel) savedLabel.textContent = saved ? " | " + saved + (saved === 1 ? " optional answer saved" : " optional answers saved") : "";
  document.querySelector("#question-saved").textContent = saved ? saved + (saved === 1 ? " answer saved." : " answers saved.") : "";
  if (currentQuestion === state.question) return;
  // If another tab answered a question, keep any unsaved draft rather than
  // silently replacing it. No automatic retry or extra investigation.
  if (currentQuestion && readCurrentAnswer().trim()) {
    const uncertain = state.completed?.[currentQuestion] === "answer";
    closeQuestions(uncertain ? "This question was answered in another request. We couldn't confirm it matches your draft. Copy it if needed." :
      "This question changed before your answer was saved. Copy your draft if you want to keep it.", true, uncertain);
    return;
  }
  currentQuestion = state.question;
  questionTitle.textContent = questionFields[currentQuestion];
  questionHelp.textContent = "Your answer stays private; this report cannot be shared or included in community statistics.";
  questionInput.replaceChildren(document.querySelector("#question-sources").content.cloneNode(true));
  questionForm.hidden = false;
  questionLate.hidden = true;
  questionPanel.hidden = false;
  questionMessage.textContent = "";
  // Animate only the new question heading, never the reading area.
  questionTitle.classList.remove("question-enter");
  requestAnimationFrame(() => questionTitle.classList.add("question-enter"));
  if (moveFocus) {
    questionTitle.focus({preventScroll: true});
    questionTitle.scrollIntoView({block:"nearest",behavior:"instant"});
  }
}

async function submitQuestion(action) {
  if (!activeJob || !currentQuestion || questionBusy || closedState) return;
  const generation = requestGeneration;
  const field = currentQuestion;
  const value = readCurrentAnswer();
  if (action === "answer" && !value.trim()) {
    questionMessage.textContent = "Enter an answer or choose Skip.";
    return;
  }
  const controls = [...questionForm.querySelectorAll("button,input,textarea")];
  controls.forEach(control => control.disabled = true);
  questionBusy = true;
  questionMessage.textContent = "Saving…";
  try {
    const response = await fetch("/api/jobs/" + encodeURIComponent(activeJob) + "/intake", {
      method: "POST", headers: {"Content-Type": "application/json", "X-CSRF-Token": csrf},
      body: JSON.stringify({action, field, value: action === "answer" ? value : ""})
    });
    const data = await response.json().catch(() => ({}));
    if (generation !== requestGeneration) return;
    if (response.status === 409) {
      questionBusy = false;
      closeQuestions(data.error || "Questions have closed. Your answer was not used.");
      return;
    }
    if (!response.ok) throw new Error(data.error || "Couldn't save your answer. Try again or skip.");
    questionInput.replaceChildren(); // acknowledged answer, no unsaved draft
    currentQuestion = null;
    questionBusy = false;
    const state = data.intake;
    if (state && Object.keys(state.completed || {}).length >= completedCount) {
      showQuestion(state, true);
    }
    if (lastPollState) {
      const recent = lastPollState;
      lastPollState = null;
      if (Object.keys(recent.completed || {}).length >= completedCount) showQuestion(recent);
    }
  } catch (error) {
    if (generation === requestGeneration) questionMessage.textContent = error.message;
  } finally {
    if (generation === requestGeneration) {
      questionBusy = false;
      controls.forEach(control => control.disabled = false);
      if (lastPollState) {
        const recent = lastPollState;
        lastPollState = null;
        if (Object.keys(recent.completed || {}).length >= completedCount) showQuestion(recent);
      }
    }
  }
}
questionForm?.addEventListener("submit", event => { event.preventDefault(); submitQuestion("answer"); });
document.querySelector("#question-skip")?.addEventListener("click", () => submitQuestion("skip"));
document.querySelector("#question-copy")?.addEventListener("click", async () => {
  try { await navigator.clipboard.writeText(questionDraft.value); questionMessage.textContent = "Draft copied."; }
  catch { questionDraft.focus(); questionDraft.select(); questionMessage.textContent = "Select and copy the draft."; }
});
function dismissQuestionDraft() {
  questionDraft.value = "";
  preservedDraft = null;
  currentQuestion = null;
  lateMode = false;
  questionInput.replaceChildren();
  questionPanel.hidden = true;
  if (report && !report.hidden) report.querySelector("#headline")?.focus({preventScroll:true});
}
document.querySelector("#question-dismiss")?.addEventListener("click", dismissQuestionDraft);
document.querySelector("#question-dismiss-draft")?.addEventListener("click", dismissQuestionDraft);
questionUseNext?.addEventListener("click", reuseQuestionDraft);
questionReuseCopy?.addEventListener("click", reuseQuestionDraft);

const scanConsent = document.querySelector("#active-scan-consent");
const scanTip = document.querySelector("#scan-tip");
const scanTipTrigger = document.querySelector(".scan-tip-trigger");
const scanOption = document.querySelector("#security-scan-option");
let tipPinned = false;
function showScanTip(visible) {
  if (!scanTip) return;
  scanTip.hidden = !visible;
  scanTipTrigger.setAttribute("aria-expanded", String(visible));
}
scanTipTrigger?.addEventListener("pointerenter", event => { if (event.pointerType === "mouse") showScanTip(true); });
scanOption?.addEventListener("pointerleave", () => { if (!tipPinned && document.activeElement !== scanTipTrigger) showScanTip(false); });
scanTipTrigger?.addEventListener("focus", () => showScanTip(true));
scanTipTrigger?.addEventListener("blur", () => { if (!tipPinned) showScanTip(false); });
scanTipTrigger?.addEventListener("click", () => { tipPinned = !tipPinned; showScanTip(tipPinned); });
scanOption?.addEventListener("keydown", event => {
  if (event.key === "Escape") { event.preventDefault(); tipPinned = false; showScanTip(false); }
});
document.addEventListener("pointerdown", event => {
  if (scanOption && !scanOption.contains(event.target)) { tipPinned = false; showScanTip(false); }
});
for (const field of [...precheckFields, ...(scanConsent ? [scanConsent] : [])]) {
  field.addEventListener("input", updatePrecheckConflict);
  field.addEventListener("change", updatePrecheckConflict);
}
function rememberJob(id) {
  // Store only the opaque, owner-scoped job reference, never URL or answers.
  try { if (id) sessionStorage.setItem(storageKey, id); else sessionStorage.removeItem(storageKey); } catch (_) {}
}
const desk = document.querySelector(".inspection-desk");
const anotherCheck = document.querySelector("#another-check");
const accountMenu = document.querySelector("#account-menu");
accountMenu?.addEventListener("keydown", event => {
  if (event.key === "Escape" && accountMenu.open) {
    event.preventDefault();
    accountMenu.open = false;
    accountMenu.querySelector("summary").focus();
  }
});
document.addEventListener("click", event => {
  if (accountMenu?.open && !accountMenu.contains(event.target)) accountMenu.open = false;
});
function revealSearch(focus = true) {
  if (!form) return;
  desk.dataset.stage = "entry";
  form.hidden = false;
  anotherCheck.hidden = true;
  if (focus) {
    const input = form.querySelector("#url");
    input.focus({preventScroll:true});
    input.select();
    input.scrollIntoView({block:"nearest",behavior:"instant"});
  }
}
anotherCheck?.addEventListener("click", () => revealSearch());
function showFinished() {
  if (!form) return;
  desk.dataset.stage = "report";
  form.hidden = true;
  anotherCheck.hidden = false;
  // Do not steal focus from an unsaved optional answer or in-flight save.
  if (!(questionPanel && !questionPanel.hidden)) {
    const headline = report.querySelector("#headline");
    headline?.focus({preventScroll:true});
    headline?.scrollIntoView({block:"nearest",behavior:"instant"});
  }
}

function setFormBusy(busy) {
  if (!form) return;
  form.querySelector('button[type="submit"]').disabled = busy;
  form.hidden = busy || desk.dataset.stage === "report";
  if (busy) { desk.dataset.stage = "checking"; anotherCheck.hidden = true; }
  form.querySelector("#url").readOnly = busy;
  if (scanConsent) {
    scanConsent.disabled = busy;
    if (!busy) scanConsent.checked = false;
  }
  if (busy) { tipPinned = false; showScanTip(false); }
  updatePrecheckConflict();
  if (busy) form.setAttribute("aria-busy", "true");
  else {
    form.removeAttribute("aria-busy");
    if (desk.dataset.stage === "checking") revealSearch(false);
  }
}
function resetQuestions() {
  requestGeneration++;
  checkStarted = Date.now();
  if (savedLabel) savedLabel.textContent = "";
  if (elapsedLabel) elapsedLabel.textContent = "Elapsed on this page: 0:00";
  currentQuestion = null; questionBusy = false;
  closedState = false; completedCount = 0; lastPollState = null;
  lateMode = false; checkFinished = false; preservedDraft = null;
  if (questionPanel) {
    questionPanel.hidden = true; questionInput.replaceChildren();
    // A late save from the previous generation cannot re-enable our new controls.
    questionForm.querySelectorAll("button,input,textarea").forEach(control => control.disabled = false);
    questionDraft.value = ""; questionLate.hidden = true;
    questionActions.hidden = false;
    draftActions.hidden = true;
    questionUseNext.disabled = true;
    questionReuseCopy.disabled = true;
    questionPanel.querySelector(".question-caption").textContent = "While we check · Optional";
    document.querySelector("#question-saved").textContent = "";
  }
}
async function pollJob(id, hostname = "") {
  activeJob = id;
  rememberJob(id);
  for (let step = 0; step < 180; step += 1) {
    const result = await api("/api/jobs/" + encodeURIComponent(id));
    if (!hostname && result.target && form) {
      form.querySelector("#url").value = result.target.url;
      try { hostname = new URL(result.target.url).hostname; } catch (_) {}
    }
    if (result.status === "done") {
      showReport(result.report, result.context);
      showProgress("done", "Report ready", "See what we found and what we could not check.", hostname);
      finishQuestionDraft();
      if (questionBusy) lastPollState = result.intake || {open:false,completed:{}};
      else if (!lateMode) {
        const uncertain = result.intake?.completed?.[currentQuestion] === "answer";
        closeQuestions(uncertain ? "Your report is ready. A response was saved, but we couldn't confirm it matches this draft." :
          "Your report is ready. This unsaved answer was not used.", true, uncertain);
      }
      rememberJob(null);
      showFinished();
      return;
    }
    if (result.status === "failed") {
      rememberJob(null);
      throw new Error("We could not finish this check. Try the same link again.");
    }
    if (result.status === "queued") {
      showProgress("queued", "Queued", "Waiting for your check to start.", hostname);
    } else if (result.status === "running") {
      const phaseLabels = {
        retailer: ["Checking the shop", "Reading the shop page and checking the link."],
        research: ["Researching products and reviews", "Looking for public product details and independent customer reviews."],
        business: ["Checking business details", "Looking for the operator, public register information and shopping policies."],
        ai: ["Preparing the summary", "Interpreting the evidence we found."],
        report: ["Finalising the report", "Putting the findings together."]
      };
      const phase = phaseLabels[result.phase];
      showProgress("running", phase?.[0] || "Checking sources", result.intake?.open ?
        "Research is running. You can answer the optional question or skip it." :
        phase?.[1] || "The investigation is running. We'll show the report when the checks finish.", hostname);
    }
    showQuestion(result.intake);
    await new Promise(resolve => setTimeout(resolve, 1000));
  }
  closeQuestions("This check is taking longer than usual. Your unsaved answer was not used.");
  showProgress("waiting", "Still waiting", "Reload this page or open History to retrieve the report. No new check is needed.", hostname);
}

form?.addEventListener("submit", async event => {
  event.preventDefault();
  if (form.querySelector('button[type="submit"]').disabled) return;
  const url = form.querySelector("#url").value.trim();
  const details = precheckValues();
  const payload = {url, region: "AUTO", intake: !Object.keys(details).length, ...details};
  const scans = scanConsent?.checked ? JSON.parse(scanConsent.dataset.providers) : [];
  if (scans.length && Object.keys(details).length) {
    updatePrecheckConflict();
    precheckConflict?.scrollIntoView({block:"nearest",behavior:"instant"});
    scanConsent?.focus({preventScroll:true});
    return;
  }
  if (scans.length) { payload.active_scans = scans; payload.intake = false; }
  if (refreshNext) { payload.refresh = true; refreshNext = false; }
  let hostname = "";
  try { hostname = new URL(url.includes("://") ? url : "https://" + url).hostname; } catch (_) {}
  setFormBusy(true); resetQuestions();
  report.hidden = true;
  showProgress("starting", "Sending link", "", hostname);
  status.tabIndex = -1;
  status.focus({preventScroll:true});
  status.scrollIntoView({block:"nearest",behavior:"instant"});
  try {
    const {id} = await api("/api/jobs", {
      method: "POST", headers: {"Content-Type":"application/json", "X-CSRF-Token":csrf},
      body: JSON.stringify(payload)
    });
    clearPrecheck(); // only after the server has accepted the check
    await pollJob(id, hostname);
  } catch (error) {
    finishQuestionDraft();
    closeQuestions("Your unsaved answer was not used.");
    showProgress("error", "Could not finish the check", error.message, hostname);
  } finally {
    setFormBusy(false);
  }
});

// A reload resumes the owner's active investigation without re-running it.
if (form) {
  let resume = null;
  try { resume = sessionStorage.getItem(storageKey); } catch (_) {}
  if (resume && /^[A-Za-z0-9_-]{16,80}$/.test(resume)) {
    setFormBusy(true); resetQuestions();
    showProgress("starting", "Resuming your check", "");
    status.tabIndex = -1; status.focus({preventScroll:true});
    pollJob(resume).catch(error => {
      rememberJob(null);
      finishQuestionDraft();
      closeQuestions("Could not resume this check.");
      showProgress("error", "Could not resume the check", error.message);
    }).finally(() => setFormBusy(false));
  }
}

document.querySelector("#logout")?.addEventListener("click", async () => {
  try {
    await api("/logout", { method: "POST", headers: { "X-CSRF-Token": csrf } });
    rememberJob(null);
    window.location.assign("/");
  } catch (error) {
    showProgress("error", "Could not sign out", error.message, "");
  }
});
