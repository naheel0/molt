from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent))
import _util as u
from molt.archive import (
    archive_session,
    find_archive,
    list_archives,
    load_project_metadata,
    restore_archive,
    verify_archives,
)
from molt.audit import audit_ref
from molt.benchmark import generate_seed_dataset
from molt.config import DEFAULT_CONFIG, Paths
from molt.core import perform_molt
from molt.handoff import build_handoff
from molt.llm import REQUIRED_HANDOFF_HEADINGS
from molt.recall import build_recall_context
from molt.redact import redact
from molt.storage import MoltError, safe_join, sha256_file
from molt.transcript import discover_sessions


class ArchiveHandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.openclaw = base / "openclaw"
        descriptor = generate_seed_dataset(self.openclaw, total_events=1400)
        self.descriptor = descriptor
        self.paths = Paths(base / "molt-home")
        self.paths.ensure()
        self.cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        self.refs = discover_sessions(self.openclaw)
        self.ref = next(r for r in self.refs if r.session_id == "project-gamehub")

    def tearDown(self):
        self.tmp.cleanup()

    def test_handoff_sections_facts_redaction_and_refs(self):
        res = perform_molt(self.paths, self.cfg, self.ref, use_llm=False)
        md = res["handoff"]["handoff_markdown"]
        positions = [md.find(h) for h in REQUIRED_HANDOFF_HEADINGS]
        self.assertTrue(all(p >= 0 for p in positions), "all required handoff headings must exist")
        self.assertEqual(positions, sorted(positions), "headings must stay in the documented order")
        self.assertIn("[src: project-gamehub#", md)
        self.assertIn("PostgreSQL 16 on port 5433", md)
        self.assertIn("[REDACTED]", md)
        self.assertNotIn(self.descriptor["secret_marker"], md)
        self.assertNotIn("sk-proj-", md)
        # Awaiting-review note is present; no rule was auto-activated.
        self.assertIn("awaiting review", md)
        self.assertEqual(Ledger_active(self.paths), [])
        handoff_file = self.paths.project_dir("gamehub") / "HANDOFF.md"
        self.assertTrue(handoff_file.is_file())
        self.assertEqual(handoff_file.read_text(encoding="utf-8"), md)
        self.assertTrue((self.paths.project_dir("gamehub") / "decisions.md").is_file())
        self.assertTrue((self.paths.project_dir("gamehub") / "tasks.md").is_file())

        # Archive is byte-exact copy, original untouched.
        rec = res["archive"]
        archived = self.paths.home / rec["archived_rel"]
        self.assertTrue(archived.is_file())
        self.assertEqual(sha256_file(archived), rec["sha256"])
        self.assertEqual(sha256_file(self.ref.path), rec["sha256"])
        self.assertEqual(rec["size_bytes"], archived.stat().st_size)

        meta = load_project_metadata(self.paths, "gamehub")
        self.assertIn("project-gamehub", meta["sessions"])
        self.assertEqual(meta["sessions"]["project-gamehub"]["archive_id"], rec["archive_id"])

    def test_archive_is_idempotent_and_new_version_creates_new_snapshot(self):
        res1 = perform_molt(self.paths, self.cfg, self.ref, use_llm=False)
        self.assertTrue(res1["archive_created"])
        res2 = perform_molt(self.paths, self.cfg, self.ref, use_llm=False)
        self.assertFalse(res2["archive_created"])
        self.assertEqual(len(list_archives(self.paths)), 1)
        with open(self.ref.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(u.user("One more message after the molting.", 9999)) + "\n")
        res3 = perform_molt(self.paths, self.cfg, self.ref, use_llm=False)
        self.assertTrue(res3["archive_created"])
        self.assertEqual(len(list_archives(self.paths)), 2)

    def test_restore_verifies_checksum_and_refuses_overwrite(self):
        res = perform_molt(self.paths, self.cfg, self.ref, use_llm=False)
        archive_id = res["archive"]["archive_id"]
        out = restore_archive(self.paths, archive_id)
        self.assertEqual(sha256_file(out), res["archive"]["sha256"])
        with self.assertRaises(MoltError):
            restore_archive(self.paths, archive_id)
        forced = restore_archive(self.paths, archive_id, force=True)
        self.assertTrue(forced.is_file())
        backups = list(forced.parent.glob(forced.name + ".bak-*"))
        self.assertEqual(len(backups), 1)

        # Corrupt the archive: restore must refuse and verify must report failure.
        archived = self.paths.home / res["archive"]["archived_rel"]
        archived.write_bytes(archived.read_bytes() + b"tampered")
        with self.assertRaises(MoltError):
            restore_archive(self.paths, archive_id, to=Path(self.tmp.name) / "x.jsonl")
        checks = verify_archives(self.paths)
        self.assertFalse(checks[0]["ok"])

    def test_path_traversal_is_rejected(self):
        with self.assertRaises(MoltError):
            safe_join(self.paths.home, "..", "outside.txt")
        res = perform_molt(self.paths, self.cfg, self.ref, use_llm=False)
        meta_file = self.paths.project_dir("gamehub") / "metadata.json"
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        meta["archives"][0]["archived_rel"] = "../../outside.jsonl"
        meta_file.write_text(json.dumps(meta), encoding="utf-8")
        with self.assertRaises(MoltError):
            restore_archive(self.paths, res["archive"]["archive_id"])
        self.assertFalse(verify_archives(self.paths)[0]["ok"])

    def test_handoff_from_audit_contains_lessons_when_scar_active(self):
        # Approve one candidate, then rebuild handoff: it must show the active rule.
        res = perform_molt(self.paths, self.cfg, self.ref, use_llm=False)
        from molt.scars import Ledger

        ledger = Ledger(self.paths)
        cand = ledger.list("candidate")[0]
        ledger.approve(cand["id"])
        res2 = perform_molt(self.paths, self.cfg, self.ref, use_llm=False)
        md = res2["handoff"]["handoff_markdown"]
        self.assertIn(f"[{cand['id']}]", md)
        self.assertIn(cand["rule"], md)

    def test_redact_patterns(self):
        text = ("key sk-proj-abcdef1234567890abcdefgh token ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 "
                "password: hunter2secret AKIAIOSFODNN7EXAMPLE https://user:pass@example.com/x Bearer abcdefghijklmnop")
        out = redact(text)
        for secret in ("sk-proj-abcdef", "ghp_ABC", "hunter2secret", "AKIAIOSFODNN7EXAMPLE", "user:pass", "abcdefghijklmnop"):
            self.assertNotIn(secret, out)
        self.assertIn("[REDACTED]", out)
        self.assertEqual(redact("plain markdown text about PostgreSQL 16"), "plain markdown text about PostgreSQL 16")


def Ledger_active(paths: Paths):
    from molt.scars import Ledger

    return Ledger(paths).list("active")


if __name__ == "__main__":
    unittest.main()
