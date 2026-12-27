"""Integration regressions for budgeted research dispatch and owner-safe progress."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from shopsleuth import db, investigate, merchant, research, sources

URL="https://shopfixture.co.nz/products/fixture-office-lamp"
SETTINGS={"SHOPSLEUTH_SEARXNG_ENABLED":"1"}
SCAN={"source":"Google Web Risk","url":"https://example.com/","facts":["No match."],"signals":[]}
CANDIDATE={"title":"Fixture office lamp","basis":"public_url_slug","market_hint":"NZ"}
CANDIDATE_EVIDENCE={"source":"Unverified product discovery lead","url":URL,"facts":["Public URL product description: Fixture office lamp"],"signals":[]}
ALT={"url":"https://other.example/product/fixture-lamp","retailer":"other.example","region":"same_region",
     "seller_country":"NZ","price":"20.00","currency":"NZD","listed_saving":None,"note":"Original listing unverified."}

class InvestigationV018Tests(TestCase):
    def test_blocked_original_discovery_never_becomes_verified_identity(self):
        phases=[];usage={}
        with patch.object(investigate,"site",side_effect=investigate.FetchFailure("HTTP 429")) as site, \
             patch.object(investigate,"threat",return_value=[SCAN]), \
             patch.object(research,"collect",return_value=([],[],[],[],[])), \
             patch.object(sources,"ai_configured",return_value=True), \
             patch.object(sources,"research_actions",return_value=["identity","alternatives"],create=True) as plan, \
             patch.object(research,"discover_unconfirmed",return_value=([CANDIDATE_EVIDENCE.copy()],CANDIDATE,[],[ALT]),create=True) as discover, \
             patch.object(merchant,"collect",return_value=[]) as merchant_read, \
             patch.object(investigate,"synthesis",return_value=None) as synthesis:
            result=investigate.investigate(URL,(),settings=SETTINGS,region="AUTO",progress=phases.append,ai_usage=usage)
        site.assert_called_once()
        plan.assert_called_once()
        self.assertEqual(discover.call_args.kwargs["focus"],("alternatives",))
        self.assertEqual(discover.call_args.kwargs["region"],"AUTO")
        self.assertFalse(merchant_read.call_args.kwargs["allow_own"])
        self.assertEqual(synthesis.call_args.kwargs["budget_fraction"],.75)
        self.assertIs(synthesis.call_args.kwargs["usage"],usage)
        product=result["shopping"]["product"]
        self.assertIsNone(product["listing"])
        self.assertIsNone(product["score"])
        self.assertFalse(result["shopping"]["price_applicable"])
        self.assertEqual(product["lead"]["basis"],"public_url_slug")
        self.assertEqual(result["shopping"]["region"],"NZ")
        self.assertEqual(result["shopping"]["region_source"],"candidate_domain")
        self.assertEqual(result["shopping"]["listings"][0]["listed_saving"],None)
        self.assertEqual(result["shopping"]["trust"]["identity"]["status"],"unknown")
        self.assertEqual(result["research_plan_status"],"available")
        self.assertIn("retailer",phases); self.assertIn("ai",phases);self.assertEqual(phases[-1],"report")
        self.assertNotIn("usage",result)

    def test_invalid_ai_action_and_private_intake_do_not_trigger_discovery(self):
        for options in ({"allow_unconfirmed_discovery":False},{"seal_intake":lambda:(None,True,False)},{"active_scans":("urlscan_private",)}):
            with self.subTest(options=options), patch.object(investigate,"site",side_effect=investigate.FetchFailure("HTTP 403")), \
                 patch.object(research,"collect",return_value=([],[],[],[],[])), \
                 patch.object(sources,"ai_configured",return_value=True), \
                 patch.object(sources,"research_actions",return_value=["fetch_https://private.example"],create=True), \
                 patch.object(research,"discover_unconfirmed",create=True) as discover, \
                 patch.object(merchant,"collect",return_value=[]) as read, patch.object(investigate,"synthesis",return_value=None):
                result=investigate.investigate(URL,(),settings=SETTINGS,**options)
            discover.assert_not_called()
            self.assertEqual(read.call_args.args[3],["identity","policies"])
            self.assertEqual(result["research_plan_status"],"unavailable")

    def test_planner_rate_limit_does_not_retry_or_stop_deterministic_research(self):
        with patch.object(investigate,"site",side_effect=investigate.FetchFailure("HTTP 429")), \
             patch.object(research,"collect",return_value=([],[],[],[],[])), \
             patch.object(sources,"ai_configured",return_value=True), \
             patch.object(sources,"research_actions",side_effect=sources.ProviderHTTPError(429)), \
             patch.object(research,"discover_unconfirmed",return_value=([],None,[],[])) as discover, \
             patch.object(merchant,"collect",return_value=[]) as read, patch.object(investigate,"synthesis") as synthesis:
            result=investigate.investigate(URL,(),settings=SETTINGS)
        discover.assert_called_once()
        read.assert_called_once()
        synthesis.assert_not_called()
        self.assertEqual(result["ai_status"],"unavailable")
        self.assertEqual(result["ai_reason"],"rate_limit")

    def test_threat_match_skips_all_new_research(self):
        alert={**SCAN,"signals":["verified_threat"]}
        cfg={**SETTINGS,"WEB_RISK_API_KEY":"fixture"}
        with patch.object(investigate,"threat",return_value=[alert]),patch.object(investigate,"site") as site, \
             patch.object(research,"collect") as collect, patch.object(research,"discover_unconfirmed",create=True) as discover, \
             patch.object(sources,"research_actions",create=True) as plan, patch.object(investigate,"synthesis") as synthesis:
            r=investigate.investigate(URL,(),settings=cfg)
        for fn in (site,collect,discover,plan,synthesis): fn.assert_not_called()
        self.assertEqual(r["decision"]["label"],"Avoid this link")
        self.assertEqual(r["shopping"]["trust"]["link_safety"]["status"],"known_threat")


class DiagnosticsV018Tests(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=str(Path(self.tmp.name)/"test.db")
        db.initialise(self.path)

    def test_phase_visible_only_to_owner_running_and_monotonic(self):
        jid=db.enqueue(self.path,"owner",URL)
        db.record_job_phase(self.path,jid,"research")
        self.assertNotIn("phase",db.get_job(self.path,"owner",jid))
        db.claim(self.path)
        db.record_job_phase(self.path,jid,"research")
        db.record_job_phase(self.path,jid,"retailer")
        db.record_job_phase(self.path,jid,"https://example.com")
        self.assertEqual(db.get_job(self.path,"owner",jid)["phase"],"research")
        self.assertIsNone(db.get_job(self.path,"other",jid))
        db.finish(self.path,jid,{"evidence":[]})
        self.assertNotIn("phase",db.get_job(self.path,"owner",jid))
        with db.connection(self.path) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM job_progress").fetchone()[0],0)

    def test_usage_is_aggregate_and_unknown_cost_not_assumed_zero(self):
        usage={"attempts":[{"phase":"plan","finish":"length","prompt_tokens":50,
            "completion_tokens":100,"reasoning_tokens":95,"visible_tokens":5,"cost_usd":.0002,
            "raw":"NEVER STORE RAW"},
            {"phase":"summary","finish":"error"},{"phase":"repair","finish":"stop","prompt_tokens":60,
            "completion_tokens":40,"cost_usd":.0001}]}
        db.record_ai_usage(self.path,usage)
        result=db.fetch_health(self.path)["ai_usage"]
        self.assertEqual(result["requests"],3)
        self.assertEqual(result["responses"],2)
        self.assertEqual(result["token_reports"],2)
        self.assertEqual(result["reasoning_reports"],1)
        self.assertEqual(result["reasoning_tokens"],95)
        self.assertEqual(result["visible_tokens"],5)
        self.assertEqual(result["cost_reports"],2)
        self.assertAlmostEqual(result["known_cost_usd"],.0003)
        self.assertNotIn("RAW",str(result))
        with db.connection(self.path) as conn:
            names={row["name"] for row in conn.execute("pragma table_info(ai_usage_daily)")}
            self.assertFalse(names.intersection({"url","owner","model","job_id","raw"}))
