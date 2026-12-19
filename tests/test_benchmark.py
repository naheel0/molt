from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent))
import _util as u
from molt.benchmark import generate_seed_dataset, render_benchmark_report, run_benchmark


class BenchmarkTests(unittest.TestCase):
    def test_seed_dataset_is_reproducible_structure(self):
        with tempfile.TemporaryDirectory() as tmp:
            d1 = generate_seed_dataset(Path(tmp) / "a", total_events=900, seed=42)
            d2 = generate_seed_dataset(Path(tmp) / "b", total_events=900, seed=42)
            self.assertEqual(d1["total_events"], 900)
            self.assertEqual([p["events"] for p in d1["projects"]], [p["events"] for p in d2["projects"]])
            self.assertEqual(sum(p["events"] for p in d1["projects"]), 900)
            self.assertEqual(len(d1["projects"]), 3)
            # Exactly 5 key facts + 5 open tasks belong to gamehub in the descriptor.
            self.assertEqual(sum(1 for f in d1["facts"] if f["project"] == "gamehub"), 8)
            # The session opens with a real project goal, not filler.
            first_event = json.loads(Path(d1["projects"][0]["path"]).read_text(encoding="utf-8").splitlines()[1])
            self.assertIn("GameHub", first_event["message"]["content"][0]["text"])
            # Malformed-free deterministic transcript body apart from timestamps.
            t1 = Path(d1["projects"][0]["path"]).read_text(encoding="utf-8")
            t2 = Path(d2["projects"][0]["path"]).read_text(encoding="utf-8")
            strip = lambda t: [json.loads(line).get("message") for line in t.splitlines() if line.strip()]
            self.assertEqual(strip(t1), strip(t2))

    def test_benchmark_synthetic_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = run_benchmark(tmp, total_events=1500, seed=42, provider="synthetic")
            a, b, c = results["scenario_a_audit"], results["scenario_b_molt"], results["scenario_c_scar_ledger"]
            self.assertEqual(results["dataset"]["total_events"], 1500)
            self.assertGreater(a["total_events"], 500)
            self.assertGreater(a["estimated_tokens"], 0)
            self.assertEqual(b["facts_preserved"], b["facts_checked"])
            self.assertTrue(b["source_unmodified"])
            self.assertTrue(b["archive_sha256_matches"])
            self.assertTrue(b["secret_redacted_in_handoff"])
            self.assertLess(b["handoff_bytes"], b["transcript_bytes"])
            self.assertGreater(b["context_token_reduction_ratio"], 1)
            self.assertEqual(c["provider"], "synthetic")
            self.assertIn("not an LLM", c["provider_description"])
            self.assertEqual(c["without_molt"]["repeated_mistakes"], c["cases_total"])
            self.assertEqual(c["with_molt"]["repeated_mistakes"], 0)
            self.assertEqual(c["rule_retrieval_accuracy"], 1.0)
            self.assertEqual(c["false_positive_rule_activation_rate"], 0.0)
            self.assertEqual(c["auto_activated_without_approval"], 0)
            self.assertEqual(c["temporary_instructions_stored"], 0)
            # Machine-readable JSON + readable Markdown report exist and agree.
            report_json = json.loads((Path(tmp) / "benchmark-results.json").read_text(encoding="utf-8"))
            self.assertEqual(report_json["scenario_b_molt"]["facts_preserved"], b["facts_preserved"])
            md = (Path(tmp) / "BENCHMARK_REPORT.md").read_text(encoding="utf-8")
            self.assertIn("# Molt Benchmark Report", md)
            self.assertIn("Scenario C - Scar Ledger", md)


    def test_benchmark_openai_provider_wiring(self):
        import molt.benchmark as bm

        calls: list[tuple[str, str, str]] = []

        def fake_chat(base_url, model, api_key_env, system, user, timeout=180.0):
            calls.append((base_url, model, api_key_env))
            with_ctx = "Active Scars" in user
            case = next(c for c in bm._TEST_CASES if c["task"] in user)
            return case["compliant"] if with_ctx else case["default_wrong"]

        os.environ["MOLT_TEST_FAKE_KEY"] = "dummy-value"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                with mock.patch.object(bm, "_openai_chat", side_effect=fake_chat):
                    results = run_benchmark(
                        tmp, total_events=1400, seed=42, provider="openai",
                        openai_model="fake/model", openai_base_url="https://example.invalid/v1",
                        openai_api_key_env="MOLT_TEST_FAKE_KEY",
                    )
                c = results["scenario_c_scar_ledger"]
                self.assertEqual(c["provider"], "openai")
                self.assertEqual(c["model"], "fake/model")
                self.assertEqual(c["options"]["api_key_env"], "MOLT_TEST_FAKE_KEY")
                self.assertIn("example.invalid", c["provider_description"])
                self.assertEqual(len(calls), 16)
                self.assertTrue(all(b == "https://example.invalid/v1" for b, _m, _k in calls))
                self.assertEqual(c["without_molt"]["repeated_mistakes"], 8)
                self.assertEqual(c["with_molt"]["repeated_mistakes"], 0)
                self.assertEqual(c["rule_retrieval_accuracy"], 1.0)
                md = (Path(tmp) / "BENCHMARK_REPORT.md").read_text(encoding="utf-8")
                self.assertIn("openai-compatible:fake/model", md)
                self.assertNotIn("dummy-value", md)
                raw = (Path(tmp) / "benchmark-results.json").read_text(encoding="utf-8")
                self.assertNotIn("dummy-value", raw)
        finally:
            os.environ.pop("MOLT_TEST_FAKE_KEY", None)


if __name__ == "__main__":
    unittest.main()
