"""Evidence-directed AI, endpoint capability and spend regressions (offline)."""
from collections import OrderedDict
import json
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

from shopsleuth import research_playbook, sources


MODEL = "fixture/reasoning-model"
META = {"data": {"id": MODEL, "supported_parameters": [
    "reasoning", "structured_outputs", "max_tokens", "response_format"],
    "reasoning": {"mandatory": False, "supported_efforts": ["max", "high", "low", "none"]},
    "top_provider": {"max_completion_tokens": 8000},
    "pricing": {"prompt": "0.00000002", "completion": "0.0000001"}}}
SETTINGS = {"OPENROUTER_API_KEY": "synthetic-key", "OPENROUTER_MODEL": MODEL,
            "OPENROUTER_INPUT_USD_PER_MILLION": "0.02", "OPENROUTER_OUTPUT_USD_PER_MILLION": "0.1",
            "OPENROUTER_MAX_ESTIMATED_USD": "0.02"}
EVIDENCE = [{"id": "E3", "source": "Retailer website", "facts": ["Public listing information."]},
            {"id": "E9", "source": "Official register", "facts": ["Company record identified."],
             "signals": ["registry_domain_match"]}]
ANSWER = {"summary": "The register corroborates the listing; buying reliability is uncertain.", "evidence_ids": ["E9"]}


def response(content=None, finish="stop", usage=None):
    return {"choices": [{"finish_reason": finish, "message": {
        "content": json.dumps(content) if content is not None else "", "reasoning": "DO NOT RETAIN"}}],
        "usage": usage or {}}


class AIResearchV018Tests(TestCase):
    def setUp(self):
        cache = patch.object(sources, "_capability_cache", OrderedDict())
        cache.start()
        self.addCleanup(cache.stop)

    def test_known_model_schema_and_reasoning_and_price_cap(self):
        usage = {}
        reply = response(ANSWER, usage={"prompt_tokens": 50, "completion_tokens": 250,
                                          "completion_tokens_details": {"reasoning_tokens": 100},
                                          "cost": .000123, "raw": "private"})
        with patch.object(sources, "provider_json", side_effect=[META, reply]) as remote:
            self.assertEqual(sources.synthesis(EVIDENCE, settings=SETTINGS, usage=usage), ANSWER)
        metadata, request = remote.call_args_list
        self.assertEqual(metadata.args[0], "https://openrouter.ai/api/v1/model/" + MODEL)
        self.assertNotIn("headers", metadata.kwargs)
        self.assertNotIn("body", metadata.kwargs)
        body = request.kwargs["body"]
        self.assertEqual(body["model"], MODEL)
        self.assertEqual(body["provider"], {"require_parameters": True,
                         "max_price": {"prompt": .02, "completion": .1, "request": 0}})
        self.assertEqual(body["max_tokens"], 2048)
        self.assertEqual(body["reasoning"], {"effort": "low", "exclude": True})
        schema = body["response_format"]["json_schema"]
        self.assertTrue(schema["strict"])
        self.assertEqual(schema["schema"]["properties"]["summary"]["maxLength"],260)
        self.assertEqual(set(schema["schema"]["properties"]["evidence_ids"]["items"]["enum"]), {"E3", "E9"})
        receipt, = usage["attempts"]
        self.assertEqual(receipt, {"phase": "summary", "finish": "stop", "prompt_tokens": 50,
                                   "completion_tokens": 250, "reasoning_tokens": 100, "visible_tokens": 150,
                                   "cost_usd": .000123})
        self.assertNotIn("private", str(usage))
        self.assertNotIn("DO NOT RETAIN", str(usage))
        self.assertNotIn("synthetic-key", str(usage))

    def test_retry_output_limit_within_budget_and_same_model(self):
        usage, diagnostics = {}, []
        plan = response({"actions": ["identity"]})
        exhausted = response(finish="length")
        with patch.object(sources, "provider_json", side_effect=[META, plan, exhausted, response(ANSWER)]) as remote:
            self.assertEqual(sources.research_actions("shop.example", None, settings=SETTINGS,
                             allowed_actions=("identity", "product_identity"), usage=usage), ["identity"])
            self.assertEqual(sources.synthesis(EVIDENCE, settings=SETTINGS, budget_fraction=.75,
                             diagnostics=diagnostics, usage=usage), ANSWER)
        self.assertEqual(remote.call_count, 4)  # one public metadata read, three inference requests
        bodies = [call.kwargs["body"] for call in remote.call_args_list if "body" in call.kwargs]
        self.assertTrue(all(b["model"] == MODEL for b in bodies))
        self.assertEqual([b["reasoning"]["effort"] for b in bodies], ["none", "low", "none"])
        self.assertEqual(sum(Decimal(amount) for _, amount in usage["_reserved"]), Decimal("0.02"))
        self.assertEqual([a["finish"] for a in usage["attempts"]], ["stop", "length", "stop"])
        self.assertFalse(diagnostics)

    def test_budget_refusal_and_reported_overspend_prevents_repair(self):
        with patch.object(sources, "provider_json") as remote:
            diagnostics = []
            self.assertIsNone(sources.synthesis(EVIDENCE, settings={
                **SETTINGS, "OPENROUTER_MAX_ESTIMATED_USD": "0.00000001"}, diagnostics=diagnostics))
            remote.assert_not_called()
            self.assertEqual(diagnostics, ["budget"])
        usage, diagnostics = {}, []
        with patch.object(sources, "provider_json", side_effect=[
            META, response({"summary": "Bad", "evidence_ids": ["E100"]}, usage={"cost": 0.02})
        ]) as remote:
            self.assertIsNone(sources.synthesis(EVIDENCE, settings=SETTINGS, usage=usage, diagnostics=diagnostics))
        self.assertEqual(diagnostics, ["budget"])
        self.assertEqual(remote.call_count, 2)

    def test_routing_failure_terminal_and_counted_without_known_cost(self):
        usage, diagnostics = {}, []
        with patch.object(sources, "provider_json", side_effect=[META, sources.ProviderHTTPError(404)]) as remote:
            self.assertIsNone(sources.synthesis(EVIDENCE, settings=SETTINGS, usage=usage, diagnostics=diagnostics))
        self.assertEqual(diagnostics, ["routing_unavailable"])
        self.assertEqual(remote.call_count, 2)
        self.assertEqual(usage["attempts"], [{"phase": "summary", "finish": "unknown"}])

    def test_repair_failure_terminal_specific(self):
        diagnostics = []
        with patch.object(sources, "provider_json", side_effect=[
            META, response({"summary": "Wrong source", "evidence_ids": ["E100"]}), response(finish="length")
        ]):
            self.assertIsNone(sources.synthesis(EVIDENCE, settings=SETTINGS, diagnostics=diagnostics))
        self.assertEqual(diagnostics, ["output_limit"])

    def test_typed_actions_reject_out_of_scope_or_arbitrary_query(self):
        allowed = ("identity", "product_identity")
        self.assertEqual(research_playbook.validate_actions('{"actions":["product_identity"]}', allowed), ["product_identity"])
        for bad in ('{"actions":["identity","identity"]}', '{"actions":["reviews"]}',
                    '{"actions":["https://example.org"]}', '{"actions":["identity"],"query":"secret"}',
                    '{"actions":["identity"],"actions":["identity"]}', '{"actions":[{"url":"https://evil.example"}]}'):
            self.assertIsNone(research_playbook.validate_actions(bad, allowed))
        with patch.object(sources, "provider_json") as remote:
            self.assertIsNone(sources.research_actions("shop.example", None, settings=SETTINGS, allowed_actions=[]))
            remote.assert_not_called()

    def test_metadata_failure_uses_only_existing_capabilities_not_guessed_reasoning(self):
        with patch.object(sources, "provider_json", side_effect=[ValueError("fixture"), response(ANSWER)]) as call:
            self.assertEqual(sources.synthesis(EVIDENCE, settings=SETTINGS), ANSWER)
        body = call.call_args.kwargs["body"]
        self.assertNotIn("reasoning", body)
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(body["provider"]["max_price"]["request"], 0)
        self.assertEqual(body["model"], MODEL)

    def test_extra_pricing_and_dynamic_router_fail_closed(self):
        extra = {"data": {**META["data"], "pricing": {"internal_reasoning": "0.1"}}}
        with patch.object(sources, "provider_json", return_value=extra) as remote:
            diagnostics = []
            self.assertIsNone(sources.synthesis(EVIDENCE, settings=SETTINGS, diagnostics=diagnostics))
            remote.assert_called_once()
            self.assertEqual(diagnostics, ["configuration"])
        for model in ("openrouter/auto", "openrouter/free", "vendor/model:online"):
            with patch.object(sources, "provider_json") as remote:
                self.assertIsNone(sources.synthesis(EVIDENCE, settings={**SETTINGS, "OPENROUTER_MODEL": model}))
                remote.assert_not_called()

    def test_valid_citations_with_overlong_summary_require_concise_repair(self):
        # Actual live responses had valid citations but 279-312 characters.
        long_answer={"summary":"Published operational context. "*12,"evidence_ids":["E3","E9"]}
        self.assertIsNone(sources._validated_explanation(json.dumps(long_answer),EVIDENCE))
        with patch.object(sources,"provider_json",side_effect=[META,response(long_answer),response(ANSWER)]) as remote:
            self.assertEqual(sources.synthesis(EVIDENCE,settings=SETTINGS),ANSWER)
        bodies=[call.kwargs["body"] for call in remote.call_args_list if "body" in call.kwargs]
        self.assertIn("120-180 characters",bodies[0]["messages"][0]["content"])
        self.assertIn("no more than 150 characters",bodies[1]["messages"][0]["content"])
        self.assertNotIn(long_answer["summary"],str(bodies[1]))

    def test_independent_candidate_prices_reach_ai_before_generic_history(self):
        evidence=[{"id":f"E{i}","source":"Public DNS context","facts":["Generic context."]} for i in range(1,10)]
        evidence.append({"id":"E10","source":"Independent product candidate","facts":["Listed item price: NZD 36.90; original not confirmed."]})
        with patch.object(sources,"provider_json",side_effect=[META,response({"summary":"A candidate costs NZD 36.90; the original is unconfirmed.","evidence_ids":["E10"]})]) as remote:
            answer=sources.synthesis(evidence,settings=SETTINGS)
        self.assertIsNotNone(answer)
        model_input=remote.call_args.kwargs["body"]["messages"][-1]["content"]
        self.assertIn("NZD 36.90",model_input)
        self.assertIn("original not confirmed",model_input)
