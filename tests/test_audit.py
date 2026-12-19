from __future__ import annotations

import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent))
import _util as u
from molt.audit import audit_ref, render_audit
from molt.benchmark import generate_seed_dataset
from molt.transcript import discover_sessions


def _rich_session() -> list:
    return [
        u.header("project-demo", ts="2026-12-01T10:00:00Z"),
        u.user("We are building Demo, a billing dashboard.", 1, ts="2026-12-01T10:00:01Z"),
        u.assistant("We decided the staging database is PostgreSQL 16 on port 5433.", 2, ts="2026-12-01T10:00:02Z", tool="read_file"),
        u.tool_result("File read succeeded (40 lines).", 3, ts="2026-12-01T10:00:03Z"),
        u.user("TODO: add a PostgreSQL migration test for the billing table.", 4, ts="2026-12-02T10:00:00Z"),
        u.user("No, don't use SQL Server. I want PostgreSQL support too.", 5, ts="2026-12-02T10:00:01Z"),
        u.assistant("DONE: migrated the users table to PostgreSQL 16.", 6, ts="2026-12-03T10:00:00Z"),
        u.assistant("The build is broken and the invoice export fails with an exception.", 7, ts="2026-12-03T10:00:02Z"),
        u.user("Never delete the original files.", 8, ts="2026-12-04T10:00:00Z"),
        u.compaction(9, ts="2026-12-05T10:00:00Z"),
        u.user("See https://api.demo.example/v2/docs and src/billing/invoice.py for details.", 10, ts="2026-12-06T10:00:00Z"),
    ]


class AuditTests(unittest.TestCase):
    def test_counts_extraction_and_rendering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            u.make_openclaw_session(root, "project-demo", _rich_session())
            ref = discover_sessions(root)[0]
            now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
            result = audit_ref(ref, now=now)
            self.assertEqual(result.project, "demo")
            self.assertEqual(result.events, 10)
            self.assertEqual(result.user_messages, 5)
            self.assertEqual(result.assistant_messages, 3)
            self.assertEqual(result.tool_calls, 1)
            self.assertEqual(result.tool_results, 1)
            self.assertEqual(result.compaction_events, 1)
            self.assertIsNone(result.actual_tokens)
            self.assertGreater(result.estimated_tokens, 0)
            self.assertEqual(result.age_days, 9)
            self.assertEqual(len(result.open_tasks), 1)
            self.assertIn("add a PostgreSQL migration test", result.open_tasks[0]["text"])
            self.assertEqual(len(result.completed_tasks), 1)
            self.assertIn("migrated the users table", result.completed_tasks[0]["text"])
            self.assertTrue(any("PostgreSQL 16 on port 5433" in d["text"] for d in result.decisions))
            self.assertTrue(any("api.demo.example" in r["text"] for r in result.references))
            self.assertTrue(any("invoice.py" in r["text"] for r in result.references))
            self.assertTrue(len(result.issues) >= 1)
            self.assertTrue(any("Never delete the original files" in c["rule"] for c in result.corrections))
            self.assertTrue(all("#" in item["ref"] for item in result.decisions))
            text = render_audit(result, now=now)
            self.assertIn("MOLT AUDIT", text)
            self.assertIn("Estimated Tokens:", text)
            self.assertIn("(estimated)", text)
            self.assertIn("Corrections Detected:", text)

    def test_malformed_lines_do_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            records = _rich_session() + ["not json at all", "{\"type\":\"message\",\"message\":{"]
            u.make_openclaw_session(root, "project-demo", records)
            ref = discover_sessions(root)[0]
            result = audit_ref(ref)
            self.assertEqual(result.malformed_lines, 2)
            self.assertEqual(result.events, 10)

    def test_large_transcript_performance(self):
        with tempfile.TemporaryDirectory() as tmp:
            ds = generate_seed_dataset(Path(tmp) / "oc", total_events=5000)
            self.assertEqual(ds["total_events"], 5000)
            refs = discover_sessions(Path(tmp) / "oc")
            ref = next(r for r in refs if r.session_id == "project-gamehub")
            started = time.perf_counter()
            result = audit_ref(ref)
            elapsed = time.perf_counter() - started
            self.assertEqual(result.events, 2600)
            self.assertLess(elapsed, 20.0)
            self.assertEqual(result.recommendation, "MOLT THIS SESSION")


if __name__ == "__main__":
    unittest.main()
