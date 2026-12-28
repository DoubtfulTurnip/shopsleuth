# Security and reputation provider allowances

Open Admin → Security & reputation and set each provider's ShopSleuth limit to suit your account. Defaults are app safeguards, **not vendor entitlements**: Google Web Risk 1,000 lookups per UTC month, urlscan history and each business register (NZBN, GLEIF, Companies House, ABN Lookup, French SIREN, New York, Colorado, Texas) 100 lookups per UTC day each, PhishTank and URLhaus 24 feed downloads per UTC day each. Zero stops new requests. The monthly Web Risk cap accepts 0–1,000,000; daily history/register caps accept 0–10,000 and feed caps 0–288. The previous per-day active scan limits remain (CheckPhish 5, private urlscan 3 by default; maximum 25) with a new monthly cap 0–775; the default 775 does not increase existing daily safety limits. Both caps and the 30-second minimum spacing still apply.

Counts are global across all account keys, including personal overrides and explicit admin fixture tests. An attempted remote request counts even if it fails. A fresh local feed comparison does not use a download slot. URLScan private quota-only test and bounded status/result requests are not scan submissions; their separate vendor rate limits still apply. Existing active scan consent, public product eligibility and private-result restrictions remain unchanged.

These counters are not total account usage, prices, remaining vendor credits, or a bill guarantee. Vendor plans and quota periods can differ from UTC daily/monthly periods and the same account can be used by other apps. Set a lower safety margin and check the provider dashboard. Counters begin with this release except active scans, for which retained prior daily counts are included when available; historic monthly usage before upgrade may be incomplete. Caps do not affect requests already in progress.

## Official account and quota information

- [Google Web Risk pricing](https://cloud.google.com/web-risk/pricing): monthly free usage may be available; excess usage can be charged. [Service quotas](https://docs.cloud.google.com/web-risk/quotas) are project-wide.
- [urlscan.io rate limits](https://docs.urlscan.io/pages/api-rate-limits): search and private scans have separate action quotas; account entitlements differ.
- [CheckPhish](https://checkphish.bolster.ai/): API access and scans depend on account plan.
- [PhishTank developer info](https://phishtank.org/developer_info.php): keyed feed updates hourly; local matching does not query the vendor.
- [URLhaus Community API](https://urlhaus.abuse.ch/api/): free fair-use access may require a commercial subscription depending on usage.
- [NZBN API](https://www.nzbn.govt.nz/using-the-nzbn/nzbn-services/api/): free approved subscription with service terms.
- Public DNS and RDAP use no configured vendor account, but upstream availability and rate limits still apply.

Deployment-owned fields are read-only in Admin. Optional overrides: `SHOPSLEUTH_WEB_RISK_REQUEST_LIMIT`, `SHOPSLEUTH_URLSCAN_REQUEST_LIMIT`, `SHOPSLEUTH_NZBN_REQUEST_LIMIT`, `SHOPSLEUTH_GLEIF_REQUEST_LIMIT`, `SHOPSLEUTH_COMPANIES_HOUSE_REQUEST_LIMIT`, `SHOPSLEUTH_ABN_REQUEST_LIMIT`, `SHOPSLEUTH_SIREN_REQUEST_LIMIT`, `SHOPSLEUTH_US_NY_REQUEST_LIMIT`, `SHOPSLEUTH_US_CO_REQUEST_LIMIT`, `SHOPSLEUTH_US_TX_REQUEST_LIMIT`, `SHOPSLEUTH_PHISHTANK_REQUEST_LIMIT`, `SHOPSLEUTH_URLHAUS_REQUEST_LIMIT`, `SHOPSLEUTH_CHECKPHISH_MONTHLY_LIMIT`, `SHOPSLEUTH_URLSCAN_PRIVATE_MONTHLY_LIMIT`. Invalid environment caps fail closed.
