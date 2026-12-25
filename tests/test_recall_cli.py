from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent))
import _util as u
from molt.benchmark import generate_seed_dataset


class CliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.openclaw = base / "openclaw"
        cls.home = base / "home"
        generate_seed_dataset(cls.openclaw, total_events=1400)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_cli(self, *args: str, expect: int = 0, openclaw_dir: Path | None = None) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(u.SRC)
        env["PYTHONIOENCODING"] = "utf-8"
        cmd = [sys.executable, "-m", "molt.cli", *args, "--home", str(self.home),
               "--openclaw-dir", str(openclaw_dir or self.openclaw)]
        proc = subprocess.run(cmd, cwd=str(u.ROOT), env=env, capture_output=True, text=True, encoding="utf-8")
        if proc.returncode != expect:
            self.fail(f"CLI {' '.join(args)} exited {proc.returncode}, expected {expect}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        return proc

    def test_01_audit_and_molt(self):
        out = json.loads(self.run_cli("audit", "--all", "--json").stdout)
        self.assertEqual(len(out), 3)
        one = json.loads(self.run_cli("audit", "--session", "project-gamehub", "--json").stdout)
        self.assertEqual(one["session_id"], "project-gamehub")
        self.assertGreater(one["events"], 500)
        self.assertEqual(len(one["open_tasks"]), 5)
        self.assertGreaterEqual(len(one["decisions"]), 5)
        text = self.run_cli("audit", "--session", "project-gamehub").stdout
        self.assertIn("MOLT AUDIT", text)
        self.assertIn("Recommendation:", text)

        self.run_cli("molt", "--session", "project-gamehub")
        handoff = self.home / "archive" / "gamehub" / "HANDOFF.md"
        self.assertTrue(handoff.is_file())
        self.assertIn("PostgreSQL 16 on port 5433", handoff.read_text(encoding="utf-8"))
        # Molt all other projects.
        self.run_cli("molt", "--project", "invoicely")
        self.run_cli("molt", "--project", "portfolio")
        self.assertIn("Stripe webhook endpoint", (self.home / "archive" / "invoicely" / "HANDOFF.md").read_text(encoding="utf-8"))

    def test_02_scars_review_and_recall(self):
        review = json.loads(self.run_cli("scars", "review", "--json").stdout)
        candidates = review["candidates"]
        self.assertEqual(len(candidates), 9, "7 gamehub + 1 invoicely + 1 portfolio corrections, no temporary")
        self.assertTrue(all(c["status"] == "candidate" for c in candidates))

        by_rule = {c["rule"]: c["id"] for c in candidates}
        env_id = next(cid for rule, cid in by_rule.items() if ".env" in rule)
        self.run_cli("scars", "approve", env_id)
        approved = json.loads(self.run_cli("scars", "review", "--approve", candidates[0]["id"], "--json").stdout)
        self.assertEqual(len(approved["candidates"]), 7)

        recall = self.run_cli("recall", "--project", "gamehub").stdout
        self.assertIn("MOLT RECALL", recall)
        self.assertIn(candidates[0]["id"], recall)
        self.assertNotIn("Stripe webhook endpoint", recall, "other projects' handoffs must not leak into gamehub recall")
        self.assertNotIn(".env file", recall, "project-scoped invoicely rule must not leak into gamehub recall")
        inv = self.run_cli("recall", "--project", "invoicely").stdout
        self.assertIn(env_id, inv)
        # Query-focused recall retrieves matching sections and transcript lines.
        q = self.run_cli("recall", "--project", "gamehub", "--query", "PostgreSQL migration", "--json").stdout
        payload = json.loads(q)
        self.assertIn("PostgreSQL", payload["markdown"])
        self.assertTrue(payload.get("transcript_matches"))

    def test_03_archive_and_scars_management(self):
        records = json.loads(self.run_cli("archive", "list", "--json").stdout)
        self.assertEqual(len(records), 3)
        target = Path(self.tmp.name) / "restore-test" / "restored.jsonl"
        self.run_cli("archive", "restore", records[0]["archive_id"], "--to", str(target))
        self.assertTrue(target.is_file())
        verified = json.loads(self.run_cli("archive", "verify", "--json").stdout)
        self.assertTrue(all(v["ok"] for v in verified))

        bare = self.run_cli("scars").stdout
        self.assertIn("MOLT SCARS", bare)
        added = self.run_cli("scars", "add", "Never force-push to main.", "--category", "git").stdout
        self.assertIn("Added SCAR-", added)
        dup = self.run_cli("scars", "add", "Never force-push to main").stdout
        self.assertIn("Duplicate", dup)
        listing = json.loads(self.run_cli("scars", "list", "--json").stdout)
        manual = next(s for s in listing if s["rule"].startswith("Never force-push"))
        self.assertEqual(manual["status"], "active")
        self.assertEqual(manual["scope"], "global")
        shown = self.run_cli("scars", "show", manual["id"]).stdout
        self.assertIn("Never force-push to main.", shown)
        self.run_cli("scars", "violation", manual["id"], "--evidence", "assistant proposed force push")
        violations = json.loads(self.run_cli("scars", "violations", "--json").stdout)
        self.assertTrue(any(v["id"] == manual["id"] and v["violations"] == 1 for v in violations))
        edited = json.loads(self.run_cli(
            "scars", "update", manual["id"], "--scope", "project:gamehub",
            "--category", "git", "--rule", "Never force-push to the shared main branch.", "--json"
        ).stdout)
        self.assertEqual(edited["scope"], "project:gamehub")
        self.assertEqual(edited["rule"], "Never force-push to the shared main branch.")
        dup_update = self.run_cli("scars", "update", manual["id"], "--rule", "Never delete the original files.", expect=1)
        self.assertIn("matches existing", dup_update.stderr)
        self.run_cli("scars", "deactivate", manual["id"])
        self.assertEqual(json.loads(self.run_cli("scars", "show", manual["id"], "--json").stdout)["status"], "deactivated")

        status = json.loads(self.run_cli("status", "--json").stdout)
        self.assertEqual(status["sessions_discovered"], 3)
        self.assertEqual(status["archives"], 3)
        self.assertIn("gamehub", status["projects_with_handoffs"])
        self.assertGreaterEqual(status["scars"]["active"], 2)

    def test_04_errors(self):
        proc = self.run_cli("audit", "--session", "does-not-exist", expect=1)
        self.assertIn("No session matches", proc.stderr)
        proc = self.run_cli("scars", "show", "SCAR-999", expect=1)
        self.assertIn("Unknown scar id", proc.stderr)
        proc = self.run_cli("benchmark", "--provider", "openai", "--out", str(Path(self.tmp.name) / "b"), expect=1)
        self.assertIn("requires --model and --base-url", proc.stderr)

    def test_05_install_skill_is_self_contained(self):
        oc = Path(self.tmp.name) / "openclaw-install-target"
        proc = self.run_cli("install-skill", "--with-hook", "--force", openclaw_dir=oc)
        skill = oc / "workspace" / "skills" / "molt"
        self.assertIn("name: molt", (skill / "SKILL.md").read_text(encoding="utf-8"))
        self.assertTrue((skill / "lib" / "molt" / "cli.py").is_file())
        self.assertTrue((oc / "hooks" / "molt-memory" / "HOOK.md").is_file())
        self.assertTrue((oc / "hooks" / "molt-memory" / "handler.js").is_file())
        launcher = skill / "scripts" / "molt.py"
        out = subprocess.run([sys.executable, str(launcher), "--version"], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("molt 0.1.0", out.stdout)
        # Second run without --force refuses to clobber an existing install.
        again = self.run_cli("install-skill", expect=1, openclaw_dir=oc)
        self.assertIn("already exists", again.stderr)

    def test_06_scar_conflicts_supersede_and_reason(self):
        from molt.config import Paths
        from molt.scars import Ledger

        ledger = Ledger(Paths(self.home))
        old = next(s for s in ledger.list("active") if "SQL Server" in s["rule"])
        cand, created = ledger.add(
            "Use SQL Server for the gamehub reporting table.",
            scope="project:gamehub", category="database", status="candidate",
        )
        self.assertTrue(created)
        blocked = self.run_cli("scars", "approve", cand["id"], expect=1)
        self.assertIn("conflicts with active scar", blocked.stderr)
        self.assertIn("--supersedes " + old["id"], blocked.stderr)
        self.assertIn("--keep-both", blocked.stderr)
        self.assertEqual(ledger.get(cand["id"])["status"], "candidate")

        out = self.run_cli("scars", "approve", cand["id"], "--supersedes", old["id"], "--scope-only").stdout
        self.assertIn("-> active", out)
        self.assertIn("only", out)
        recall = self.run_cli("recall", "--project", "gamehub").stdout
        self.assertIn("Superseded Scars (history, do not follow)", recall)
        self.assertIn(old["id"], recall)
        self.assertIn("overridden here by " + cand["id"], recall)
        inv = self.run_cli("recall", "--project", "invoicely").stdout
        self.assertNotIn("Superseded Scars", inv)
        listing = json.loads(self.run_cli("scars", "list", "--status", "active", "--json").stdout)
        self.assertIn(old["id"], [s["id"] for s in listing], "scope-only keeps the global rule active")

        existing = next(s for s in ledger.list("candidate") if "original files" in s["rule"])
        rejected = self.run_cli("scars", "reject", existing["id"], "--reason", "Old import artifacts are needed.").stdout
        self.assertIn("Reason: Old import artifacts are needed.", rejected)
        redetected = self.run_cli("molt", "--project", "gamehub").stdout
        self.assertIn("matches previously rejected " + existing["id"], redetected)
        again = next(
            s for s in ledger.list("candidate")
            if s["rule"] == existing["rule"] and s.get("previously_rejected_as") == existing["id"]
        )
        self.assertEqual(again["previously_rejected_reason"], "Old import artifacts are needed.")


if __name__ == "__main__":
    unittest.main()
