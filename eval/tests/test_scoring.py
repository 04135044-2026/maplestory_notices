import importlib.util
import io
import json
import sys
import tempfile
import threading
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from eval.scoring import ranking_score, score_answer, score_search


class MetricTests(unittest.TestCase):
    def test_more_than_five_expected_methods_uses_capped_denominator(self):
        score = ranking_score(["a", "b", "c", "d", "e", "f"], list("abcdef"))
        self.assertEqual(score["recall_at_5"], 1)

    def test_duplicate_rewards_do_not_create_duplicate_method_ranks(self):
        q = {"answerable": True, "expected_method_ids": ["wanted"], "expected_activity_ids": ["event"]}
        results = [{"method_id": "other", "activity_id": "event"}] * 5
        results.append({"method_id": "wanted", "activity_id": "event"})
        score = score_search(q, {"results": results})
        self.assertEqual(score["method"]["recall_at_5"], 1)
        self.assertEqual(score["method"]["mrr"], 0.5)

    def test_mrr_uses_first_hit_even_beyond_top_five(self):
        score = ranking_score(list("abcdef"), ["f"])
        self.assertEqual(score["recall_at_5"], 0)
        self.assertEqual(score["mrr"], 1 / 6)

    def test_citations_need_the_right_activity_and_unmapped_ids_are_wrong(self):
        q = {"answerable": True, "expected_activity_ids": ["a"], "expected_source_ids": ["B1"]}
        response = {"facts": [{"text": "fact"}], "incomplete": False, "citations": [
            {"activity_id": "a", "source_id": "B1"},
            {"activity_id": "a", "source_id": "B1"},
            {"activity_id": "wrong", "source_id": "B1"},
            {"activity_id": "a", "source_id": None},
        ]}
        score = score_answer(q, response)
        self.assertEqual(score["citation_total"], 3)
        self.assertEqual(score["source_id_precision"], 1 / 3)

    def test_partial_answer_can_correctly_reject_a_trap(self):
        q = {"answerable": False, "expected_activity_ids": ["a"], "expected_source_ids": []}
        response = {"facts": [{"text": "some conditions are unknown"}], "incomplete": True}
        self.assertTrue(score_answer(q, response)["correct_rejection"])
        response["incomplete"] = False
        self.assertFalse(score_answer(q, response)["correct_rejection"])

    def test_transport_errors_never_count_as_correct_rejections(self):
        q = {"answerable": False, "expected_activity_ids": ["a"], "expected_source_ids": []}
        self.assertFalse(score_answer(q, {"facts": [], "incomplete": True}, {"code": "HTTP_ERROR"})["correct_rejection"])
        self.assertFalse(score_search(q, {"results": []}, {"code": "HTTP_ERROR"})["correct_rejection"])


class HttpEvaluationTests(unittest.TestCase):
    def test_real_http_run_preserves_gold_locally_and_reuses_organization(self):
        eval_dir = str(Path(__file__).resolve().parents[1])
        with patch.object(sys, "path", [eval_dir, *sys.path]):
            spec = importlib.util.spec_from_file_location("evaluation_run", Path(eval_dir) / "run.py")
            runner = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(runner)
        received = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def send(self, payload):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            def do_GET(self):
                self.send({"schema_version": 1, "snapshot_sha256": "snapshot", "fixed_now": "clock",
                           "ollama_available": True, "organization_baseline": {"counts": {"complete": 0, "partial": 14, "failed": 3}, "timeouts": 2}})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append((self.path, body))
                if self.path == "/eval/search":
                    self.send({"results": [{"method_id": "m", "activity_id": "a"}], "retrieval_path": "vector"})
                else:
                    self.send({"facts": [], "citations": [], "incomplete": True})

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as root:
                root = Path(root)
                questions = root / "questions.jsonl"
                common = {"type": "test", "expected_activity_ids": ["a"], "expected_source_ids": []}
                records = [{**common, "id": "s", "level": "search", "question": "search", "answerable": True, "expected_method_ids": ["m"]},
                           {**common, "id": "a", "level": "answer", "question": "trap", "answerable": False, "expected_method_ids": []}]
                questions.write_text("\n".join(json.dumps(q) for q in records), encoding="utf-8")
                args = Namespace(questions=questions, questions_sha256=None, base_url=f"http://127.0.0.1:{server.server_port}",
                                 snapshot_sha256="snapshot", fixed_now="clock", output=root / "results",
                                 modes=["vector"], organization="reuse", resume=False, level="all")
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(runner.evaluate(args), 0)
                    args.resume = True
                    self.assertEqual(runner.evaluate(args), 0)
                self.assertEqual(len(received), 2)
                self.assertEqual(set(received[0][1]), {"question", "mode"})
                self.assertEqual(set(received[1][1]), {"question", "activity_id"})
                report = json.loads((args.output / "report.json").read_text(encoding="utf-8"))
                self.assertTrue(report["complete"])
                self.assertEqual(report["metrics"]["search"]["vector"]["method"]["recall_at_5"], 1)
                self.assertEqual(report["metrics"]["answer"]["rejection_accuracy"], 1)
                self.assertEqual(report["organization"]["timeouts"], 2)
                args.questions_sha256 = "wrong"
                with patch.object(runner, "request_json") as request:
                    with self.assertRaisesRegex(ValueError, "SHA-256"):
                        runner.evaluate(args)
                    request.assert_not_called()
                args.questions_sha256 = None
                args.output = root / "search-only"
                args.resume = False
                args.level = "search"
                args.modes = ["vector-all"]
                args.organization = "skip"
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(runner.evaluate(args), 0)
                self.assertEqual(len(received), 3)
                self.assertEqual(received[-1], ("/eval/search", {"question": "search", "mode": "vector-all"}))
                report = json.loads((args.output / "report.json").read_text(encoding="utf-8"))
                self.assertEqual(report["question_count"], 1)
                self.assertEqual(report["dataset_question_count"], 2)
                self.assertEqual(report["metrics"]["answer"], {})
                self.assertIsNone(report["organization"])
                self.assertEqual(report["metrics"]["search"]["vector-all"]["method"]["recall_at_5"], 1)
                args.organization = "rerun"
                with patch.object(runner, "request_json") as request:
                    with self.assertRaisesRegex(ValueError, "Search-only"):
                        runner.evaluate(args)
                    request.assert_not_called()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()
