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

function bestAlternative(parent, shopping) {
  const original = shopping.product?.listing;
  if (!original || !original.currency || !Number.isFinite(Number(original.price))) return;
  const candidates = (Array.isArray(shopping.listings) ? shopping.listings : shopping.offers || [])
    .filter(row => row.currency === original.currency && Number.isFinite(Number(row.price)) &&
      Number(row.price) > 0 && Number(row.price) < Number(original.price) &&
      Number(row.listed_saving || row.saving) > 0 && row.stock !== "OutOfStock");
  if (!candidates.length) return;
  // Local matching listings are preferred, not compared across currencies.
  const local = shopping.region !== "WORLD" ? candidates.filter(row => row.region === "local") : [];
  const best = [...(local.length ? local : candidates)].sort((a,b) => Number(a.price)-Number(b.price))[0];
  const section = append(parent, "section", "", "best-alternative");
  append(section, "h3", local.length ? "Lowest matching local price we found" : "Lower-priced matching listing");
  const row = append(section, "div", "", "best-alternative-price");
  append(row, "strong", best.currency + " " + best.price);
  append(row, "span", "Listed saving " + best.currency + " " + (best.listed_saving || best.saving));
  const link = safeEvidenceLink(section, "View listing at " + best.retailer, best.url);
  link.classList.add("button", "secondary");
  if (best.seller_country) append(section, "small", "Seller lists " + best.seller_country + ".");
  append(section, "small", "Listed price only. Verify seller, delivery and checkout total.");
  return true;
}

function regionalListings(parent, shopping, priceApplicable = true) {
  const section = append(parent, "section", "", "shopping-list");
  append(section, "h3", priceApplicable ? "Alternative listings by country" : "Possible product references by country");
  if (!priceApplicable) append(section, "p", "The original product was not verified. These are research leads, not confirmed cheaper or identical items.");
  const marketMessages = {
    seller: "Shopping country detected from the seller's listed country: ",
    currency_domain: "Shopping country estimated from the listed currency and website: ",
    currency: "Shopping country estimated from the listed currency: ",
    domain: "Shopping country estimated from the website's country domain: "
  };
  const worldwideMessage = shopping.region_source === "conflict" ?
    "The listing gives conflicting country clues. Searching worldwide instead." :
    shopping.region_source === "unknown" ?
      "Not enough information to estimate a shopping country. Searching worldwide instead." :
      "Worldwide search. Choose a shopping country to separate local results.";
  append(section, "p", shopping.region === "WORLD" ? worldwideMessage :
      ((marketMessages[shopping.region_source] || "Shopping in ") + shopping.region_name + "."));
  if (shopping.seller_country) append(section, "p", "The submitted listing's seller reports " + shopping.seller_country + ".");
  append(section, "small", "A shopping country is not proof of stock, product origin or delivery. Alternative seller countries are shown only when listed by the seller.");
  const groups = shopping.region === "WORLD" ? [["worldwide","Worldwide sellers"],["unknown","Seller country not confirmed"]] :
    [["local","In " + shopping.region_name],["worldwide","Other countries"],["unknown","Seller country not confirmed"]];
  for (const [key,title] of groups) {
    const group = append(section, "div", "", "shopping-market");
    append(group, "h4", title);
    const rows = shopping.listings.filter(item => item.region === key);
    const leads = shopping.possible_matches.filter(item => (item.region || "unknown") === key);
    if (!rows.length && !leads.length) append(group, "p", "No matching listing verified in this group.");
    for (const offer of rows) {
      const row = append(group, "article", "", "shopping-row");
      safeEvidenceLink(row, offer.retailer, offer.url);
      append(row, "strong", (priceApplicable ? "Matching product" : "Product reference") + (offer.price && offer.currency ? " · " + offer.currency + " " + offer.price : " · Price not confirmed"));
      if (offer.seller_country) append(row, "small", "Seller lists " + offer.seller_country);
      if (priceApplicable && offer.listed_saving) append(row, "small", "Listed item price lower by " + offer.currency + " " + offer.listed_saving + " (not including shipping)");
      if (offer.stock === "OutOfStock") append(row, "small", "Listed as out of stock");
      append(row, "small", offer.delivery_listed ? "Delivery to your chosen country is listed. Check at checkout." : "Delivery to your chosen country and total cost are not confirmed.");
      append(row, "small", offer.note);
    }
    for (const match of leads) {
      const row = append(group, "article", "", "shopping-row");
      safeEvidenceLink(row, match.retailer, match.url);
      append(row, "strong", "Possible similar or shared-model product");
      if (match.seller_country) append(row, "small", "Seller lists " + match.seller_country);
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
    const link = append(links, "a", id);
    link.href = "#evidence-" + id;
    link.setAttribute("aria-label", "View source " + id);
    link.addEventListener("click", () => {
      const details = report.querySelector(".shopping-details");
      if (details) details.open = true;
    });
  }
}

function merchantContext(parent, merchant, evidence) {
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
    ["Business identity", identity.status === "conflicting" ? "Sources report conflicting business identities. Verify the business before paying." :
      identity.status === "reported" ? (identityNames.length ? "Published business name: " + identityNames.join(", ") + ". Not independently confirmed." : "A source reports a relationship or registration; the business name is not confirmed." + quotes(identity.evidence_ids)) :
        "No business identity confirmed.", identity.evidence_ids],
    ["Marketplace sellers", merchant.marketplace?.status === "reported" ?
      "Third-party selling is reported. Check the seller named on the item, not just the website." :
      "It is not confirmed whether the platform has third-party sellers.", merchant.marketplace?.evidence_ids],
    ["Returns and buyer protection", merchant.policies?.status === "reported" ?
      "A source reports policy information. Check which terms apply to your purchase." + quotes(merchant.policies?.evidence_ids) : "Returns or buyer protection terms could not be verified.", merchant.policies?.evidence_ids]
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
      (coverage.independent_sources ? " · " + coverage.independent_sources + " independent rating publisher(s)" : ""));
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

function shoppingOverview(parent, detailsParent, shopping, evidence) {
  const productApplicable = shopping.mode !== "merchant" && shopping.product?.applicable !== false;
  const priceApplicable = productApplicable && shopping.price_applicable !== false;
  const overview = append(parent, "div", "", "shopping-overview");
  overview.dataset.mode = productApplicable ? "product" : "merchant";
  const cards = append(overview, "div", "", "shopping-cards");
  cards.dataset.mode = productApplicable && !priceApplicable ? "product-limited" : overview.dataset.mode;
  const ratings = [["website", "Shop reputation"]];
  if (productApplicable && shopping.product) ratings.push(["product", "Product reputation"]);
  for (const [key, title] of ratings) {
    const rating = shopping[key];
    const card = append(cards, "section", "", "shopping-card");
    append(card, "h3", title);
    append(card, "strong", Number.isFinite(rating.score) ? rating.score + "/100" :
      rating.label === "Not rated" ? "Not enough information" : rating.label, "shopping-score");
    if (Number.isFinite(rating.score)) {
      append(card, "p", rating.label, "shopping-label");
      const meter = append(card, "meter");
      meter.min = 0; meter.max = 100; meter.value = rating.score;
      meter.setAttribute("aria-label", title + " published review rating");
    }
    append(card, "p", Number.isFinite(rating.score) ? "Based on published reviews, not a safety rating." : rating.detail);
    if (key === "website" && rating.safety &&
        (/concern|known threat reported$|unavailable/i.test(rating.safety) && !rating.safety.startsWith("No known")))
      append(card, "p", rating.safety, "shopping-safety");
  }
  const listing = productApplicable ? shopping.product?.listing : null;
  if (priceApplicable) {
    const price = append(cards, "section", "", "shopping-card");
    append(price, "h3", "Price comparison");
    if (listing?.price && listing.currency) {
      append(price, "strong", listing.currency + " " + listing.price, "shopping-score");
      append(price, "p", listing.name);
      if (listing.stock === "InStock") append(price, "small", "Listed as in stock. Not checked at checkout.");
    } else append(price, "strong", "Price not confirmed", "shopping-score");
    if (!bestAlternative(price, shopping)) {
      append(price, "p", shopping.offers.length ? "Lower-priced listings found. Compare listings below." : "No cheaper identical product was verified.");
    }
  }
  const investigationDetails = append(detailsParent, "section", "", "report-explanation");
  append(investigationDetails, "h3", "Shop details and checks");
  merchantContext(investigationDetails, shopping.merchant, evidence);
  if (productApplicable && shopping.product?.lead && !listing) {
    const lead = shopping.product.lead;
    const section = append(investigationDetails, "section", "", "research-context");
    append(section, "h3", "Possible product");
    append(section, "p", lead.title);
    append(section, "small", "A search index listed this title, but the shop page could not be verified.");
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
        append(row, "strong", currency + " " + item.price);
        append(row, "small", (item.retailer || "Retailer") + (Number.isNaN(observed.getTime()) ? "" : " · " + observed.toLocaleDateString("en-NZ")));
      }
    }
  }
  if (!productApplicable) append(parent, "p", "This is a shop-level check. Paste a specific product link if you want product reviews and price comparisons.", "field-help");
  if (productApplicable) {
    const recallSignals = evidence.filter(item => Array.isArray(item.signals) &&
      (item.signals.includes("verified_product_recall") || item.signals.includes("possible_product_recall")));
    if (recallSignals.length) {
      const verified = recallSignals.some(item => item.signals.includes("verified_product_recall"));
      const caution = append(parent, "section", "", "research-context recall-warning");
      caution.dataset.verified = String(verified);
      append(caution, "h3", verified ? "Product recall match reported" : "Possible product recall");
      append(caution, "p", verified ? "Check the official recall instructions and exact affected model or batch before buying or using the item." :
        "A similar product or model appears in a recall notice. Confirm the exact item and variant with the official source.");
      evidenceCitations(caution, recallSignals.map(item => item.id), evidence);
      append(caution, "small", "No recall found is not a guarantee of safety.");
      parent.insertBefore(caution, overview);
    }
  }
  const next = append(parent, "section", "", "shopping-next");
  append(next, "h3", "What should I do?");
  append(next, "p", shopping.advice);
  if (shopping.warnings?.length) {
    const warnings = append(next, "ul", "", "shopping-warnings");
    for (const warning of shopping.warnings) append(warnings, "li", warning);
  }
  parent.insertBefore(next, overview);
  const coverage = shopping.coverage;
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
  append(investigationDetails, "small", "Review scores are published ratings, not a probability of safety. More independent evidence can improve confidence.");
  if (productApplicable && Array.isArray(shopping.listings) &&
      (shopping.listings.length || shopping.possible_matches.length)) regionalListings(disclosure(parent, "Compare all alternative listings"), shopping, priceApplicable);
  else if (priceApplicable && shopping.offers.length) {
    const list = append(disclosure(parent, "Compare all matching listings"), "section", "", "shopping-list");
    append(list, "h3", "Cheaper matching listings");
    for (const offer of shopping.offers) {
      const row = append(list, "article", "", "shopping-row");
      safeEvidenceLink(row, offer.retailer, offer.url);
      append(row, "strong", offer.currency + " " + offer.price + " · Save " + offer.currency + " " + offer.saving);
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
      append(row, "small", review.count + " published ratings or reviews. Authenticity not verified.");
    }
  }
  if (productApplicable && !Array.isArray(shopping.listings) && shopping.possible_matches.length) {
    const list = append(disclosure(parent, "Possible similar or shared-model products"), "section", "", "shopping-list");
    append(list, "h3", "Possible similar or shared-model products");
    append(list, "p", "These may help identify a manufacturer or relabelled item, but are not proof of an identical product, dropshipping or a scam.");
    for (const match of shopping.possible_matches) {
      const row = append(list, "article", "", "shopping-row");
      safeEvidenceLink(row, match.retailer, match.url);
      append(row, "small", match.reason);
    }
  }
  if (form) {
    const again = append(parent, "button", "Check again with fresh sources", "secondary refresh-investigation");
    again.type = "button";
    again.addEventListener("click", () => { if (!form.querySelector("button").disabled) { revealSearch(false); refreshNext = true; form.requestSubmit(); } });
  }
}

function showReport(result, context) {
  report.replaceChildren();
  report.dataset.outcome = result.recommendation === "Avoid" || result.decision?.label === "Avoid this link" ? "avoid" : "limited";
  const summary = append(report, "div", "", "report-summary");
  const meta = append(summary, "div", "", "report-meta");
  append(meta, "p", result.shopping?.mode === "merchant" ? "Shop investigation" : "Check results", "section-label");
  const confidence = result.decision?.confidence || result.confidence;
  append(meta, "span", (confidence === "Low" ? "Limited evidence" :
    confidence === "Moderate" ? "Several findings" : "Strong evidence"), "confidence");
  const headline = append(summary, "h2", result.decision?.label || (result.shopping ? (result.recommendation === "Avoid" ? "Avoid this link" : result.recommendation === "Caution" ? "Be cautious about this link" : Number.isFinite(result.shopping.website.score) && result.shopping.website.score < 50 ? "Be cautious about this shop" : "Check before you buy") : result.recommendation));
  headline.id = "headline";
  headline.tabIndex = -1;
  append(summary, "p", result.summary);
  if (result.decision?.detail && result.decision.detail !== result.summary && !result.shopping) {
    const reason = append(summary, "p", result.decision.detail);
    evidenceCitations(reason, result.decision.evidence_ids, result.evidence);
  }
  if (result.ai_status === "unavailable") {
    append(summary, "p", "AI analysis was unavailable. The report uses the evidence we could gather.", "field-help");
  }
  const evidenceParent = append(report, "details", "", "shopping-details");
  append(evidenceParent, "summary", "See all sources and checks");
  if (result.shopping) shoppingOverview(summary, evidenceParent, result.shopping, result.evidence);
  if (result.ai_explanation) {
    const explanation = append(evidenceParent, "section", "", "report-explanation");
    append(explanation, "h3", "AI-assisted assessment");
    append(explanation, "p", result.ai_explanation.summary);
    append(explanation, "small", "AI interprets available findings and may be wrong. Review the supporting evidence.");
    evidenceCitations(explanation, result.ai_explanation.evidence_ids, result.evidence);
    // The verdict and practical next step remain ahead of the AI commentary.
  } else if (result.ai_status === "not_configured") {
    append(summary, "p", "AI analysis is not configured. The report uses the evidence we could gather.", "field-help");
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
  append(evidence, "h3", "Evidence");
  if (!result.evidence.length) append(evidence, "p", "We found no evidence to help assess this shop.");
  for (const item of result.evidence) {
    const block = append(evidence, "article", "", "evidence");
    if (typeof item.id === "string" && /^E\d+$/.test(item.id)) block.id = "evidence-" + item.id;
    const heading = append(block, "div", "", "evidence-heading");
    append(heading, "span", item.id, "evidence-id");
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
const questionTitle = document.querySelector("#question-title");
const questionHelp = document.querySelector("#question-help");
const questionFields = {
  product_name: ["What's the product called?", "Public product name", "e.g. Cordless desk lamp", 120],
  product_brand: ["Do you know the brand?", "Public brand", "e.g. Example", 60],
  product_model: ["Does it have a model number?", "Public model or SKU", "e.g. LAMP-01", 48],
  product_barcode: ["Can you find a barcode?", "Public barcode (GTIN)", "8, 12, 13 or 14 digits", 14],
  source: ["Where did you discover it?", "", "", 0],
  notes: ["Anything you'd like to remember?", "Private notes", "e.g. Check their return policy", 600]
};
const productHelp = "Public product details only. We may search for them if the page can't be read. Answered checks are private: no guest links or community stats.";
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
const regionFilter = document.querySelector("#region-filter");
const regionSelect = document.querySelector("#shopping-region");
regionFilter?.addEventListener("input", () => {
  const query = regionFilter.value.trim().toLocaleLowerCase();
  for (const option of regionSelect.options) {
    option.hidden = !option.selected && option.value !== "AUTO" && option.value !== "WORLD" &&
      !option.textContent.toLocaleLowerCase().includes(query) && option.value.toLowerCase() !== query;
  }
  for (const group of regionSelect.querySelectorAll("optgroup")) group.hidden = [...group.children].every(option => option.hidden);
});
regionSelect?.addEventListener("change", () => {
  regionFilter.value = "";
  regionFilter.dispatchEvent(new Event("input"));
});

function readCurrentAnswer() {
  if (currentQuestion === "source") return questionInput?.querySelector(":checked")?.value || "";
  return questionInput?.querySelector("input,textarea")?.value || "";
}
function closeQuestions(message, preserveDraft = true, mayHaveSaved = false) {
  if (!questionPanel || closedState) return;
  closedState = true;
  const hadFocus = questionForm.contains(document.activeElement);
  const draft = preserveDraft ? (currentQuestion === "source" ? questionInput.querySelector(":checked")?.closest("label")?.textContent.trim() || "" : readCurrentAnswer().trim()) : "";
  questionForm.hidden = true;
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

function showQuestion(state, moveFocus = false) {
  if (!questionPanel || closedState) return;
  if (questionBusy) { lastPollState = state; return; }
  if (state && Object.keys(state.completed || {}).length < completedCount) return;
  if (!state || !state.open || !questionFields[state.question]) {
    const uncertain = state?.completed?.[currentQuestion] === "answer";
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
  const [title, label, placeholder, length] = questionFields[currentQuestion];
  questionTitle.textContent = title;
  questionHelp.textContent = currentQuestion === "source"
    ? "This answer never goes to search services. Answered checks are private: no guest links or community stats."
    : currentQuestion === "notes"
      ? "Add a private reminder, not sensitive details. Notes never go to search services. Answered checks are private: no guest links or community stats."
      : productHelp;
  questionInput.replaceChildren();
  if (currentQuestion === "source") {
    questionInput.append(document.querySelector("#question-sources").content.cloneNode(true));
  } else {
    const fieldLabel = append(questionInput, "label", label);
    fieldLabel.htmlFor = "question-value";
    const field = append(questionInput, currentQuestion === "notes" ? "textarea" : "input");
    field.id = "question-value";
    field.name = currentQuestion;
    field.maxLength = length;
    field.placeholder = placeholder;
    field.setAttribute("aria-describedby", "question-help");
    field.autocomplete = "off";
    if (currentQuestion === "notes") field.rows = 3;
    else field.type = "text";
    if (currentQuestion === "product_barcode") field.inputMode = "numeric";
  }
  questionForm.hidden = false;
  questionLate.hidden = true;
  questionPanel.hidden = false;
  questionMessage.textContent = "";
  // Animate only the new question heading, never the reading area.
  questionTitle.classList.remove("question-enter");
  requestAnimationFrame(() => questionTitle.classList.add("question-enter"));
  if (moveFocus || document.activeElement === status) {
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
document.querySelector("#question-finish")?.addEventListener("click", () => submitQuestion("finish"));
document.querySelector("#question-copy")?.addEventListener("click", async () => {
  try { await navigator.clipboard.writeText(questionDraft.value); questionMessage.textContent = "Draft copied."; }
  catch { questionDraft.focus(); questionDraft.select(); questionMessage.textContent = "Select and copy the draft."; }
});
document.querySelector("#question-dismiss")?.addEventListener("click", () => {
  questionDraft.value = "";
  questionPanel.hidden = true;
  if (report && !report.hidden) report.querySelector("#headline")?.focus({preventScroll:true});
});

const scanControls = form ? [...form.querySelectorAll('input[name="active_scans"]')] : [];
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
  form.elements.region.disabled = busy;
  for (const control of scanControls) {
    control.disabled = busy;
    if (!busy) control.checked = false;
  }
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
  if (questionPanel) {
    questionPanel.hidden = true; questionInput.replaceChildren();
    // A late save from the previous generation cannot re-enable our new controls.
    questionForm.querySelectorAll("button,input,textarea").forEach(control => control.disabled = false);
    questionDraft.value = ""; questionLate.hidden = true;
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
      form.elements.region.value = result.target.region;
      try { hostname = new URL(result.target.url).hostname; } catch (_) {}
    }
    if (result.status === "done") {
      showReport(result.report, result.context);
      showProgress("done", "Report ready", "See what we found and what we could not check.", hostname);
      if (questionBusy) lastPollState = result.intake || {open:false,completed:{}};
      else {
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
      showProgress("running", "Checking sources", result.intake?.open ?
        "Gathering information. Optional questions can help identify your item." :
        "The investigation is running. We'll show the report when the checks finish.", hostname);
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
  const payload = {url, intake: true};
  const scans = scanControls.filter(c => c.checked).map(c => c.value);
  if (scans.length) { payload.active_scans = scans; payload.intake = false; }
  if (refreshNext) { payload.refresh = true; refreshNext = false; }
  if (form.elements.region.value) payload.region = form.elements.region.value;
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
    await pollJob(id, hostname);
  } catch (error) {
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
