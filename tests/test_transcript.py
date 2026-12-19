from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path

import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parent))
import _util as u
from molt.audit import audit_ref, estimate_tokens
from molt.transcript import (
    discover_sessions,
    export_session_bytes,
    infer_project,
    load_session,
    parse_jsonl_text,
)


class TranscriptTests(unittest.TestCase):
    def test_parse_malformed_and_metadata(self):
        text = "\n".join([
            '{"type":"session","id":"s1","cwd":"/home/dev/demo","timestamp":"2026-12-01T10:00:00Z"}',
            '{"type":"message","id":"e1","timestamp":"2026-12-01T10:00:01Z","message":{"role":"user","content":[{"type":"text","text":"Hello there, please help me."}]}}',
            'this is not json',
            '{"broken": ',
            '[1,2,3]',
            '{"type":"message","id":"e2","timestamp":"2026-12-01T10:00:02Z","message":{"role":"assistant","content":[{"type":"text","text":"Sure, I will help."},{"type":"toolCall","name":"read_file","arguments":{"path":"src/app.py"}}],"usage":{"input_tokens":120,"output_tokens":30}}}',
            '{"type":"message","id":"e3","timestamp":"2026-12-01T10:00:03Z","message":{"role":"toolResult","toolName":"read_file","content":[{"type":"text","text":"print(1)"}]}}',
            '{"type":"compaction","id":"e4","timestamp":"2026-12-01T10:00:04Z","summary":"Earlier summary"}',
            '{"type":"custom","id":"e5","timestamp":"2026-12-01T10:00:05Z","content":"opaque extension state that is huge "}',
        ])
        events, header, malformed, total = parse_jsonl_text(text)
        self.assertEqual(header["id"], "s1")
        self.assertEqual(malformed, 3)
        self.assertEqual(len(events), 5)
        kinds = [e.kind for e in events]
        self.assertEqual(kinds, ["user_message", "assistant_message", "tool_result", "compaction", "custom"])
        assistant = events[1]
        self.assertEqual(len(assistant.tool_calls), 1)
        self.assertEqual(assistant.tokens_actual, 150)
        # custom (metadata) entry must not contribute to token estimate
        self.assertTrue(events[4].meta)
        chars = sum(e.content_chars for e in events if e.kind in ("user_message", "assistant_message", "tool_result"))
        self.assertEqual(estimate_tokens(events), int(math.ceil(chars / 4.0)))
        self.assertNotIn(len(events[4].text), (chars,))

    def test_discovery_groups_active_reset_deleted_and_ignores_non_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            main = u.make_openclaw_session(root, "project-alpha", [u.header("project-alpha"), u.user("Hi", 1)])
            reset = root / "agents" / "main" / "sessions" / "project-alpha.jsonl.reset.2026-11-01"
            reset.write_text('{"type":"session"}\n', encoding="utf-8")
            deleted = root / "agents" / "main" / "sessions" / "old-one.jsonl.deleted.2026-10-01"
            deleted.write_text('{"type":"session"}\n', encoding="utf-8")
            (root / "agents" / "main" / "sessions" / "sessions.json").write_text(
                '{"agent:main:alpha":{"sessionId":"project-alpha","displayName":"Alpha App","updatedAt":1765000000000}}',
                encoding="utf-8",
            )
            refs = discover_sessions(root)
            by_id = {r.session_id: r for r in refs}
            self.assertIn("project-alpha", by_id)
            self.assertIn("old-one", by_id)
            alpha = by_id["project-alpha"]
            self.assertEqual(alpha.path, main)
            self.assertEqual(alpha.source_kind, "jsonl")
            self.assertIn(reset, alpha.siblings)
            self.assertEqual(infer_project(alpha), "alpha-app")
            self.assertIn("old-one", by_id)
            self.assertEqual(by_id["old-one"].source_kind, "jsonl-deleted")
            self.assertNotIn(deleted, alpha.siblings)

    def test_sqlite_store_is_read_only_and_supported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "openclaw"
            records = [
                u.header("sqlite-session-1", ts="2026-12-02T09:00:00Z"),
                u.user("We decided to use PostgreSQL for storage.", 1, ts="2026-12-02T09:00:01Z"),
                u.assistant("I will use PostgreSQL.", 2, ts="2026-12-02T09:00:02Z"),
            ]
            db = u.make_sqlite_store(root, "sqlite-session-1", records)
            before = db.read_bytes()
            refs = discover_sessions(root)
            self.assertEqual(len(refs), 1)
            ref = refs[0]
            self.assertEqual(ref.source_kind, "sqlite")
            self.assertEqual(ref.session_id, "sqlite-session-1")
            data = load_session(ref)
            self.assertEqual(len(data.events), 2)
            result = audit_ref(ref, project="sqliteproj")
            self.assertEqual(result.user_messages, 1)
            self.assertEqual(result.assistant_messages, 1)
            self.assertEqual(db.read_bytes(), before, "SQLite store must never be modified by Molt")

    def test_sqlite_compressed_event_zstd_is_decoded(self):
        try:
            from compression import zstd  # Python 3.14+
        except ImportError:
            try:
                import zstandard  # type: ignore
                zstd = None
            except ImportError:
                self.skipTest("no zstd decoder available on this Python")
                zstd = None
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "openclaw"
            db = root / "agents" / "main" / "agent" / "openclaw-agent.sqlite"
            db.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(db)
            conn.execute(
                "CREATE TABLE transcript_events (session_id TEXT NOT NULL, seq INTEGER NOT NULL, "
                "event_json TEXT, created_at INTEGER NOT NULL, event_zstd BLOB, PRIMARY KEY (session_id, seq))"
            )
            plain = [
                u.header("sqlite-zstd", ts="2026-12-02T09:00:00Z"),
                u.user("Plain event survives.", 1),
            ]
            for i, rec in enumerate(plain, start=1):
                conn.execute("INSERT INTO transcript_events VALUES (?,?,?,?,?)",
                             ("sqlite-zstd", i, json.dumps(rec), 1765000000000 + i, None))
            compressed_obj = u.assistant("Compressed assistant event survives.", 2)
            raw = json.dumps(compressed_obj).encode("utf-8")
            blob = zstd.compress(raw) if zstd is not None else zstandard.ZstdCompressor().compress(raw)
            conn.execute("INSERT INTO transcript_events VALUES (?,?,?,?,?)",
                         ("sqlite-zstd", 3, None, 1765000000003, blob))
            conn.commit()
            conn.close()
            ref = discover_sessions(root)[0]
            data = load_session(ref)
            self.assertEqual(data.malformed_lines, 0)
            self.assertEqual([e.kind for e in data.events], ["user_message", "assistant_message"])
            self.assertIn("Compressed assistant event survives", data.events[1].text)
            exported = export_session_bytes(ref).decode("utf-8")
            self.assertIn("Compressed assistant event survives", exported)

    def test_infer_project_rules(self):
        from molt.transcript import SessionRef

        r1 = SessionRef("abc", "jsonl", meta_hint={"sessionKey": "agent:main:gamehub"})
        self.assertEqual(infer_project(r1), "gamehub")
        r2 = SessionRef("project-my-game", "jsonl", meta_hint={})
        self.assertEqual(infer_project(r2), "my-game")
        r3 = SessionRef("abc", "jsonl", meta_hint={}, path=None)
        self.assertEqual(infer_project(r3, {"cwd": "/home/dev/Invoicely"}), "invoicely")
        cfg = {"projects": {"special": ["abc", "agent:main:xyz"]}}
        self.assertEqual(infer_project(SessionRef("abc", "jsonl"), None, cfg), "special")
        r4 = SessionRef("some-long-random-id-123", "jsonl", path=None)
        self.assertEqual(infer_project(r4, {}), "session-some-long-ra")


if __name__ == "__main__":
    unittest.main()
