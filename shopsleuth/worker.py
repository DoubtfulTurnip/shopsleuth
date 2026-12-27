"""Run investigations separately from the web process."""
import logging
import json
import sqlite3
import time
from urllib.parse import urlsplit

from .config import Config
from .policy import release
from .db import claim, finish, initialise, reserve_render, worker_checkin, record_fetch, record_job_phase, record_ai_usage, ScanAllowance
from .investigate import investigate
from .settings import worker_settings, evidence_scope, FEED_PROVIDERS, KEYS
from .redaction import redact_credentials
from . import notifications, shares, product_details


def run():
    path = Config.DATABASE
    initialise(path)
    notifications.initialise(path)
    last_checkin = None
    version = release()
    while True:
        try:
            now = time.monotonic()
            if last_checkin is None or now - last_checkin >= 10:
                worker_checkin(path, version)
                last_checkin = now
                notifications.drain(path, Config.SHOPSLEUTH_SETTINGS_KEY)
            job = claim(path)
        except sqlite3.Error:
            logging.error("Queue unavailable")
            time.sleep(5)
            continue
        if job is None:
            time.sleep(1)
            continue
        try:
            url = job["url"]
            # Query strings can contain credentials and can change the listing.
            revision, settings = worker_settings(path, Config.SHOPSLEUTH_SETTINGS_KEY, owner=job['owner'])
            scope = evidence_scope(Config.SHOPSLEUTH_SETTINGS_KEY, revision, settings, Config.BLOCKED_SUFFIXES, job["owner"])
            # Research reuse is public-only, isolated from owner credentials.
            # Community opt-out / private context also bypass shared research.
            cacheable = scope is not None and not settings.pop("personal_profile", False) and job["community_candidate"] and not job["refresh_research"] and not urlsplit(url).query and not job["product_hint"]
            community_eligible = False
            private_intake = False
            def tally(tier, outcome):
                try:
                    record_fetch(path, tier, outcome)
                except sqlite3.Error:
                    logging.warning("Fetch diagnostics unavailable")
            from .settings import reserve_security, reserve_scan
            def security_reservation(name):
                return reserve_security(path,Config.SHOPSLEUTH_SETTINGS_KEY,name)
            def phase_update(phase):
                try:
                    record_job_phase(path, job["id"], phase)
                except sqlite3.Error:
                    logging.warning("Investigation phase unavailable")
            usage={}
            options = {"settings": settings, "record_fetch": tally, "region": job["region"],
                       "progress":phase_update,"ai_usage":usage,
                       "allow_unconfirmed_discovery":not bool(job["private_context"] or job["product_hint"]),
                       "reserve_security":security_reservation}
            if job["product_hint"]:
                hint = product_details.decode(Config.SECRET_KEY, job["product_hint"], url)
                if hint is not None:
                    options["product_hint"] = hint
            if cacheable:
                from .research_cache import ResearchCache, source_scope
                public_scope=source_scope(settings,Config.BLOCKED_SUFFIXES)
                if public_scope:
                    options["research_cache"] = ResearchCache(path, Config.SHOPSLEUTH_SETTINGS_KEY, public_scope, job["id"])
            if job["community_candidate"] or job["share_candidate"]:
                def classify(value):
                    nonlocal community_eligible
                    community_eligible = value is True
                options["classify"] = classify
            if job["has_intake"]:
                from .intake import seal
                def snapshot_intake():
                    nonlocal private_intake, community_eligible
                    snapshot = seal(path, job["owner"], Config.SECRET_KEY, job["id"])
                    private_intake = snapshot[1]
                    if private_intake:
                        community_eligible = False
                    return snapshot
                options["seal_intake"] = snapshot_intake
            if any(settings.get(KEYS[name]) for name in FEED_PROVIDERS):
                from .threat_feeds import lookup
                options["feed_lookup"] = lambda name, target: lookup(
                    path, Config.SHOPSLEUTH_SETTINGS_KEY, name, settings[KEYS[name]], target, reserve_security=security_reservation)
            consent=json.loads(job["active_scans"])
            if consent:
                from .active_scans import run_scan
                def scan_lookup(name,target):
                    limit=settings.get("active_scan_limits",{}).get(name)
                    if not limit or not settings.get(KEYS[name]):
                        raise ValueError("Scan not configured")
                    if not reserve_scan(path,Config.SHOPSLEUTH_SETTINGS_KEY,name,limit,settings.get("scan_monthly_limits",{}).get(name,0)):
                        raise ScanAllowance()
                    return run_scan(name,settings[KEYS[name]],target,Config.BLOCKED_SUFFIXES)
                options.update(active_scans=consent,scan_lookup=scan_lookup)
            if settings.get("fetch_tools"):
                options["reserve"] = lambda limit: reserve_render(path, limit)
            try:
                report = redact_credentials(investigate(url, Config.BLOCKED_SUFFIXES, **options), settings)
            finally:
                try:
                    record_ai_usage(path, usage)
                except sqlite3.Error:
                    logging.warning("AI usage diagnostics unavailable")
            # Require actual retailer evidence in the finished report as well
            # as the in-memory classification; no search-only or cached result.
            community_eligible = not private_intake and community_eligible and any(
                item.get("source") == "Retailer website" and item.get("url") == url
                for item in report["evidence"] if isinstance(item, dict)
            )
            projection = shares.projection(url, report) if community_eligible and job["share_candidate"] else None
            finish(path, job["id"], report, community_eligible=community_eligible, evidence_scope=scope,
                   share_projection=projection)
            if not report["evidence"]:
                notifications.enqueue(path, "no_evidence")
        except Exception:
            logging.error("Investigation failed")
            finish(path, job["id"], None)
            notifications.enqueue(path, "investigation_failed")


if __name__ == "__main__":
    run()
