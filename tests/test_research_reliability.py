from unittest import TestCase
from unittest.mock import Mock, patch
import json
from bs4 import BeautifulSoup
from shopsleuth import investigate, merchant, research, renderers, sources

DOMAIN="shopfixture.co.nz"
URL="https://shopfixture.co.nz/products/fixture-lamp"
EVIDENCE=[{"id":"E1","source":"Retailer website","facts":["Page title: Fixture lamp."]}]
GOOD={"summary":"The shop page lists a lamp.","evidence_ids":["E1"]}


class ResearchReliabilityTests(TestCase):
    def test_one_repair_within_same_budget_and_no_untrusted_response_echo(self):
        for settings in ({"ollama":{}},{"OPENROUTER_API_KEY":"fixture"}):
            with self.subTest(settings=settings), patch.object(sources,"_inference", side_effect=[
                    '{"summary":"DO NOT ECHO","evidence_ids":["E99"]}', json.dumps(GOOD)]) as invoke:
                self.assertEqual(sources.synthesis(EVIDENCE,settings=settings,budget_fraction=.75),GOOD)
                self.assertEqual(invoke.call_count,2)
                original,repair=invoke.call_args_list
                self.assertAlmostEqual(original.args[3]+repair.args[3],.75)
                self.assertEqual(original.args[1],repair.args[1])
                self.assertNotIn("DO NOT ECHO",str(repair))
                self.assertIn("failed validation",str(repair))
                self.assertLessEqual(repair.args[2],original.args[2])

    def test_strict_json_and_single_fence_normalization(self):
        good=json.dumps(GOOD)
        self.assertEqual(sources._validated_explanation("```json\n"+good+"\n```",EVIDENCE),GOOD)
        for bad in ('{"summary":"one","summary":"two","evidence_ids":["E1"]}',
                    '{"summary":"As E99 says.","evidence_ids":["E1"]}',
                    '{"summary":"one","evidence_ids":["E1","E1"]}',
                    "prefix "+good, good+" suffix"):
            self.assertIsNone(sources._validated_explanation(bad,EVIDENCE))

    def test_no_retry_on_provider_refusal(self):
        diagnostics=[]
        def reject(*args,**kw):
            kw["diagnostics"].append("refused")
            return None
        with patch.object(sources,"_inference",side_effect=reject) as invoke:
            self.assertIsNone(sources.synthesis(EVIDENCE,settings={"ollama":{}},diagnostics=diagnostics))
        invoke.assert_called_once()
        self.assertEqual(diagnostics,["refused"])

    def test_locale_publishers_deduplicated_and_lookalike_excluded(self):
        rows=[{"url":"https://shopfixture.co.nz.fake.example/about","title":"shopfixture.co.nz Reviews","snippet":"shopfixture.co.nz"},
              {"url":"https://www.trustpilot.com/review/shopfixture.co.nz","title":"Reviews","snippet":"shopfixture.co.nz"},
              {"url":"https://nz.trustpilot.com/review/shopfixture.co.nz","title":"Reviews","snippet":"shopfixture.co.nz"},
              {"url":"https://publisher.example/article","title":"shopfixture.co.nz","snippet":""}]
        chosen=research._relevant(rows,"domain",None,DOMAIN,())
        self.assertEqual(len(chosen),2)
        self.assertIn("trustpilot.com",chosen[0]["url"])
        self.assertNotIn("fake.example",str(chosen))
        self.assertNotIn("fake.example",str(merchant.candidate_rows(rows,DOMAIN,(),False)))

    def test_marketing_prose_is_not_shop_identity_or_policy(self):
        page=BeautifulSoup("<p>Part of a collection, operated by a switch. Includes a warranty and refund policy for this item.</p>","html.parser")
        self.assertEqual(merchant.inspect(page,DOMAIN,True,page_url=URL),([],[],[],[]))
        home=BeautifulSoup("<p>This lamp is part of our new range.</p>","html.parser")
        self.assertEqual(merchant.inspect(home,DOMAIN,True),([],[],[],[]))

    def test_refused_page_index_lead_never_scores_or_retries_shop(self):
        row={"url":URL,"title":"Fixture desk lamp","snippet":""}
        settings={"SHOPSLEUTH_SEARXNG_ENABLED":"1"}
        with patch.object(investigate,"site",side_effect=investigate.FetchFailure("HTTP 429")) as shop, \
             patch.object(research,"query_links",return_value=[row]), \
             patch.object(research,"fetch") as alternative, patch.object(merchant,"fetch") as merchant_read:
            report=investigate.investigate(URL,(),settings=settings)
        shop.assert_called_once()
        alternative.assert_not_called()
        merchant_read.assert_not_called()
        self.assertEqual(report["shopping"]["product"]["lead"]["title"],"Fixture desk lamp")
        self.assertIsNone(report["shopping"]["product"]["score"])
        self.assertIsNone(report["shopping"]["product"]["listing"])
        self.assertEqual(report["shopping"]["merchant"]["registration"]["status"],"not_enabled")
        self.assertEqual(report["decision"]["label"],"More verification needed")

    def test_renderer_dns_is_network_not_timeout(self):
        config={"endpoint":"https://production-sfo.browserless.io","secret":"fixture","monthly_limit":20}
        error=renderers.urllib3.exceptions.NewConnectionError(None,"fixture DNS")
        with patch.object(renderers,"pinned_ip"), patch.object(renderers.urllib3,"PoolManager") as pool:
            pool.return_value.request.side_effect=error
            with self.assertRaises(renderers.RenderingUnavailable) as failure:
                renderers.render("browserless_cloud",config,URL,(),Mock(return_value=True))
        self.assertEqual(failure.exception.outcome,"network")
