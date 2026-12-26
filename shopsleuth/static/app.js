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
  if (!panel.hidden && panel.dataset.state === state && status.textContent.includes(title)) return;
  panel.dataset.state = state;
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
  const data = [
    ["Business identity", identity.status === "conflicting" ? "Sources report conflicting business identities. Verify the business before paying." :
      identity.status === "reported" ? "Published business name" + (identityNames.length ? ": " + identityNames.join(", ") : " found") + "." :
        "No business identity confirmed.", identity.evidence_ids],
    ["Marketplace sellers", merchant.marketplace?.status === "reported" ?
      "Third-party selling is reported. Check the seller named on the item, not just the website." :
      "It is not confirmed whether the platform has third-party sellers.", merchant.marketplace?.evidence_ids],
    ["Returns and buyer protection", merchant.policies?.status === "reported" ?
      "Published policy information found. Check which terms apply to your purchase." : "Returns or buyer protection terms could not be verified.", merchant.policies?.evidence_ids]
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
  append(section, "small", coverage.registry_verified ?
    "Business registry evidence matched. This is not a guarantee of reliability." :
    "Business identity and policies are published claims unless independently corroborated. Registry verification not completed.");
}

function shoppingOverview(parent, shopping, evidence) {
  const productApplicable = shopping.mode !== "merchant" && shopping.product?.applicable !== false;
  const priceApplicable = productApplicable && shopping.price_applicable !== false;
  const overview = append(parent, "div", "", "shopping-overview");
  overview.dataset.mode = productApplicable ? "product" : "merchant";
  const cards = append(overview, "div", "", "shopping-cards");
  cards.dataset.mode = overview.dataset.mode;
  const ratings = [["website", "Shop reputation"]];
  if (productApplicable && shopping.product) ratings.push(["product", "Product reputation"]);
  for (const [key, title] of ratings) {
    const rating = shopping[key];
    const card = append(cards, "section", "", "shopping-card");
    append(card, "h3", title);
    append(card, "strong", Number.isFinite(rating.score) ? rating.score + "/100" : rating.label, "shopping-score");
    if (Number.isFinite(rating.score)) {
      append(card, "p", rating.label, "shopping-label");
      const meter = append(card, "meter");
      meter.min = 0; meter.max = 100; meter.value = rating.score;
      meter.setAttribute("aria-label", title + " published review rating");
    }
    append(card, "p", rating.detail);
    if (key === "website" && rating.safety) append(card, "p", rating.safety, "shopping-safety");
    append(card, "small", rating.sources + (rating.sources === 1 ? " review source" : " review sources") + " · Confidence: " + rating.confidence);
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
    append(price, "p", shopping.offers.length ? shopping.offers.length + (shopping.offers.length === 1 ? " lower-priced matching listing found." : " lower-priced matching listings found.") : "No cheaper identical product was verified.");
  }
  merchantContext(overview, shopping.merchant, evidence);
  if (productApplicable && shopping.product?.hint && !listing) {
    const hint = shopping.product.hint;
    const section = append(parent, "section", "", "research-context");
    append(section, "h3", "Product details you supplied");
    append(section, "p", [hint.name, hint.brand, hint.mpn, hint.gtin].filter(value => typeof value === "string" && value).join(" · "));
    append(section, "small", "These details are a research lead, not a verified product identity.");
  }
  if (priceApplicable && Array.isArray(shopping.price_history) && shopping.price_history.length) {
    const section = append(parent, "section", "", "shopping-list price-history");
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
    }
  }
  const next = append(parent, "section", "", "shopping-next");
  append(next, "h3", "What should I do?");
  append(next, "p", shopping.advice);
  if (shopping.warnings?.length) {
    const warnings = append(next, "ul", "", "shopping-warnings");
    for (const warning of shopping.warnings) append(warnings, "li", warning);
  }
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
    append(next, "strong", "Checks completed");
    const checked = append(next, "div", "", "research-coverage");
    for (const check of checks) append(checked, "span", check);
  } else append(next, "small", "Too little information was available.");
  append(next, "small", "More relevant, independent evidence can improve confidence. A review score is not a probability of safety.");
  if (form) {
    const again = append(next, "button", "Check again with fresh sources", "secondary");
    again.type = "button";
    again.addEventListener("click", () => { if (!form.querySelector("button").disabled) { refreshNext = true; form.requestSubmit(); } });
  }
  if (productApplicable && Array.isArray(shopping.listings) &&
      (priceApplicable || shopping.listings.length || shopping.possible_matches.length)) regionalListings(parent, shopping, priceApplicable);
  else if (priceApplicable && shopping.offers.length) {
    const list = append(parent, "section", "", "shopping-list");
    append(list, "h3", "Cheaper matching listings");
    for (const offer of shopping.offers) {
      const row = append(list, "article", "", "shopping-row");
      safeEvidenceLink(row, offer.retailer, offer.url);
      append(row, "strong", offer.currency + " " + offer.price + " · Save " + offer.currency + " " + offer.saving);
      append(row, "small", offer.note);
    }
  }
  if (listing?.published_rating || shopping.reviews.length) {
    const list = append(parent, "section", "", "shopping-list");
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
    const list = append(parent, "section", "", "shopping-list");
    append(list, "h3", "Possible similar or shared-model products");
    append(list, "p", "These may help identify a manufacturer or relabelled item, but are not proof of an identical product, dropshipping or a scam.");
    for (const match of shopping.possible_matches) {
      const row = append(list, "article", "", "shopping-row");
      safeEvidenceLink(row, match.retailer, match.url);
      append(row, "small", match.reason);
    }
  }
}

function showReport(result, context) {
  report.replaceChildren();
  report.dataset.outcome = result.recommendation === "Avoid" || result.decision?.label === "Avoid this link" ? "avoid" : "limited";
  const summary = append(report, "div", "", "report-summary");
  const meta = append(summary, "div", "", "report-meta");
  append(meta, "p", result.shopping?.mode === "merchant" ? "Shop investigation" : "Check results", "section-label");
  append(meta, "span", "Confidence in these findings: " + (result.decision?.confidence || result.confidence), "confidence");
  const headline = append(summary, "h2", result.decision?.label || (result.shopping ? (result.recommendation === "Avoid" ? "Avoid this link" : result.recommendation === "Caution" ? "Be cautious about this link" : Number.isFinite(result.shopping.website.score) && result.shopping.website.score < 50 ? "Be cautious about this shop" : "Check before you buy") : result.recommendation));
  headline.id = "headline";
  headline.tabIndex = -1;
  append(summary, "p", result.summary);
  if (result.decision?.detail && result.decision.detail !== result.summary) {
    const reason = append(summary, "p", result.decision.detail);
    evidenceCitations(reason, result.decision.evidence_ids, result.evidence);
  }
  if (result.ai_explanation) {
    const explanation = append(summary, "div", "", "report-explanation");
    append(explanation, "h3", "AI-assisted assessment");
    append(explanation, "p", result.ai_explanation.summary);
    append(explanation, "small", "AI interprets available findings and may be wrong. Review the supporting evidence.");
    evidenceCitations(explanation, result.ai_explanation.evidence_ids, result.evidence);
  } else if (result.ai_status === "unavailable" || result.ai_status === "not_configured") {
    append(summary, "p", result.ai_status === "not_configured" ?
      "AI analysis is not configured. The report uses the evidence we could gather." :
      "AI analysis was unavailable. The report uses the evidence we could gather.", "field-help");
  }
  if (result.shopping) shoppingOverview(summary, result.shopping, result.evidence);
  if (context && (context.source && context.source !== "Not specified" || context.notes)) {
    const privateContext = append(summary, "section", "", "private-context");
    append(privateContext, "h3", "Your private notes and source");
    if (context.source && context.source !== "Not specified") append(privateContext, "p", "Seen on: " + context.source);
    if (context.notes) append(privateContext, "p", context.notes, "private-notes");
  }
  let evidenceParent = report;
  if (result.shopping) {
    evidenceParent = append(report, "details", "", "shopping-details");
    append(evidenceParent, "summary", "See all sources and checks");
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

const productControls = form ? ["product_name", "product_brand", "product_model", "product_barcode"]
  .map(name => form.elements[name]).filter(Boolean) : [];
function syncClueSafety() {
  if (!form) return;
  const hasClues = productControls.some(control => control.value.trim());
  const note = form.querySelector("#clue-scan-note");
  if (note) note.hidden = !hasClues;
  for (const scan of form.querySelectorAll('input[name="active_scans"]')) {
    scan.disabled = hasClues || form.getAttribute("aria-busy") === "true";
    if (hasClues) scan.checked = false;
  }
}
for (const control of productControls) control.addEventListener("input", syncClueSafety);
syncClueSafety();

form?.addEventListener("submit", async event => {
  event.preventDefault();
  const input = form.querySelector("#url");
  const button = form.querySelector("button");
  if (button.disabled) return;
  const url = input.value;
  const source = form.querySelector("#source");
  const country = form.elements.region;
  const notes = form.querySelector("#notes");
  const payload = {url};
  for (const control of productControls) {
    if (control.value.trim()) payload[control.name] = control.value.trim();
    control.disabled = true;
  }
  const scanControls = [...form.querySelectorAll('input[name="active_scans"]')];
  const scans = scanControls.filter(c => c.checked).map(c => c.value);
  if (scans.length) payload.active_scans = scans;
  for (const control of scanControls) control.disabled = true;
  if (refreshNext) { payload.refresh = true; refreshNext = false; }
  if (country?.value) payload.region = country.value;
  const selectedSource = form.elements.source.value;
  if (selectedSource) payload.source = selectedSource;
  if (notes.value.trim()) payload.notes = notes.value;
  for (const control of [source, notes, country].filter(Boolean)) control.disabled = true;
  let hostname = "";
  try { hostname = new URL(url).hostname; } catch { /* Server validates the submitted URL. */ }
  button.disabled = true;
  input.readOnly = true;
  form.setAttribute("aria-busy", "true");
  report.hidden = true;
  showProgress("starting", "Sending link", "", hostname);
  try {
    const { id } = await api("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify(payload),
    });
    for (let step = 0; step < 120; step += 1) {
      const result = await api("/api/jobs/" + encodeURIComponent(id));
      if (result.status === "done") {
        showReport(result.report, result.context);
        showProgress("done", "Report ready", "See what we found and what we could not check.", hostname);
        return;
      }
      if (result.status === "failed") throw new Error("We could not finish this check. Try the same link again.");
      if (result.status === "queued") {
        showProgress("queued", "Queued", "Waiting for your check to start.", hostname);
      } else if (result.status === "running") {
        showProgress("running", "Checking sources", "We are looking for information from available sources.", hostname);
      }
      await new Promise(resolve => setTimeout(resolve, 1500));
    }
    showProgress("waiting", "Still waiting", "This check is taking longer than usual. Check the same link again to try retrieving the result.", hostname);
  } catch (error) {
    showProgress("error", "Could not finish the check", error.message, hostname);
  } finally {
    button.disabled = false;
    input.readOnly = false;
    for (const control of [source, notes, country].filter(Boolean)) control.disabled = false;
    for (const control of scanControls) { control.disabled = false; control.checked = false; }
    for (const control of productControls) control.disabled = false;
    form.removeAttribute("aria-busy");
    syncClueSafety();
  }
});

document.querySelector("#logout")?.addEventListener("click", async () => {
  try {
    await api("/logout", { method: "POST", headers: { "X-CSRF-Token": csrf } });
    window.location.assign("/");
  } catch (error) {
    showProgress("error", "Could not sign out", error.message, "");
  }
});
