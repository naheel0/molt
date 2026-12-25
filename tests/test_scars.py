from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent))
import _util as u
from molt.config import Paths
from molt.scars import (
    Ledger,
    ScarConflictError,
    active_scars_for_project,
    classify_kind,
    detect_corrections,
    find_duplicate,
    format_scar,
    superseded_scars_for_project,
    to_rule,
)
from molt.transcript import normalise_entry


def _events(texts: list[str]):
    events = []
    for i, text in enumerate(texts, start=1):
        entry = normalise_entry(u.user(text, i, ts=f"2026-12-0{i}T10:00:00Z"), i)
        events.append(entry)
    return events


class ScarDetectionTests(unittest.TestCase):
    def test_detects_patterns_and_skips_plain_negatives(self):
        texts = [
            "No, don't use SQL Server. I want PostgreSQL support too.",
            "I already told you to use Markdown instead of PDF for the weekly report.",
            "Never delete the original files.",
            "Don't modify the existing API contract.",
            "Don't install unnecessary dependencies.",
            "Stop rewriting the whole file when a patch is enough.",
            "Remember, always run the tests before committing.",
            "For now, don't use port 3000 for this demo.",
            "That's not what I asked.",
            "You made the same mistake again.",
            "The database is not reachable from this network.",
            "This coffee is not great.",
        ]
        candidates = detect_corrections(_events(texts), "project-gamehub", "gamehub")
        rules = [c["rule"] for c in candidates]
        self.assertTrue(any("Markdown instead of PDF" in r for r in rules))
        self.assertIn("Never delete the original files.", rules)
        self.assertIn("Don't modify the existing API contract.", rules)
        self.assertIn("Don't install unnecessary dependencies.", rules)
        self.assertTrue(any("Always run the tests before committing." == r for r in rules))
        # Plain negative statements without a correction pattern are not candidates.
        self.assertFalse(any("database is not reachable" in c["original_correction"] for c in candidates))
        self.assertFalse(any("coffee" in c["original_correction"] for c in candidates))
        temp = [c for c in candidates if c["kind"] == "temporary_instruction"]
        self.assertEqual(len(temp), 1)
        self.assertEqual(temp[0]["scope"], "project:gamehub")

    def test_kinds_and_scopes(self):
        self.assertEqual(classify_kind("For now, don't use port 3000.", "gamehub")[0], "temporary_instruction")
        self.assertEqual(classify_kind("Don't modify the existing API contract in this repo.", "gamehub")[0], "project_constraint")
        self.assertEqual(classify_kind("Never delete the original files.", "gamehub")[0:2], ("permanent_rule", "global"))
        self.assertEqual(classify_kind("Please don't use tabs.", "gamehub")[0], "user_preference")

    def test_to_rule_normalises(self):
        self.assertEqual(to_rule("Remember, always run the tests before committing."), "Always run the tests before committing.")
        self.assertEqual(to_rule("I already told you to use Markdown instead of PDF."), "Use Markdown instead of PDF.")
        self.assertEqual(to_rule("No, don't use SQL Server."), "Don't use SQL Server.")

    def test_confidence_category_and_metadata(self):
        candidates = detect_corrections(_events(["Never delete the original files."]), "s1", "gamehub")
        c = candidates[0]
        for key in ("rule", "original_correction", "category", "scope", "source_session",
                    "source_event_id", "created_at", "confidence", "patterns"):
            self.assertIn(key, c)
        self.assertEqual(c["category"], "files-and-data")
        self.assertEqual(c["confidence"], "high")


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = Paths(Path(self.tmp.name) / "home")
        self.paths.ensure()
        self.ledger = Ledger(self.paths)

    def tearDown(self):
        self.tmp.cleanup()

    def test_lifecycle_never_auto_activates_and_history(self):
        candidates = detect_corrections(_events([
            "No, don't use SQL Server. I want PostgreSQL support too.",
            "Never delete the original files.",
            "For now, don't use port 3000 for this demo.",
            "Always run the tests before committing.",
        ]), "s1", "gamehub")
        stored = self.ledger.add_candidates(candidates)
        self.assertEqual(len(stored), 3, "temporary instruction must not become a scar")
        self.assertTrue(all(s["status"] == "candidate" for s, _ in stored))
        self.assertEqual(active_scars_for_project(self.ledger.load()["scars"], "gamehub"), [])

        first = stored[0][0]
        approved = self.ledger.approve(first["id"])
        self.assertEqual(approved["status"], "active")
        active = active_scars_for_project(self.ledger.load()["scars"], "gamehub")
        self.assertEqual([s["id"] for s in active], [first["id"]])

        rejected = self.ledger.reject(stored[2][0]["id"])
        self.assertEqual(rejected["status"], "rejected")
        with self.assertRaises(ValueError):
            self.ledger.reject(first["id"])

        deactivated = self.ledger.deactivate(first["id"])
        self.assertEqual(deactivated["status"], "deactivated")
        self.assertEqual(active_scars_for_project(self.ledger.load()["scars"], "gamehub"), [])
        self.ledger.activate(first["id"])
        self.assertEqual(len(active_scars_for_project(self.ledger.load()["scars"], "gamehub")), 1)

        history = [json.loads(line) for line in self.paths.scar_history_file.read_text(encoding="utf-8").splitlines()]
        events = [h["event"] for h in history]
        self.assertIn("candidate_detected", events)
        self.assertIn("approved", events)
        self.assertIn("rejected", events)
        self.assertIn("deactivated", events)
        self.assertIn("activated", events)

    def test_duplicates_do_not_overwrite_or_duplicate(self):
        scar, created = self.ledger.add("Never delete the original files.", status="candidate")
        self.assertTrue(created)
        dup, created2 = self.ledger.add("Never delete the original files", status="candidate")
        self.assertFalse(created2)
        self.assertEqual(dup["id"], scar["id"])
        near, created3 = self.ledger.add("Never delete original files!", status="candidate")
        self.assertFalse(created3)
        self.assertEqual(near["id"], scar["id"])
        self.assertEqual(len(self.ledger.list()), 1)
        # A rejected scar may be re-proposed as a fresh candidate.
        self.ledger.reject(scar["id"])
        again, created4 = self.ledger.add("Never delete the original files.", status="candidate")
        self.assertTrue(created4)
        self.assertNotEqual(again["id"], scar["id"])

    def test_violations_and_show_format(self):
        scar, _ = self.ledger.add("Never commit the .env file.", scope="project:invoicely", status="active")
        self.ledger.record_violation(scar["id"], evidence="assistant suggested staging .env")
        self.ledger.record_violation(scar["id"])
        got = self.ledger.get(scar["id"])
        self.assertEqual(got["violations"], 2)
        self.assertIsNotNone(got["last_violation_date"])
        text = format_scar(got)
        self.assertIn("Rule:", text)
        self.assertIn("Source:", text)
        self.assertIn("Violations:", text)
        self.assertIn("invoicely project", text)

    def test_project_scoping_and_manual_add(self):
        proj_scar, _ = self.ledger.add("Never commit the .env file.", scope="project:invoicely", status="active")
        global_scar, _ = self.ledger.add("Always run the tests before committing.", status="active")
        self.assertEqual([s["id"] for s in active_scars_for_project(self.ledger.load()["scars"], "invoicely")],
                         [proj_scar["id"], global_scar["id"]])
        self.assertEqual([s["id"] for s in active_scars_for_project(self.ledger.load()["scars"], "gamehub")],
                         [global_scar["id"]])
        self.assertEqual([s["id"] for s in active_scars_for_project(
            self.ledger.load()["scars"], "invoicely", "commit .env")], [proj_scar["id"]])
        self.assertEqual([s["id"] for s in active_scars_for_project(
            self.ledger.load()["scars"], "invoicely", "tests before committing")], [global_scar["id"]])
        # Update keeps history and refuses duplicates.
        other, _ = self.ledger.add("Never force-push to main.", status="active")
        self.assertEqual(self.ledger.update_rule(other["id"], "Never commit the .env file.")["id"], proj_scar["id"])
        with self.assertRaises(ValueError):
            self.ledger.add("   ")

    def test_update_scar_edits_fields_and_refuses_duplicates(self):
        s1, _ = self.ledger.add("Don't use SQL Server. I want PostgreSQL support too.", status="candidate")
        s2, _ = self.ledger.add("Never delete the original files.", status="candidate")
        updated = self.ledger.update_scar(
            s1["id"], scope="project:Game Hub", category="Database", kind="project_constraint"
        )
        self.assertEqual(updated["scope"], "project:game-hub")
        self.assertEqual(updated["category"], "database")
        self.assertEqual(updated["kind"], "project_constraint")
        # Duplicate: refused and nothing changes.
        with self.assertRaises(ValueError):
            self.ledger.update_scar(s1["id"], rule="Never delete the original files.")
        self.assertEqual(self.ledger.get(s1["id"])["rule"], "Don't use SQL Server. I want PostgreSQL support too.")
        # Invalid scope / empty update / unknown id.
        with self.assertRaises(ValueError):
            self.ledger.update_scar(s1["id"], scope="team:x")
        with self.assertRaises(ValueError):
            self.ledger.update_scar(s1["id"])
        with self.assertRaises(KeyError):
            self.ledger.update_scar("SCAR-999", rule="Something new here.")
        # Valid rule edit + scope back to global; history records the update.
        edited = self.ledger.update_scar(
            s1["id"], rule="Support PostgreSQL as well as SQL Server.", scope="global"
        )
        self.assertEqual(edited["rule"], "Support PostgreSQL as well as SQL Server.")
        self.assertEqual(edited["scope"], "global")
        history = [json.loads(line) for line in self.paths.scar_history_file.read_text(encoding="utf-8").splitlines()]
        self.assertTrue(any(h["event"] == "updated" and h["scar_id"] == s1["id"] for h in history))
        self.assertEqual(self.ledger.get(s2["id"])["rule"], "Never delete the original files.")

    def test_temporary_instructions_cannot_be_forced_as_scars(self):
        with self.assertRaises(ValueError):
            self.ledger.add("Don't use port 3000.", kind="temporary_instruction")

    def test_approve_blocks_on_category_conflict_and_keeps_both(self):
        old, _ = self.ledger.add("Don't use SQL Server. I want PostgreSQL support too.", scope="global", status="active")
        cand, _ = self.ledger.add("Use SQL Server for the gamehub reporting table.", scope="project:gamehub", status="candidate")
        with self.assertRaises(ScarConflictError) as ctx:
            self.ledger.approve(cand["id"])
        self.assertEqual([c["id"] for c in ctx.exception.conflicts], [old["id"]])
        self.assertIn("--supersedes", str(ctx.exception))
        self.assertIn("--keep-both", str(ctx.exception))
        self.assertEqual(self.ledger.get(cand["id"])["status"], "candidate")
        approved = self.ledger.approve(cand["id"], keep_both=True)
        self.assertEqual(approved["status"], "active")
        self.assertEqual(self.ledger.get(old["id"])["status"], "active")
        # A different category does not conflict.
        other, _ = self.ledger.add("Always use Markdown for the report.", scope="project:gamehub", status="candidate")
        self.assertEqual(self.ledger.approve(other["id"])["status"], "active")

    def test_approve_supersedes_deactivates_old_everywhere(self):
        old, _ = self.ledger.add("Don't use SQL Server. Use PostgreSQL instead.", scope="global", status="active")
        cand, _ = self.ledger.add("Use SQL Server for the reporting table.", scope="global", status="candidate")
        approved = self.ledger.approve(cand["id"], supersedes=old["id"])
        self.assertEqual(approved["status"], "active")
        self.assertEqual(approved["supersedes"], old["id"])
        self.assertFalse(approved["supersedes_scope_only"])
        old_after = self.ledger.get(old["id"])
        self.assertEqual(old_after["status"], "superseded")
        self.assertEqual(old_after["superseded_by"], cand["id"])
        self.assertTrue(old_after["superseded_at"])
        scars = self.ledger.load()["scars"]
        self.assertEqual([s["id"] for s in active_scars_for_project(scars, "gamehub")], [cand["id"]])
        items = superseded_scars_for_project(scars, "gamehub")
        self.assertEqual([(x["scar"]["id"], x["by"], x["scope_only"]) for x in items],
                         [(old["id"], cand["id"], False)])
        history = [json.loads(line) for line in self.paths.scar_history_file.read_text(encoding="utf-8").splitlines()]
        events = [(h["event"], h["scar_id"]) for h in history]
        self.assertIn(("superseded", old["id"]), events)
        self.assertIn(("approved", cand["id"]), events)

    def test_scope_only_supersede_shadows_old_only_in_that_project(self):
        old, _ = self.ledger.add("Don't use SQL Server. Use PostgreSQL instead.", scope="global", status="active")
        cand, _ = self.ledger.add("Use SQL Server for the gamehub reporting table.", scope="project:gamehub", status="candidate")
        approved = self.ledger.approve(cand["id"], supersedes=old["id"], scope_only=True)
        self.assertTrue(approved["supersedes_scope_only"])
        self.assertEqual(self.ledger.get(old["id"])["status"], "active")
        scars = self.ledger.load()["scars"]
        self.assertEqual([s["id"] for s in active_scars_for_project(scars, "gamehub")], [cand["id"]])
        self.assertEqual([s["id"] for s in active_scars_for_project(scars, "invoicely")], [old["id"]])
        self.assertEqual([s["id"] for s in active_scars_for_project(scars, "gamehub", "SQL Server")], [cand["id"]])
        items = superseded_scars_for_project(scars, "gamehub")
        self.assertEqual([(x["scar"]["id"], x["by"], x["scope_only"]) for x in items],
                         [(old["id"], cand["id"], True)])
        self.assertEqual(superseded_scars_for_project(scars, "invoicely"), [])

    def test_supersede_validation(self):
        active, _ = self.ledger.add("Don't use SQL Server.", scope="global", status="active")
        cand, _ = self.ledger.add("Use SQL Server for reporting.", scope="global", status="candidate")
        with self.assertRaises(ValueError):
            self.ledger.approve(cand["id"], supersedes=active["id"], scope_only=True)
        with self.assertRaises(KeyError):
            self.ledger.approve(cand["id"], supersedes="SCAR-999")
        self.ledger.reject(cand["id"])
        cand2, _ = self.ledger.add("Use SQL Server for analytics.", scope="global", status="candidate")
        with self.assertRaises(ValueError):
            self.ledger.approve(cand2["id"], supersedes=cand["id"])
        with self.assertRaises(ValueError):
            self.ledger.approve(cand2["id"], supersedes=active["id"], keep_both=True)

    def test_reject_reason_and_redetection_flag(self):
        cand, _ = self.ledger.add("Don't use SQL Server. I want PostgreSQL support too.", status="candidate")
        rejected = self.ledger.reject(cand["id"], reason="Staging still runs SQL Server.")
        self.assertEqual(rejected["rejected_reason"], "Staging still runs SQL Server.")
        self.assertTrue(rejected["rejected_at"])
        again, created = self.ledger.add("Don't use SQL Server. I want PostgreSQL support too.", status="candidate")
        self.assertTrue(created)
        self.assertNotEqual(again["id"], cand["id"])
        self.assertEqual(again["previously_rejected_as"], cand["id"])
        self.assertEqual(again["previously_rejected_reason"], "Staging still runs SQL Server.")
        self.assertTrue(again["previously_rejected_at"])
        text = format_scar(again)
        self.assertIn("Previously rejected:", text)
        self.assertIn(cand["id"], text)
        history = [json.loads(line) for line in self.paths.scar_history_file.read_text(encoding="utf-8").splitlines()]
        rejected_events = [h for h in history if h["event"] == "rejected"]
        self.assertEqual(rejected_events[0]["detail"], "Staging still runs SQL Server.")


if __name__ == "__main__":
    unittest.main()
