"""End-to-end guards for the separate implementation study."""
import json
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest

from scripts.collect_contract_panel import assignments, collect
from scripts.stress_contract_witnesses import panels, summarize
from ucode.cloudrouter import cloudrouter_provider_ids
from ucode.contract_benchmark import build_tasks, panel_records, specification_ablation_predictions
from ucode.contract_witnesses import analyze_contract, guarded_query
from ucode.provider_registry import ProviderResponseRecord, prompt_digest
from ucode.provider_clients import ProviderAPIError
from ucode.selective_evaluation import evaluate_selective_policies, select_risk_threshold


class FakeGateway:
    model_ids = {pid: pid + "-fixture" for pid in cloudrouter_provider_ids()}
    def complete(self, provider, prompt, request_id, **kw):
        if provider == "google":
            raise ProviderAPIError("test failure")
        return ProviderResponseRecord(request_id, provider, self.model_ids[provider],
                                      prompt_digest(prompt), '"x"' if provider != "qwen" else "invalid", "stop")


class IntegratedTests(unittest.TestCase):
    def test_all_slots_cached_including_failures_and_no_automatic_repeats(self):
        jobs = assignments(cloudrouter_provider_ids(), 1)
        self.assertEqual(len(jobs), 288)
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            self.assertEqual(collect(FakeGateway(), jobs[:6], directory)["new"],
                             {"completed": 5, "failed": 1})
            self.assertEqual(collect(FakeGateway(), jobs[:6], directory)["new"], {})
            paths = list(directory.glob("*.jsonl"))
            records = [ProviderResponseRecord(**json.loads(p.read_text())) for p in paths]
            preds, outcomes, *_ = panel_records(build_tasks(), records, allow_partial=True)
            ablated = specification_ablation_predictions(preds)
            self.assertEqual(len(ablated), 12)
            self.assertEqual(sum(p.raw_risk == 1 for p in ablated), 4)
            self.assertTrue(all(p.uncertainty_specification is None for p in ablated))
            self.assertEqual(sum(o.adjudication_status == "execution_failure" for o in outcomes), 8)
            paths[0].write_text("")
            with self.assertRaisesRegex(ValueError, "conflicting"):
                collect(FakeGateway(), jobs[:6], directory)

    def test_threshold_extremes_and_sensitivity(self):
        for count, method, expected in [
            (75, "exact_binomial_bonferroni", False), (76, "exact_binomial_bonferroni", True),
            (399, "bonferroni_hoeffding_group_any_error", False),
            (400, "bonferroni_hoeffding_group_any_error", True)
        ]:
            result = select_risk_threshold([0.2]*count, [True]*count, [True]*count,
                list(map(str, range(count))), target_group_risk=0.1, confidence=1-0.05/7, method=method)
            self.assertEqual(result.threshold is not None, expected)
            self.assertEqual(result.method, method)
        self.assertIsNone(select_risk_threshold([0], [True], [True], ["g"],
                                               target_group_risk=0).threshold)

    def test_rotations_and_shared_blind_spot(self):
        report = summarize()
        self.assertEqual(report["rotating_k1"]["detected"], 672)
        self.assertEqual(report["rotating_k1"]["guarded_expected"], 360)
        self.assertEqual(report["shared_error_k2"]["detected"], 1344)
        self.assertEqual(report["unanimous_error_k1"]["detected"], 0)
        self.assertEqual(report["unanimous_error_k1"]["guarded_expected"], 48)
        self.assertEqual(report["complementary_k2"]["separated"], 6048)

    def test_one_point_frontier_is_attained_with_or_without_disagreement(self):
        task = build_tasks()[1]
        for name, candidates in panels(task):
            case = analyze_contract(task, candidates)
            scores = case.partition_disagreement
            for lam in (0, 0.25, 0.5, 1):
                probs = guarded_query(case, lam)
                self.assertAlmostEqual(sum(probs.values()), 1)
                self.assertGreaterEqual(min(probs.values()), lam/len(probs))
                optimum = lam*sum(scores.values())/len(scores)+(1-lam)*max(scores.values())
                self.assertAlmostEqual(sum(probs[x]*scores[x] for x in probs), optimum)
        with self.assertRaises(ValueError):
            guarded_query(case, -0.1)
        self.assertEqual(guarded_query(analyze_contract(build_tasks()[0], {})), {})

    def test_exact_mask_law_and_balanced_panel(self):
        from scripts.audit_contract_panel import mask_counts, audit_panel
        self.assertEqual(mask_counts([0]*17, [0]*16+[1]), (560, 1))
        self.assertEqual(mask_counts([0]*17, [1]*17), (0, 17))
        model = FakeGateway()
        records = [ProviderResponseRecord(rid, pid, model.model_ids[pid], prompt_digest(prompt),
                                          '"x"', "stop")
                   for rid, pid, prompt in assignments(cloudrouter_provider_ids(), 1)]
        with self.assertRaisesRegex(ValueError, "one attempt"):
            audit_panel(records[:-1])
        report = audit_panel(records)
        self.assertEqual(sum(report["masks_by_wrong_release_count"].values()), 680)
        self.assertEqual(report["total"]["assigned"], 288)

    def test_syntax_sensitivity_refuses_ambiguous_or_dangerous_nodes(self):
        from scripts.audit_panel_syntax import normalize
        self.assertEqual(normalize('{"expr":{"op":"+","args":["x",1]}}'), ["+", "x", 1])
        self.assertEqual(normalize('{"op":"-","left":0,"right":"x"}'), ["-", 0, "x"])
        for text in ('{"expr":"x","expr":0}', '{"expr":"x","other":1}', '{"output":"x"}',
                     '{"op":"exec","args":["x"]}', '{"expr":true}', '["+", 1]'):
            with self.assertRaises(ValueError):
                normalize(text)
