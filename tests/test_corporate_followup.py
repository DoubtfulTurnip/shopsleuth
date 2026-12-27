"""Bounded corporate discovery and reasoning-completion regressions."""
import json
from unittest import TestCase
from unittest.mock import patch
from shopsleuth import investigate, merchant, research, sources

DOMAIN="shopfixture.co.nz"
HOME="https://shopfixture.co.nz/"
OWNER="https://operator.example/"
ABOUT=OWNER+"about/"
OWN_ROW={"url":HOME+"about/","title":"About shop","snippet":"Operator.example acquired the brand in 2016."}

class CorporateFollowupTests(TestCase):
    def test_only_attributed_about_snippets_generate_domain_hypotheses(self):
        self.assertEqual(merchant.operator_hypothesis([OWN_ROW],DOMAIN,()),"operator.example")
        self.assertIsNone(merchant.operator_hypothesis([{**OWN_ROW,"url":"https://random.example/news"}],DOMAIN,()))
        self.assertIsNone(merchant.operator_hypothesis([{**OWN_ROW,"url":HOME+"products/lamp"}],DOMAIN,()))
        self.assertIsNone(merchant.operator_hypothesis([OWN_ROW,{**OWN_ROW,"snippet":"Other.example acquired it."}],DOMAIN,()))
        self.assertIsNone(merchant.operator_hypothesis([{**OWN_ROW,"snippet":"Visit operator.example to read an advert."}],DOMAIN,()))

    def test_one_operator_search_and_discovered_about_link_verify_public_relationship(self):
        def query(q,*args):
            if q.startswith('site:operator.example "shopfixture.co.nz"'):
                return [{"url":OWNER,"title":"Operator homepage","snippet":"General company information"}]
            return [OWN_ROW]
        def read(url,*args,**kwargs):
            if url==OWNER: return url,b'<footer><a href="/about/">About us</a></footer>'
            if url==ABOUT:
                return url,b'<p>Operator owns and operates retail websites including <a href="https://shopfixture.co.nz/">Shop Fixture</a>.</p>'
            raise AssertionError("Unexpected request "+url)
        with patch.object(research,"query_links",side_effect=query) as q, patch.object(merchant,"fetch",side_effect=read) as f:
            evidence=merchant.collect(HOME,(),{"SHOPSLEUTH_SEARXNG_ENABLED":"1"},["identity","policies"],False)
        self.assertEqual(q.call_count,3)
        self.assertEqual(f.call_count,2)
        self.assertEqual([x.args[0] for x in f.call_args_list],[OWNER,ABOUT])
        self.assertEqual(evidence[0]["url"],ABOUT)
        self.assertIn("merchant_identity",evidence[0]["signals"])
        self.assertNotIn("Unverified merchant identity lead",str(evidence))

    def test_historical_text_requires_exact_domain_and_is_not_current_identity(self):
        from bs4 import BeautifulSoup
        soup=BeautifulSoup("<p>Operator acquired shopfixture.co.nz in 2016 and relaunched the retail business, a marketplace with a return policy.</p>","html.parser")
        facts,signals,_,_=merchant.inspect(soup,DOMAIN,False)
        self.assertIn("merchant_history",signals)
        self.assertNotIn("merchant_identity",signals)
        self.assertNotIn("merchant_marketplace",signals)
        self.assertNotIn("merchant_policies",signals)
        self.assertIn("current operator not established",facts[0])
        misleading=BeautifulSoup("<p>Operator acquired fake-shopfixture.co.nz in 2016.</p>","html.parser")
        self.assertFalse(merchant.inspect(misleading,DOMAIN,False)[0])

    def test_historical_evidence_cited_in_decision_without_current_identity(self):
        historical={"source":"External merchant disclosure","url":"https://publisher.example/article",
                    "facts":["Published historical operating company information"],"signals":["merchant_history"]}
        with patch.object(investigate,"site",side_effect=investigate.FetchFailure("HTTP 403")), \
             patch.object(research,"collect",return_value=([],[],[],[],[])), \
             patch.object(merchant,"collect",return_value=[historical]):
            report=investigate.investigate(HOME,(),settings={"SHOPSLEUTH_SEARXNG_ENABLED":"1"})
        self.assertEqual(report["shopping"]["merchant"]["identity"]["status"],"unknown")
        self.assertEqual(report["shopping"]["merchant"]["history"]["status"],"reported")
        self.assertEqual(report["decision"]["evidence_ids"],["E1"])
        self.assertIn("current operator", report["decision"]["detail"])
        self.assertEqual(report["decision"]["confidence"],"Low")

    def test_failed_operator_read_only_returns_unverified_lead(self):
        def query(q,*args):
            return [{"url":OWNER,"title":"Operator homepage","snippet":""}] if q.startswith('site:operator.example "shopfixture.co.nz"') else [OWN_ROW]
        with patch.object(research,"query_links",side_effect=query), patch.object(merchant,"fetch",side_effect=ValueError("refused")) as f:
            evidence=merchant.collect(HOME,(),{"SHOPSLEUTH_SEARXNG_ENABLED":"1"},["identity","policies"],False)
        f.assert_called_once()
        self.assertEqual(evidence[0]["source"],"Unverified merchant identity lead")
        self.assertEqual(evidence[0]["signals"],[])
        self.assertIn("not verified"," ".join(evidence[0]["facts"]))

class AICompletionTests(TestCase):
    settings={"OPENROUTER_API_KEY":"fixture-key","OPENROUTER_MODEL":"vendor/model",
              "OPENROUTER_INPUT_USD_PER_MILLION":"0.02","OPENROUTER_OUTPUT_USD_PER_MILLION":"0.1",
              "OPENROUTER_MAX_ESTIMATED_USD":"0.02"}
    evidence=[{"id":"E1","source":"Retailer website","facts":["Website title Shop"]}]
    def test_reasoning_completion_is_affordable_bounded_and_visible_failure_specific(self):
        diagnostics=[]
        result={"choices":[{"finish_reason":"length","message":{"content":"","reasoning":"hidden-content"}}]}
        with patch.object(sources,"provider_json",return_value=result) as call:
            self.assertIsNone(sources.synthesis(self.evidence,settings=self.settings,budget_fraction=.75,diagnostics=diagnostics))
        self.assertEqual(diagnostics,["output_limit"])
        self.assertEqual(call.call_args.kwargs["body"]["max_tokens"],640)
        self.assertNotIn("hidden-content",str(diagnostics))
        self.assertNotIn("fixture-key",str(diagnostics))
        invalid={**self.settings,"OPENROUTER_MAX_ESTIMATED_USD":"0.00000001"}
        diagnostics=[]
        with patch.object(sources,"provider_json") as call:
            self.assertIsNone(sources.synthesis(self.evidence,settings=invalid,diagnostics=diagnostics))
        call.assert_not_called()
        self.assertEqual(diagnostics,["budget"])
    def test_malformed_citations_return_fixed_safe_reason(self):
        diagnostics=[]
        result={"choices":[{"finish_reason":"stop","message":{"content":json.dumps({"summary":"fake","evidence_ids":["E999"]})}}]}
        with patch.object(sources,"provider_json",return_value=result):
            self.assertIsNone(sources.synthesis(self.evidence,settings=self.settings,diagnostics=diagnostics))
        self.assertEqual(diagnostics,["invalid_response"])
