"""Synthetic regressions for real merchant research behind a refused homepage."""
import json
from unittest import TestCase
from unittest.mock import patch, Mock
from types import SimpleNamespace
from bs4 import BeautifulSoup
from shopsleuth import investigate, merchant, research, sources, research_playbook

HOME="https://www.shopfixture.co.nz/"
PARENT="https://ownerfixture.example/about"
REVIEW="https://reviewfixture.example/shopfixture.co.nz"
SETTINGS={"SHOPSLEUTH_SEARXNG_ENABLED":"1"}

def search(query,*args):
    if "customer reviews" in query:
        return [{"url":REVIEW,"title":"shopfixture.co.nz reviews","snippet":"Published reviews"}]
    return [{"url":PARENT,"title":"About shopfixture.co.nz","snippet":"Owner information"},
            {"url":"https://www.shopfixture.co.nz/returns","title":"Returns","snippet":""},
            {"url":"https://google.com/","title":"Search engine","snippet":"irrelevant"}]

def page(url,*a,**kw):
    if url==REVIEW:
        return url,b'<script type="application/ld+json">{"@type":"Organization","url":"https://shopfixture.co.nz/","aggregateRating":{"ratingValue":4.3,"reviewCount":90}}</script>'
    if url==PARENT:
        return url,b'<p>Owner Fixture runs a portfolio of retail businesses including <a href="https://www.shopfixture.co.nz/">Shop Fixture</a>, a marketplace with third-party sellers. Its returns policy offers eligible items a refund.</p>'
    raise AssertionError("unexpected read")

class MerchantResearchTests(TestCase):
    def test_blocked_homepage_continues_verified_external_research(self):
        with patch.object(investigate,"fetch",side_effect=investigate.FetchFailure("HTTP 403")) as target, \
             patch.object(research,"query_links",side_effect=search) as queries, \
             patch.object(research,"fetch",side_effect=page) as reviews, \
             patch.object(merchant,"fetch",side_effect=page) as disclosures:
            report=investigate.investigate(HOME,(),settings=SETTINGS)
        target.assert_called_once()
        self.assertEqual(report["shopping"]["mode"],"merchant")
        self.assertFalse(report["shopping"]["product"]["applicable"])
        self.assertFalse(report["shopping"]["price_applicable"])
        self.assertEqual(report["shopping"]["region"],"NZ")
        self.assertEqual(report["shopping"]["merchant"]["identity"]["status"],"reported")
        self.assertEqual(report["shopping"]["merchant"]["marketplace"]["status"],"reported")
        self.assertEqual(report["shopping"]["merchant"]["policies"]["status"],"reported")
        self.assertEqual(report["shopping"]["website"]["sources"],1)
        self.assertIsNone(report["shopping"]["website"]["score"])
        self.assertIn("4.3/5"," ".join(x for row in report["evidence"] for x in row["facts"]))
        self.assertEqual(queries.call_count,6) # bounded public discussion, publisher and regulator searches
        reviews.assert_called_once()
        disclosures.assert_called_once_with(PARENT,("shopfixture.co.nz",),read_seconds=3)
        self.assertEqual(report["decision"]["label"],"Some useful evidence")
        self.assertFalse(report["shopping"]["merchant"]["coverage"]["registry_verified"])

    def test_unverified_snippets_cannot_create_identity_or_safety(self):
        with patch.object(investigate,"fetch",side_effect=investigate.FetchFailure("HTTP 403")), \
             patch.object(research,"query_links",side_effect=search), \
             patch.object(research,"fetch",side_effect=ValueError("unavailable")), \
             patch.object(merchant,"fetch",side_effect=ValueError("unavailable")):
            report=investigate.investigate(HOME,(),settings=SETTINGS)
        self.assertEqual(report["shopping"]["merchant"]["identity"]["status"],"unknown")
        self.assertEqual(report["decision"]["label"],"More verification needed")
        self.assertIsNone(report["shopping"]["website"]["score"])
        self.assertEqual(report["shopping"]["merchant"]["coverage"]["read_sources"],0)

    def test_external_ambiguous_retailer_name_and_link_only_are_not_identity(self):
        soup=BeautifulSoup('<p>Owner operates an unrelated shop.</p><footer><a href="https://shopfixture.co.nz/">Shop</a></footer>',"html.parser")
        self.assertEqual(merchant.inspect(soup,"shopfixture.co.nz",False),([],[],[],[]))

    def test_conflicting_exact_org_names_are_reported_not_scored(self):
        soup=BeautifulSoup('<script type="application/ld+json">{"@graph":[{"@type":"Organization","name":"One Company","url":"https://shopfixture.co.nz/"},{"@type":"Organization","name":"Another Company","url":"https://shopfixture.co.nz/"}]}</script>',"html.parser")
        facts,flags,names,_=merchant.inspect(soup,"shopfixture.co.nz",True)
        self.assertIn("merchant_identity_conflict",flags)
        details=merchant.assessment([{"id":"E1","url":HOME,"source":"Merchant website disclosure","facts":facts,"signals":flags,"merchant_names":names}])
        self.assertEqual(details["identity"]["status"],"conflicting")

    def test_paid_brave_is_not_used_for_additional_merchant_queries(self):
        with patch.object(research,"query_links") as q:
            self.assertEqual(merchant.collect(HOME,(),{"BRAVE_SEARCH_API_KEY":"fixture"},["identity","policies"],True),[])
        q.assert_not_called()

    def test_ai_plan_only_selects_fixed_families(self):
        valid='{"focus":["identity","complaints"]}'
        self.assertEqual(research_playbook.validate_plan(valid),["identity","complaints"])
        for value in ('{"focus":["https://evil.example"]}','{"focus":["identity","identity"]}',
                      '{"focus":["identity"],"query":"secret"}','{"focus":["identity","policies","complaints"]}','broken'):
            self.assertIsNone(research_playbook.validate_plan(value))
        with patch.object(sources,"_inference",return_value=valid) as inference:
            focus=sources.research_focus("shopfixture.co.nz",None,settings=SETTINGS)
        self.assertEqual(focus,["identity","complaints"])
        messages=inference.call_args.args[0]
        self.assertIn(research_playbook.PLAYBOOK,messages[0]["content"])
        self.assertEqual(inference.call_args.args[-1],0.25)
        self.assertNotIn("private/path",str(messages))

    def test_same_guidance_for_all_backends_and_safe_malformed_response(self):
        evidence=[{"id":"E1","facts":["Published site information"]}]
        expected={"summary":"The page provides information.","evidence_ids":["E1"]}
        for name,model in (("openrouter","vendor/model"),("openai","gpt-4o-mini"),("groq","llama-3.3-70b-versatile")):
            f=sources.CLOUD_AI_FIELDS[name]
            cfg={sources.KEYS[name]:"fixture", f["model"]:model,f["max_estimated_usd"]:"0.02",
                 f["input_usd_per_million"]:"1",f["output_usd_per_million"]:"1"}
            with self.subTest(name=name), patch.object(sources,"provider_json",return_value={"choices":[{"finish_reason":"stop","message":{"content":json.dumps(expected)}}]}) as send:
                self.assertEqual(sources.synthesis(evidence,settings=cfg),expected)
                self.assertIn(research_playbook.PLAYBOOK,send.call_args.kwargs["body"]["messages"][0]["content"])
        with patch.object(sources.ollama,"chat",return_value=json.dumps(expected)) as send:
            self.assertEqual(sources.synthesis(evidence,settings={"ollama":{}}),expected)
            self.assertIn(research_playbook.PLAYBOOK,send.call_args.args[1][0]["content"])
        for value in ("invalid",'{"summary":"Uncited","evidence_ids":["E99"]}','{"summary":"Ok","evidence_ids":["E1"],"rating":100}'):
            with patch.object(sources,"_inference",return_value=value):
                self.assertIsNone(sources.synthesis(evidence,settings=SETTINGS))

    def test_official_registry_lookup_requires_exact_attributed_number_and_domain(self):
        registry={"source":"NZBN official register","url":"https://www.nzbn.govt.nz/",
                  "facts":["Official domain match"],"signals":["registry_domain_match"]}
        lookup=Mock(return_value=registry)
        row={"source":"Retailer website","url":HOME,"facts":["Public company registration"],
             "signals":[],"merchant_nzbns":["9429042362449"]}
        with patch("shopsleuth.nzbn",new=SimpleNamespace(lookup=lookup),create=True), \
             patch.object(investigate,"site",return_value=[row]), \
             patch.object(research,"collect",return_value=([],[],[],[],[])):
            report=investigate.investigate(HOME,(),settings={"NZBN_API_KEY":"fixture"})
        lookup.assert_called_once_with("9429042362449","shopfixture.co.nz","fixture")
        self.assertTrue(report["shopping"]["merchant"]["coverage"]["registry_verified"])
        self.assertEqual(report["shopping"]["merchant"]["identity"]["status"],"reported")
        self.assertNotIn(investigate.SCOPE,report["limitations"])
        lookup.return_value={"source":"NZBN official register","url":"https://www.nzbn.govt.nz/",
                             "facts":["Official domain match; company in liquidation"],"signals":["registry_domain_match","registry_registration_concern"]}
        with patch("shopsleuth.nzbn",new=SimpleNamespace(lookup=lookup),create=True), \
             patch.object(investigate,"site",return_value=[row]), \
             patch.object(research,"collect",return_value=([],[],[],[],[])):
            concern=investigate.investigate(HOME,(),settings={"NZBN_API_KEY":"fixture"})
        self.assertEqual(concern["recommendation"],"Caution")
        self.assertEqual(concern["decision"]["label"],"Check carefully")
        self.assertIn("company status", " ".join(concern["shopping"]["warnings"]))
        lookup.reset_mock()
        row["merchant_nzbns"].append("9429046331595")
        with patch("shopsleuth.nzbn",new=SimpleNamespace(lookup=lookup),create=True), \
             patch.object(investigate,"site",return_value=[row]), \
             patch.object(research,"collect",return_value=([],[],[],[],[])):
            report=investigate.investigate(HOME,(),settings={"NZBN_API_KEY":"fixture"})
        lookup.assert_not_called()
        self.assertIn("Multiple business registration numbers"," ".join(report["limitations"]))

    def test_recall_check_requires_fresh_ordinary_product_and_never_claims_safe(self):
        from test_research_report import extract
        item=extract()
        lookup=Mock(return_value=[{"source":"Official product recall","url":"https://example.gov/",
                                  "facts":["Official model match; exact lot unconfirmed"],"signals":["possible_product_recall"]}])
        def site(*args,**kw):
            kw["product_capture"](item,True)
            return [{"source":"Retailer website","url":"https://shopfixture.co.nz/product/item","facts":["Product listing"],"signals":[]}]
        with patch("shopsleuth.recalls",new=SimpleNamespace(lookup=lookup),create=True), \
             patch.object(investigate,"site",side_effect=site), \
             patch.object(research,"collect",return_value=([],[],[],[],[])):
            report=investigate.investigate("https://shopfixture.co.nz/product/item",(),settings={})
        lookup.assert_called_once()
        self.assertTrue(report["shopping"]["coverage"]["recall_check"])
        self.assertEqual(report["recommendation"],"Caution")
        self.assertIn("recall notice",report["summary"])

    def test_name_only_hints_yield_only_unverified_references(self):
        hint={"name":"Acme Desk Lamp","brand":"","mpn":"","gtin":"","variants":{},"hint_only":True}
        self.assertTrue(research.product_queries(hint))
        rows=[{"url":"https://alt.example/lamp","title":"Acme Desk Lamp","snippet":""}]
        result=research._relevant(rows,"product",hint,"shopfixture.co.nz",())
        self.assertEqual(result[0]["url"],rows[0]["url"])
        self.assertFalse(result[0]["identifier_match"])

    def test_hints_are_not_verified_original_or_cheaper_offers(self):
        hint={"name":"Acme Device", "brand":"Acme","mpn":"AB-123","gtin":"","variants":{}}
        alt={"url":"https://other.example/product","retailer":"other.example","region":"unknown","seller_country":""}
        evidence=[{"source":"Product research","facts":["Matching product identifiers on the page."],"url":alt["url"]}]
        with patch.object(investigate,"fetch",side_effect=investigate.FetchFailure("HTTP 403")), \
             patch.object(research,"collect",return_value=(evidence,[],[{"saving":"10"}],[],[alt])) as collect:
            report=investigate.investigate(HOME,(),settings={},product_hint=hint)
        self.assertEqual(collect.call_args.args[1],{**hint,"hint_only":True})
        self.assertEqual(report["shopping"]["product"]["hint"],hint)
        self.assertIsNone(report["shopping"]["product"]["listing"])
        self.assertFalse(report["shopping"]["price_applicable"])
        self.assertEqual(report["shopping"]["offers"],[])
        self.assertIn("shopper-supplied"," ".join(report["evidence"][0]["facts"]))
