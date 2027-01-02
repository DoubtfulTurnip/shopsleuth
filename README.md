<p align="center">
  <img src="shopsleuth/static/mark.svg" width="64" height="64" alt="ShopSleuth mark">
</p>

<h1 align="center">ShopSleuth</h1>

<p align="center"><strong>Check before you buy.</strong></p>
<p align="center">An NZ-first, self-hosted shopping research assistant for checking shop reputation, product reviews, prices and warning signs before buying.</p>

[![Latest release](https://img.shields.io/github/v/release/DoubtfulTurnip/shopsleuth)](https://github.com/DoubtfulTurnip/shopsleuth/releases/latest) [![Workflow status](https://github.com/DoubtfulTurnip/shopsleuth/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/DoubtfulTurnip/shopsleuth/actions/workflows/ci.yml) [![License](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

[Container image](https://github.com/users/DoubtfulTurnip/packages/container/package/shopsleuth-public) | [Release notes](https://github.com/DoubtfulTurnip/shopsleuth/releases/latest)

I build and maintain this project primarily for my own use, with substantial help from AI. I share it in the hope it may be useful to others; feedback is welcome.

**Contents:** [Overview](#overview) | [Quick start](#quick-start) | [Integrations](#integrations) | [Administration](#administration) | [Privacy and security](#privacy-and-security) | [Storage, updates and recovery](#storage-updates-and-recovery) | [Development](#development) | [Licence](#licence)

![ShopSleuth at-a-glance evidence report with a fictional desk lamp example](docs/images/shopsleuth-example.png)

*Interface preview generated using synthetic fixture data. It is not a live retailer investigation.*

## Overview

ShopSleuth helps you investigate a public retailer or product link before making a purchase. It shows the evidence it found, where that evidence came from, and what remains unverified.

> [!IMPORTANT]
> ShopSleuth is an evidence assistant, **not** a trust certification, fraud detector or price guarantee. A working website, search reference or absence of a threat match is not proof of safety. Always check the merchant, final price, availability and payment terms independently.

### How it works

1. **Paste a link.** Enter a public retailer or product URL and let the shopping country be detected automatically. Optionally choose where you discovered the item or explicitly opt in to configured external security scans using the tickbox (these options cannot be combined). No product name, brand, SKU or barcode is required. Sensitivity is classified automatically for statistics.
2. **Gather evidence.** The background worker can retrieve the retailer's public page and query enabled independent sources. The single optional discovery-source question does not delay the report. When research locks in the submitted answers, an unfinished question can stay editable as a local draft for a follow-up check; no new investigation starts automatically.
3. **Investigate the merchant and product.** Continue checking independent sources even if the shop refuses a direct request. Prioritise attributable corporate, official register and merchant policy sources; for product checks, use known identifiers to verify relevant alternatives and recall notices. When a retailer refuses access, clearly labelled independent product leads may still help, without retrying the blocked page or inventing original product details.
4. **Review the report.** See a simple buying recommendation, then separate A–F website reputation and product reputation grades (with plus/minus nuance where supported), a plain-English AI assessment (or a source-specific fallback), named published ratings, qualitative warning bars and independently read value comparisons, including same-market item-plus-delivery subtotals where published. Your actual recent exact-listing observations can show price changes, without creating a shared price history. Optional public archive observations and local similar-image leads are contextual, not proofs of safety or identical products. Grades rate the website and exact product themselves; confidence is shown separately, and lack of reputation evidence is unrated, not a failing grade. One button opens the named underlying sources. Shop-only checks focus on the retailer; product reports show relevant reviews and prices, with the best matching offer or possible product lead when available. Expand the detailed report for all alternatives, sources, checks and limitations.

### What you get

| Capability | Description |
| --- | --- |
| Evidence reports | Separate business identity, link-threat findings and customer experience; independent product ratings distinguished from clearly labelled retailer-reported ratings. |
| Product comparison | Exact GTIN or matching brand/model/variant evidence, same-currency new in-stock offers and listed-price differences; separate local, overseas and unknown seller-country options. Possible manufacturer or relabelled-item leads remain separate. Independently observed candidate prices are labelled as possible alternatives when the original listing is unavailable; not claimed savings. |
| Product identity & price history | Automatically selects a single attributable product from structured Product/Offer data, explicit selected variants, product microdata, page metadata or bounded addressed product data. Ambiguous listings remain unconfirmed. Private, owner-only observations of directly verified identical listings over the existing seven-day report retention; no estimates or automatic tracking. |
| Official checks | Worldwide domain registration (where RDAP is available), known-threat providers, and optional business-registration checks using the global LEI index and official New Zealand, UK, Australian, French and US state registers (New York, Colorado and Texas); Chinese Unified Social Credit Codes can be matched through GLEIF, with official national lookup links. Registration does not prove website ownership or reliability. Official NZ/US recall evidence for eligible product listings; a matching barcode is a warning, not proof that a particular unit falls within affected batches, dates or markets. |
| Research reuse | Private, bounded 60-day cache of directly verified public reference links for clearly ordinary products. Every new investigation rechecks current prices and threat signals; use Check again for fresh searches. |
| Private context | Optional discovery-source selection, automatic sensitivity classification for statistics, with tap-friendly controls and an uncluttered mobile-first interface. Saved legacy context remains readable. |
| Personal profiles | Per-account provider credentials and opt-out controls for community statistics. |
| Flexible deployment | OIDC sign-in, five distinctive colour palettes (Aurora, Ocean, Solar, Orchid and Forest) in dark or light mode, a durable job queue and separate web/worker services. |
| Administration | Configurable provider tiers, dedicated security and reputation controls, connection diagnostics, identity, app limits, health and optional notifications. |

Reports work without AI. All selected AI providers use the same versioned [investigation playbook](docs/investigation-playbook.md): a bounded planning step identifies relevant follow-up actions after initial evidence, and a final step interprets cited findings and inconsistencies in plain language. Required identity and policy checks do not depend on the model succeeding. The app validates evidence identifiers and retains a deterministic decision and rating fallback; model knowledge can guide questions, not serve as verified fact. The model synthesises the most important evidence and may refine a permitted grade within a deterministic evidence tier; it cannot raise an unsupported tier or override a verified safety warning. It never chooses arbitrary URLs to fetch. Search results are leads only, not verified claims. A bounded public Reddit discussion lookup uses configured keyless search, directly reads an exact-domain public thread where permitted and treats its preview as an unverified anecdote, not a positive or negative reputation score. Comparisons prioritise directly read matching lower prices; where search is enabled, up to two lower-priced alternative merchants are checked against independent published review data. Their reputation is not assumed. Optional product pictures are same-publisher public raster thumbnails, fetched without redirects, sanitised and served only to the report owner; unsupported or missing pictures show a placeholder. A customer-experience or product-review rating summarizes published ratings from at least two distinct sources with apparent duplicate aggregates excluded; it is not a legitimacy score or probability of safety. A single directly read rating is shown as one publisher’s rating, not a combined score. A low single-source rating can prompt shoppers to check complaints, without labelling the shop a scam. Generic marketplace information is not item-specific seller evidence; where the original listing explicitly identifies the seller or advertises a returns window, the report labels those retailer-supplied facts and distinguishes them from external claims. Business identity and known-threat evidence are shown separately. Conflicting ratings lower confidence. An exact threat match overrides buying advice. HTTPS, DNS, domain age, history sightings and absence of a threat match alone grant no positive reputation score. Published prices and stock are not confirmed at checkout. Price savings exclude shipping and taxes; compare condition, quantity, seller and returns.

For OpenRouter, supported model capabilities are checked against the public catalog; compatible output controls, limited reasoning and provider price ceilings help prevent invalid or unexpectedly costly calls. The same per-investigation estimated cap remains in force; no unapproved model substitution. Admin troubleshooting shows aggregate token and provider-reported cost totals only when available, explicitly marking partial receipts.

The reference cache excludes personal keys, private notes, private/signed URLs, query-bearing links, uncertain/sensitive categories, raw search snippets, AI outputs and credentialed search data. Turning off community participation also bypasses shared research. It retains no owner identity or submitted raw URL as the cache key. Shopping country is detected automatically by default from the fetched listing's published seller country, local currency, declared listing locale and common country domain. A public website country domain may indicate an estimated market even when a retailer page cannot be read, without confirming the seller's location. Conflicting or unavailable clues fall back to worldwide. Existing API clients can still pass a region explicitly; the web form always uses automatic detection. The resolved market scopes search and the reference cache; no user location is inferred. Seller country and delivery are separate self-reported facts. Currency and domain hints never confirm seller or stock location, manufacturing origin or delivery. A fresh check bypasses any saved references and recent completed report reuse.

## Quick start

### Requirements

- Docker Engine with Docker Compose, on **AMD64** for the published image.
- A trusted OIDC identity provider (the documented integration is Authentik) and a TLS reverse proxy.
- The ability to independently restrict web and worker network egress. The example Compose file alone does **not** enforce a complete network security policy.

### 1. Prepare authentication

Create a confidential OIDC client and register the exact callback URL for your application, for example `https://shop.example.com/oauth/callback`. Configure the provider to include a permitted `groups` claim in the signed ID token or same-issuer UserInfo response. Use separate, restricted administrator groups for administrative access.

### 2. Configure the application

Clone the repository and copy the environment template:

```sh
git clone https://github.com/DoubtfulTurnip/shopsleuth.git
cd shopsleuth
cp .env.example .env
chmod 600 .env
```

Edit `.env` locally. Leave optional integrations disabled until you have reviewed their trust, network and cost requirements.

| Variable | Required configuration |
| --- | --- |
| `APP_URL` | HTTPS application origin, such as `https://shop.example.com`. |
| `OIDC_ISSUER` | Trusted HTTPS issuer for the registered identity-provider application. |
| `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` | Confidential client credentials. |
| `OIDC_ALLOWED_GROUPS` | Explicit allowed member groups. |
| `OIDC_ADMIN_GROUPS` | Separate administrator groups, if administrative access is needed. |
| `SHOPSLEUTH_SESSION_SECRET` | Strong, persistent session secret of at least 32 characters. |
| `SHOPSLEUTH_SETTINGS_KEY` | Separate persistent Fernet encryption key, supplied to both web and worker. |
| `BLOCKED_SUFFIXES` | All internal DNS suffixes that must never be queried as retailers. |
| `SHOPSLEUTH_IMAGE` | Approved image reference for both containers, preferably pinned to a verified immutable digest. |

Generate the two secrets independently on a trusted machine and save the outputs directly in protected configuration. These commands require only Python's standard library:

```sh
python -c "import secrets; print(secrets.token_urlsafe(48))"
python -c "import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
```

Never commit `.env`, share generated secrets or reuse the same value for both settings.

### 3. Pull and start

Check the [release](https://github.com/DoubtfulTurnip/shopsleuth/releases/latest) and follow the [image delivery guide](docs/image-delivery.md) to verify the image's source, revision and digest. Public images can be pulled anonymously; authenticate only if your chosen registry requires it.

```sh
docker compose pull
docker compose up -d --no-build
docker compose ps
```

The default Compose file exposes the web service on loopback, port 8815. Configure the TLS reverse proxy to this listener; do not expose the worker. Enforce the egress rules from [Privacy and security](#privacy-and-security) separately, before granting user access.

### 4. Verify the deployment

Keep access restricted while checking allowed and denied accounts, administrator access, expiry, job ownership, database and worker health, outbound restrictions, and a representative investigation. The public `/health` endpoint indicates liveness only.

## Integrations

Direct HTTP retrieval is built in. The remaining providers are optional and **off by default**.

| Purpose | Provider | Behaviour |
| --- | --- | --- |
| Retailer page | Direct HTTP | First retailer fetch tier; extracts available public page information unless blocked by a known threat. |
| Page rendering | Firecrawl, self-hosted Browserless, Browserless Cloud | Optional fallback tiers for recognised public product pages when direct retrieval succeeds but product information is missing. |
| Independent references | SearXNG or Brave Search | Local SearXNG takes precedence when configured; snippets remain unverified. |
| Threat intelligence | Google Web Risk | Optional lookup; URLs containing query strings are excluded. |
| Active security scans | CheckPhish; urlscan.io private scans | Disabled by default; each shopper must opt in to submit a verified ordinary public HTTPS product URL. Daily quotas and personal key overrides supported; no public scans or raw scan data stored. |
| AI research and explanation | OpenRouter, OpenAI, Groq or local Ollama | Choose one; bounded shared playbook and evidence citations; reports work without AI. |

OpenRouter model selection uses the [public text-output model catalog](https://openrouter.ai/docs/api_reference/models), fetched without an API key. The complete supported catalog is cached for 15 minutes per web process. The Refresh catalog button requests a new snapshot, subject to a 15-second fetch cooldown. Filtering only changes the browser's local dropdown; it never sends a search to OpenRouter. Model selection still looks up public fixed-token pricing, and deployment-managed values remain locked.

OpenAI, Groq and local Ollama automatically populate their candidate model dropdowns when the provider card opens or its saved configuration changes; Refresh model list requests a new snapshot. OpenAI/Groq list metadata uses the saved global credential; Ollama uses only the approved local-only endpoint. Cache entries are isolated per credential or endpoint with the same TTL and cooldown. The [OpenAI model list](https://developers.openai.com/api/reference/resources/models/methods/list) and [Groq models API](https://console.groq.com/docs/models) do not provide documented per-token pricing fields; use their official pricing links for manual rates. A listing is not an inference or capability check. Ollama local model listing does not download models or run inference.

Configure integrations in **Admin settings** or via deployment environment variables. Read the [provider configuration guide](docs/providers.md) before enabling any of them. It covers exact origin allowlists, renderer isolation, connection tests (including a confirmed, budget-counted Browserless Cloud HTML test), Cloud rendering caps and AI cost limits.

Self-hosted renderers are optional external services. ShopSleuth can use an already-isolated renderer, or a dedicated instance with enforced egress restrictions; it does not automatically redirect arbitrary URLs or install Firecrawl/Browserless. See the [renderer setup and isolation checklist](docs/providers.md#choose-the-setup-that-suits-your-deployment) for a port-mapping diagram, example environment settings, and the steps from configuration to verification.

Retailer refusals, rate limits and verification challenges are not a reason to bypass access controls. ShopSleuth does not retry through additional renderers when these restrictions are encountered.

## Administration

Administrators must meet the deployment member-access policy and belong to a distinct administrator group. Administrator access follows the normal signed-in session rather than a separate idle timeout. Provider group changes apply on account refresh/sign-in; revoke the app session for immediate emergency removal. Standard members cannot access administrator pages or APIs.

The admin area includes:

| Section | Configuration |
| --- | --- |
| **Appearance** | Login button label, icon and saved preview; dark/light theme remains a user choice. |
| **Search & AI** | Search sources and AI providers for analysis. |
| **Security & reputation** | Look up known threats and past reports, request new scans with shopper consent, check downloaded unsafe-link lists, and look up domain or business registration. |
| **Page fetching** | Enable/disable renderers, tier priorities, approved connection destinations. |
| **Troubleshooting** | Aggregate tier outcomes and Browserless Cloud consumption, without submitted URLs or user identifiers. |
| **App health & limits** | Queue capacity, per-account submission limit, retailer timeout, web/worker versions and health. |
| **Users and sign-in** | Verified group and avatar sync, observed roles, permitted group bounds, and staged OIDC client rotation. |
| **Notifications & feedback** | Gotify, stateful Apprise, SMTP and administrator responses to member reports. |

Destructive settings actions require explicit confirmation; environment-owned controls cannot be edited through the WebUI.

### Configuration ownership

A present environment variable takes precedence over the WebUI, including when its value is blank. Remove the variable entirely and redeploy to return control to the WebUI. Previously saved values or defaults will then apply. Server-side enforcement protects locked settings.

The deployment owns the identity trust boundary, provider allowlists, network rules, persistent storage and encryption keys. WebUI settings cannot expand these permissions. Personal provider credentials can override configured global defaults only for the owner's jobs; they cannot enable disabled providers, change endpoints or override cost limits.

Detailed guides:

- [Personal profiles and credentials](docs/personal-profile.md)
- [Users, OIDC client rotation and recovery](docs/admin-identity.md)
- [Operational notifications](docs/notifications.md)
- [Feedback and administrator reports](docs/feedback.md)
- [Private history and rotating guest report links](docs/history-and-sharing.md)
- [Direct OpenAI and Groq providers](docs/direct-ai.md)
- [Free public-domain context](docs/public-domain-context.md)
- [Provider connection tests](docs/provider-tests.md)

## Privacy and security

### Data handling

- Optional source and notes are encrypted, owner-scoped and are **not** transmitted to search or AI providers. Keep confidential links, credentials and personal information out of checks, notes and feedback.
- Optional discovery source and notes stay private, are encrypted, and exclude checks from public sharing, community statistics, shared research caching and active scans. Product identity is researched automatically; legacy product clues remain unverified and private. Private notes never leave the app.
- Global and personal provider credentials are encrypted, write-only and never returned by settings or report APIs. Personal-key investigations bypass the shared evidence cache.
- Jobs and private context are retained for seven days; credentials and feedback reports persist separately. Protect database backups and preserve the encryption key and session secret separately. A new key cannot decrypt existing encrypted records without migration.
- Enabled external providers may receive the information needed for their checks. Review their privacy, retention, terms and costs before enabling them.

### Community statistics

Participation is enabled by default and can be disabled in Profile, which also withdraws retained contributions. Only completed checks automatically classified as ordinary, non-sensitive shopping from unambiguous fresh retailer evidence may contribute. Unknown, conflicting, sensitive or cached results, URLs with query strings and free-text notes are excluded. Users do not declare product sensitivity.

Signed-in users see only coarse counts from the latest six complete UTC days:

- At least five contributing accounts are required.
- Each contributor is capped at five completed eligible checks.
- Counts are rounded down to multiples of five.
- No individual activity, links, products, categories, notes, identities, timestamps or exact counts are displayed.

Classification is conservative and automatic, not a guarantee of detecting every sensitive item. Uncertain checks are excluded rather than guessed. See [community statistics](docs/community-statistics.md).

### Deployment trust boundary

> [!WARNING]
> ShopSleuth accepts user-supplied URLs. Application URL validation, OIDC and TLS do not replace network isolation.

Independently enforce outbound rules on the web and worker, denying access to loopback, private, link-local, metadata, management and internal destinations other than necessary, explicitly approved routes. Any separately deployed renderer must also restrict its own redirects and subresource requests. Keep the worker inaccessible from the public network and preserve the pinned OIDC issuer and application origin.

Connection tests to approved local renderers are only bounded reachability checks; they do not verify renderer isolation or enable scraping.

Report security vulnerabilities privately using the procedure in [SECURITY.md](SECURITY.md). Do not open public issues containing credentials, deployment details or customer data.

## Storage, updates and recovery

The web and worker share a named SQLite volume. Back up the database with the SQLite online backup API, or stop both services before copying its storage. Preserve the database, session secret, dedicated encryption key and current/previous image digests.

Deploy web and worker using the same verified image. To roll back, restore the previous image and release settings; restore database state only where required by the release's schema migration. Never remove the persistent volume during a routine rollback.

ShopSleuth follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Pull requests run tests and advisory checks without publishing images. Release tags promote verified default-branch image digests. Publishing does not automatically restart existing installations.

See [image delivery](docs/image-delivery.md) and [versioning](docs/versioning.md).

## Development

Install pinned dependencies in an isolated Python environment and run the test suite:

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

For a local development image rather than a registry-pulled image:

```sh
docker compose -f compose.yml -f compose.local.yml build web
docker compose -f compose.yml -f compose.local.yml up -d --no-build
```

Use mock integrations and synthetic accounts in tests. Validate authentication, job ownership, configuration precedence, provider limits and network trust boundaries when changing behaviour. See [contribution guidelines](AGENTS.md).

Broader official business-register coverage, stronger website-to-business attribution, robust product identity matching, verified alternative listings and measured live provider performance remain areas for improvement.

## Licence

Released under the [MIT Licence](LICENSE). External services, third-party dependencies and trademarks remain subject to their respective terms.
