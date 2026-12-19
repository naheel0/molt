"""Shared helpers for the unittest suite (stdlib only)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def write_jsonl(path: Path, records: list[dict] | list[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for rec in records:
        lines.append(rec if isinstance(rec, str) else json.dumps(rec, ensure_ascii=False))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def header(session_id: str = "project-demo", cwd: str = "/home/dev/demo", ts: str = "2026-12-01T10:00:00Z") -> dict:
    return {"type": "session", "id": session_id, "cwd": cwd, "timestamp": ts}


def user(text: str, idx: int, ts: str = "2026-12-01T10:00:01Z") -> dict:
    return {"type": "message", "id": f"e{idx:04d}", "parentId": "root", "timestamp": ts,
            "message": {"role": "user", "content": [{"type": "text", "text": text}]}}


def assistant(text: str, idx: int, ts: str = "2026-12-01T10:00:02Z", tool: str | None = None) -> dict:
    content: list[dict] = [{"type": "text", "text": text}]
    if tool:
        content.append({"type": "toolCall", "name": tool, "arguments": {"path": "src/app.py"}})
    return {"type": "message", "id": f"e{idx:04d}", "parentId": "root", "timestamp": ts,
            "message": {"role": "assistant", "content": content}}


def tool_result(text: str, idx: int, ts: str = "2026-12-01T10:00:03Z") -> dict:
    return {"type": "message", "id": f"e{idx:04d}", "parentId": "root", "timestamp": ts,
            "message": {"role": "toolResult", "toolName": "read_file",
                        "content": [{"type": "text", "text": text}]}}


def compaction(idx: int, ts: str = "2026-12-01T10:00:04Z") -> dict:
    return {"type": "compaction", "id": f"e{idx:04d}", "parentId": "root", "timestamp": ts,
            "summary": "Checkpoint summary of earlier work."}


def make_openclaw_session(root: Path, session_id: str, records: list[dict] | list[str],
                          agent: str = "main") -> Path:
    path = root / "agents" / agent / "sessions" / f"{session_id}.jsonl"
    write_jsonl(path, records)
    return path


def make_sqlite_store(root: Path, session_id: str, records: list[dict], agent: str = "main") -> Path:
    import sqlite3

    db = root / "agents" / agent / "agent" / "openclaw-agent.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS transcript_events ("
        "session_id TEXT NOT NULL, seq INTEGER NOT NULL, event_json TEXT NOT NULL, "
        "created_at INTEGER NOT NULL, PRIMARY KEY (session_id, seq))"
    )
    for i, rec in enumerate(records, start=1):
        conn.execute(
            "INSERT OR REPLACE INTO transcript_events(session_id, seq, event_json, created_at) VALUES (?,?,?,?)",
            (session_id, i, json.dumps(rec), 1765000000000 + i),
        )
    conn.commit()
    conn.close()
    return db
