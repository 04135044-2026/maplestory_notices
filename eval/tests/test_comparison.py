import copy
import unittest

from eval.compare import compare_data
from eval.scoring import score_search


class ComparisonTests(unittest.TestCase):
    def fixture(self):
        system = {"snapshot_sha256": "snapshot", "fixed_now": "clock", "embedding_model": "embeddinggemma"}
        metric = {"method": {"recall_at_5": 0, "mrr": 0}, "activity": {"recall_at_5": 0, "mrr": 0}}
        baseline = {"questions_sha256": "questions", "system": system, "complete": True,
                    "metrics": {"search": {"vector": metric, "semantic": metric}}}
        diagnostic = copy.deepcopy(baseline)
        diagnostic["system"].update({"generation_enabled": False, "candidate_pools": {
            "vector": {"activity_ids": ["visible"]},
            "vector-all": {"activity_ids": ["visible", "hidden", "later"]}}})
        diagnostic["metrics"]["search"]["vector-all"] = metric
        rows = []
        for qid, expected, ranking in (
            ("rescued", ["hidden"], ["hidden"]),
            ("partial", ["hidden", "visible"], ["hidden"]),
            ("later", ["later"], ["visible"] * 6 + ["later"]),
        ):
            q = {"id": qid, "question": qid, "level": "search", "mode": "vector-all", "answerable": True,
                 "expected_activity_ids": expected, "expected_method_ids": ["wanted"]}
            if qid == "later":
                ranking = ["irrelevant" + str(i) for i in range(5)] + ["later"]
            response = {"results": [{"activity_id": x, "method_id": "wanted"} for x in ranking], "trace": {"model_calls": []}}
            rows.append({**q, "response": response, "error": None, "score": score_search(q, response)})
        return baseline, diagnostic, rows

    def test_full_exclusion_partial_exclusion_and_late_hits_remain_distinct(self):
        baseline, diagnostic, rows = self.fixture()
        result = compare_data(baseline, diagnostic, rows)
        self.assertEqual(result["fully_excluded_question_ids"], ["rescued", "later"])
        self.assertEqual([r["id"] for r in result["rescued_activity_top5"]], ["rescued"])
        self.assertEqual([r["id"] for r in result["rescued_only_after_activity_top5"]], ["later"])
        self.assertEqual([r["id"] for r in result["partial_exclusion_rescues_top5"]], ["partial"])

    def test_mismatched_frozen_inputs_and_generation_are_rejected(self):
        baseline, diagnostic, rows = self.fixture()
        diagnostic["questions_sha256"] = "different"
        with self.assertRaisesRegex(ValueError, "different questions"):
            compare_data(baseline, diagnostic, rows)
        diagnostic["questions_sha256"] = baseline["questions_sha256"]
        rows[0]["response"]["trace"]["model_calls"] = [{"provider": "codex"}]
        with self.assertRaisesRegex(ValueError, "without generation"):
            compare_data(baseline, diagnostic, rows)


if __name__ == "__main__":
    unittest.main()
