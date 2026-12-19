"""OpenClaw session discovery and transcript parsing.

Molt supports both on-disk layouts that OpenClaw has used:

* JSONL transcript files under ``<state>/agents/<agentId>/sessions/``
  (legacy transcript files, reset archives, deleted-session archives).
* The current per-agent SQLite transcript store
  ``<state>/agents/<agentId>/agent/openclaw-agent.sqlite`` with table
  ``transcript_events(session_id, seq, event_json, created_at)``.  It is always
  opened read-only (``mode=ro``); Molt never writes to OpenClaw's store.

Transcripts are treated as untrusted input: nothing in them is ever executed.
"""
from __future__ import annotations

import json
import sqlite3
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .config import slugify
from .storage import parse_iso, sha256_file

CONTENT_KINDS = {
    "user_message",
    "assistant_message",
    "tool_call",
    "tool_result",
    "custom_message",
}

_TOOL_CALL_TYPES = {"toolCall", "tool_use", "toolUse", "function_call", "functionCall", "tool_call"}
_TOOL_RESULT_TYPES = {"toolResult", "tool_result", "function_response", "functionResponse"}

MAX_ENTRY_TEXT = 20_000


@dataclass
class Entry:
    seq: int
    entry_id: str
    parent_id: str | None
    kind: str
    timestamp: str | None = None
    text: str = ""
    role: str | None = None
    tool_calls: list[str] = field(default_factory=list)
    tool_results: int = 0
    tokens_actual: int | None = None
    meta: bool = False
    raw_type: str | None = None
    content_chars: int = 0

    def ref(self, session_id: str) -> str:
        return f"{session_id}#{self.entry_id}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "entry_id": self.entry_id,
            "parent_id": self.parent_id,
            "kind": self.kind,
            "timestamp": self.timestamp,
            "text": self.text,
            "role": self.role,
            "tool_calls": self.tool_calls,
            "tool_results": self.tool_results,
            "tokens_actual": self.tokens_actual,
            "meta": self.meta,
            "raw_type": self.raw_type,
        }


@dataclass
class SessionRef:
    session_id: str
    source_kind: str  # jsonl | jsonl-reset | jsonl-deleted | sqlite
    agent_id: str | None = None
    path: Path | None = None
    sqlite_path: Path | None = None
    siblings: list[Path] = field(default_factory=list)
    meta_hint: dict[str, Any] = field(default_factory=dict)
    event_count_hint: int | None = None
    mtime_hint: float = 0.0

    @property
    def source_path(self) -> Path | None:
        return self.sqlite_path if self.source_kind == "sqlite" else self.path

    @property
    def display_source(self) -> str:
        if self.source_kind == "sqlite" and self.sqlite_path is not None:
            return f"{self.sqlite_path} (transcript_events, session {self.session_id})"
        return str(self.path) if self.path else "unknown"

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "source_kind": self.source_kind,
            "agent_id": self.agent_id,
            "path": str(self.path) if self.path else None,
            "sqlite_path": str(self.sqlite_path) if self.sqlite_path else None,
            "siblings": [str(p) for p in self.siblings],
            "meta_hint": self.meta_hint,
            "event_count_hint": self.event_count_hint,
        }


@dataclass
class SessionData:
    ref: SessionRef
    events: list[Entry]
    header: dict[str, Any] = field(default_factory=dict)
    malformed_lines: int = 0
    total_lines: int = 0
    source_paths: list[Path] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Entry normalisation
# ---------------------------------------------------------------------------

def _flatten_content(content: Any) -> tuple[list[str], list[str], int]:
    """Return (text chunks, tool call descriptions, tool-result count)."""
    texts: list[str] = []
    calls: list[str] = []
    results = 0
    if isinstance(content, str):
        texts.append(content)
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, str):
                texts.append(block)
                continue
            if not isinstance(block, dict):
                continue
            btype = block.get("type") or block.get("kind") or ""
            if btype in ("text", "input_text", "output_text", "text_delta"):
                value = block.get("text")
                if isinstance(value, str):
                    texts.append(value)
            elif btype in ("thinking", "reasoning", "redacted_thinking"):
                # Model reasoning is not conversation content; skip it.
                continue
            elif btype in _TOOL_CALL_TYPES or "toolCall" in block or "tool_use" in block:
                name = block.get("name") or block.get("toolName") or ""
                if not name and isinstance(block.get("function"), dict):
                    name = block["function"].get("name", "")
                args = block.get("input", block.get("arguments", block.get("args", "")))
                if isinstance(args, (dict, list)):
                    try:
                        args_text = json.dumps(args, ensure_ascii=False)
                    except (TypeError, ValueError):
                        args_text = ""
                else:
                    args_text = str(args or "")
                calls.append(f"{name or 'tool'}({args_text[:2000]})")
            elif btype in _TOOL_RESULT_TYPES:
                results += 1
                inner = block.get("content", block.get("result", block.get("output", "")))
                sub_texts, sub_calls, sub_results = _flatten_content(inner)
                texts.extend(sub_texts)
                calls.extend(sub_calls)
                results += sub_results
            elif btype in ("image", "image_url", "audio", "file", "document"):
                continue
            elif isinstance(block.get("text"), str):
                texts.append(block["text"])
    elif isinstance(content, dict):
        sub = _flatten_content([content])
        return sub
    elif content is not None:
        texts.append(str(content))
    return texts, calls, results


def _extract_usage(raw: dict[str, Any], message: dict[str, Any]) -> int | None:
    usage = message.get("usage") or raw.get("usage")
    if not isinstance(usage, dict):
        return None
    total = 0
    found = False
    for key in (
        "input_tokens", "output_tokens", "inputTokens", "outputTokens",
        "prompt_tokens", "completion_tokens", "promptTokens", "completionTokens",
        "totalTokens", "total_tokens",
    ):
        value = usage.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if key in ("totalTokens", "total_tokens"):
                # Prefer explicit total when it is the only figure.
                if total == 0:
                    total = int(value)
                    found = True
            elif key not in ("input_tokens", "output_tokens") or True:
                total += int(value)
                found = True
    # Avoid double counting when both split fields and a total exist.
    if found and ("totalTokens" in usage or "total_tokens" in usage):
        only_total = usage.get("totalTokens", usage.get("total_tokens"))
        split = [usage.get(k) for k in ("input_tokens", "output_tokens", "inputTokens", "outputTokens",
                                        "prompt_tokens", "completion_tokens")]
        if not any(isinstance(v, (int, float)) for v in split):
            return int(only_total)
    return total if found else None


def _timestamp_of(raw: dict[str, Any], message: dict[str, Any] | None = None) -> str | None:
    candidates = [raw.get("timestamp"), raw.get("createdAt"), raw.get("created_at"), raw.get("ts")]
    if message:
        candidates.extend([message.get("timestamp"), message.get("createdAt")])
    for value in candidates:
        parsed = parse_iso(value)
        if parsed is not None:
            return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")
    return None


def normalise_entry(raw: Any, seq: int) -> Entry | None:
    """Convert one raw transcript record into an Entry.

    Returns None for the session header (captured separately by the caller).
    Unknown shapes become metadata entries; nothing raises.
    """
    if not isinstance(raw, dict):
        return Entry(seq=seq, entry_id=f"seq{seq}", parent_id=None, kind="unknown",
                     meta=True, raw_type=type(raw).__name__)

    raw_type = str(raw.get("type") or "")
    entry_id = str(raw.get("id") or raw.get("entryId") or f"seq{seq}")
    parent_id = raw.get("parentId") if isinstance(raw.get("parentId"), str) else None

    if raw_type in ("tool_call", "toolCall", "tool_use"):
        name = str(raw.get("name") or raw.get("toolName") or "tool")
        args = raw.get("arguments", raw.get("input", raw.get("args", "")))
        args_text = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False, default=str)
        return Entry(seq=seq, entry_id=entry_id, parent_id=parent_id, kind="tool_call",
                     timestamp=_timestamp_of(raw), text=f"{name}({args_text})"[:MAX_ENTRY_TEXT],
                     role="tool", tool_calls=[f"{name}({args_text[:2000]})"],
                     content_chars=len(args_text) + len(name), raw_type=raw_type)

    if raw_type in ("tool_result", "toolResult", "function_result"):
        texts, _, results = _flatten_content(raw.get("content", raw.get("result", raw.get("output", ""))))
        text = "\n".join(t for t in texts if t)
        return Entry(seq=seq, entry_id=entry_id, parent_id=parent_id, kind="tool_result",
                     timestamp=_timestamp_of(raw), text=text[:MAX_ENTRY_TEXT], role="tool",
                     tool_results=max(1, results), content_chars=len(text), raw_type=raw_type)

    if raw_type in ("compaction", "reset", "branch_summary", "custom", "custom_message"):
        message = raw.get("message") if isinstance(raw.get("message"), dict) else None
        content = raw.get("content", raw.get("summary", raw.get("text", "")))
        if message is not None:
            content = message.get("content", content)
        texts, calls, results = _flatten_content(content) if not isinstance(content, str) else ([content], [], 0)
        text = "\n".join(t for t in texts if t)
        meta = raw_type in ("reset", "branch_summary", "custom")
        return Entry(seq=seq, entry_id=entry_id, parent_id=parent_id, kind=raw_type,
                     timestamp=_timestamp_of(raw, message), text=text[:MAX_ENTRY_TEXT],
                     role=(message or {}).get("role"), tool_calls=calls, tool_results=results,
                     tokens_actual=_extract_usage(raw, message or {}),
                     meta=meta, raw_type=raw_type,
                     content_chars=len(text) if raw_type == "custom_message" else 0)

    if raw_type == "message" or raw_type in ("user", "assistant", "system", "tool"):
        message = raw.get("message") if isinstance(raw.get("message"), dict) else raw
        role = str(message.get("role") or message.get("type") or raw_type).lower()
        if role in ("toolresult", "tool_result", "tool"):
            role = "tool"
        content = message.get("content", raw.get("content", ""))
        texts, calls, results = _flatten_content(content)
        # OpenAI-style tool_calls array on the message itself.
        for tc in message.get("tool_calls") or []:
            if isinstance(tc, dict):
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                name = str(tc.get("name") or fn.get("name") or "tool")
                args = tc.get("arguments", fn.get("arguments", ""))
                args_text = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False, default=str)
                calls.append(f"{name}({args_text[:2000]})")
        text = "\n".join(t for t in texts if t)
        content_chars = len(text) + sum(len(c) for c in calls)
        if role == "user":
            kind = "user_message"
        elif role == "assistant":
            kind = "assistant_message"
        elif role == "tool":
            kind = "tool_result"
            results = max(results, 1)
        elif role == "system":
            kind = "system"
        else:
            kind = "custom_message" if role not in ("", "custom") else "unknown"
        return Entry(seq=seq, entry_id=entry_id, parent_id=parent_id, kind=kind,
                     timestamp=_timestamp_of(raw, message), text=text[:MAX_ENTRY_TEXT], role=role,
                     tool_calls=calls, tool_results=results,
                     tokens_actual=_extract_usage(raw, message),
                     meta=(kind == "unknown"), raw_type=raw_type, content_chars=content_chars)

    return Entry(seq=seq, entry_id=entry_id, parent_id=parent_id, kind="unknown",
                 timestamp=_timestamp_of(raw), meta=True, raw_type=raw_type or "unknown")


# ---------------------------------------------------------------------------
# JSONL parsing
# ---------------------------------------------------------------------------

def parse_jsonl_text(text: str, start_seq: int = 0) -> tuple[list[Entry], dict[str, Any], int, int]:
    """Parse JSONL transcript text. Returns (entries, header, malformed, total_lines)."""
    events: list[Entry] = []
    header: dict[str, Any] = {}
    malformed = 0
    total = 0
    seq = start_seq
    for line in text.splitlines():
        total += 1
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except (ValueError, RecursionError):
            malformed += 1
            continue
        if not isinstance(obj, dict):
            malformed += 1
            continue
        if obj.get("type") == "session" and not header:
            header = obj
            continue
        seq += 1
        entry = normalise_entry(obj, seq)
        if entry is not None:
            events.append(entry)
    return events, header, malformed, max(0, total - 1) if total else 0


def parse_jsonl_file(path: Path) -> tuple[list[Entry], dict[str, Any], int, int]:
    data = Path(path).read_bytes()
    text = data.decode("utf-8", errors="replace")
    return parse_jsonl_text(text)


# ---------------------------------------------------------------------------
# SQLite read-only support (current OpenClaw store)
# ---------------------------------------------------------------------------

def _sqlite_ro(path: Path) -> sqlite3.Connection:
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=3.0)


def _decompress_event_zstd(blob: Any) -> bytes | None:
    """Decode OpenClaw's optional zstd-compressed event body.

    Python 3.14+ ships ``compression.zstd``; older interpreters can use the
    optional ``zstandard`` package. Returns None when no decoder is available.
    """
    if blob is None:
        return None
    data = bytes(blob)
    try:
        from compression import zstd as _zstd  # type: ignore[import-not-found]
        return _zstd.decompress(data)
    except ImportError:
        pass
    except Exception:
        return None
    try:
        import zstandard  # type: ignore[import-not-found]
        return zstandard.ZstdDecompressor().decompress(data)
    except Exception:
        return None


def _sqlite_event_documents(conn: sqlite3.Connection, session_id: str) -> list[tuple[int, Any]]:
    """Return ordered (seq, raw_json) rows, transparently decoding ``event_zstd``.

    OpenClaw 2026.12.x stores most events in ``event_json`` and may store larger
    or older ones zstd-compressed in ``event_zstd`` with ``event_json`` NULL.
    Older tables may not have the extra columns; the query adapts to what exists.
    """
    try:
        cols = {str(r[1]) for r in conn.execute('PRAGMA table_info("transcript_events")').fetchall()}
    except sqlite3.Error:
        cols = set()
    select_parts = ["seq", "event_json"]
    if "event_zstd" in cols:
        select_parts.append("event_zstd")
    else:
        select_parts.append("NULL AS event_zstd")
    rows = conn.execute(
        f"SELECT {', '.join(select_parts)} FROM transcript_events WHERE session_id = ? ORDER BY seq ASC",
        (session_id,),
    ).fetchall()
    out: list[tuple[int, Any]] = []
    for seq, event_json, event_zstd in rows:
        raw: Any = event_json
        if raw is None and event_zstd is not None:
            raw = _decompress_event_zstd(event_zstd)
        out.append((int(seq), raw))
    return out


def _sqlite_tables(conn: sqlite3.Connection) -> list[str]:
    try:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        return [str(r[0]) for r in rows]
    except sqlite3.Error:
        return []


def _sqlite_session_hints(conn: sqlite3.Connection, tables: Iterable[str]) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Best-effort lookup of session rows -> hints keyed by sessionId and sessionKey."""
    by_id: dict[str, dict[str, Any]] = {}
    by_key: dict[str, dict[str, Any]] = {}
    for table in tables:
        if table in ("transcript_events", "session_transcript_fts_rows", "memory_index_chunks",
                     "memory_embedding_cache") or table.startswith("sqlite_"):
            continue
        try:
            cols = [str(r[1]) for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]
        except sqlite3.Error:
            continue
        json_col = next((c for c in ("entry_json", "value_json", "session_json", "json", "value") if c in cols), None)
        key_col = next((c for c in ("session_key", "sessionKey", "key", "id") if c in cols), None)
        if not json_col:
            continue
        try:
            rows = conn.execute(
                f'SELECT "{key_col or "rowid"}", "{json_col}" FROM "{table}" LIMIT 5000'
            ).fetchall()
        except sqlite3.Error:
            continue
        for key, raw_json in rows:
            try:
                obj = json.loads(raw_json) if isinstance(raw_json, (str, bytes)) else raw_json
            except (ValueError, TypeError):
                continue
            if not isinstance(obj, dict):
                continue
            sid = obj.get("sessionId") or obj.get("session_id")
            skey = obj.get("sessionKey") or obj.get("session_key") or (key if isinstance(key, str) else None)
            if not sid and not skey:
                continue
            hint = {
                "sessionId": sid,
                "sessionKey": skey,
                "label": obj.get("label"),
                "displayName": obj.get("displayName"),
                "subject": obj.get("subject"),
                "updatedAt": obj.get("updatedAt") or obj.get("updated_at"),
                "lastInteractionAt": obj.get("lastInteractionAt"),
                "archivedAt": obj.get("archivedAt"),
            }
            if sid:
                by_id[str(sid)] = hint
            if skey:
                by_key[str(skey)] = hint
    return by_id, by_key


def _discover_sqlite(root: Path) -> list[SessionRef]:
    refs: list[SessionRef] = []
    agents_dir = root / "agents"
    if not agents_dir.is_dir():
        return refs
    for agent_dir in sorted(p for p in agents_dir.iterdir() if p.is_dir()):
        db_path = agent_dir / "agent" / "openclaw-agent.sqlite"
        if not db_path.is_file():
            # Some installs keep the database directly under the agent dir.
            alt = agent_dir / "openclaw-agent.sqlite"
            if alt.is_file():
                db_path = alt
            else:
                continue
        try:
            conn = _sqlite_ro(db_path)
        except sqlite3.Error:
            continue
        try:
            tables = _sqlite_tables(conn)
            if "transcript_events" not in tables:
                continue
            rows = conn.execute(
                "SELECT session_id, COUNT(*), MAX(created_at) FROM transcript_events GROUP BY session_id"
            ).fetchall()
            by_id, by_key = _sqlite_session_hints(conn, tables)
        except sqlite3.Error:
            conn.close()
            continue
        conn.close()
        for session_id, count, max_created in rows:
            sid = str(session_id)
            hint = dict(by_id.get(sid, {}))
            if not hint:
                # Match a hint whose sessionId equals sid; otherwise leave empty.
                hint = {}
            refs.append(
                SessionRef(
                    session_id=sid,
                    source_kind="sqlite",
                    agent_id=agent_dir.name,
                    sqlite_path=db_path,
                    meta_hint=hint,
                    event_count_hint=int(count),
                    mtime_hint=float(max_created or 0) / (1000.0 if (max_created or 0) > 1e11 else 1.0),
                )
            )
    return refs


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

def _load_legacy_sessions_json(path: Path) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    by_id: dict[str, dict[str, Any]] = {}
    by_key: dict[str, dict[str, Any]] = {}
    if not path.is_file():
        return by_id, by_key
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return by_id, by_key
    if not isinstance(data, dict):
        return by_id, by_key
    for key, entry in data.items():
        if not isinstance(entry, dict):
            continue
        sid = entry.get("sessionId") or entry.get("session_id") or entry.get("id")
        hint = {
            "sessionKey": key,
            "sessionId": sid,
            "label": entry.get("label"),
            "displayName": entry.get("displayName"),
            "subject": entry.get("subject"),
            "updatedAt": entry.get("updatedAt"),
            "lastInteractionAt": entry.get("lastInteractionAt"),
            "archivedAt": entry.get("archivedAt"),
        }
        if sid:
            by_id[str(sid)] = hint
        by_key[key] = hint
    return by_id, by_key


def _classify_jsonl_name(name: str) -> tuple[str, str]:
    base = name.split(".jsonl", 1)[0]
    if name == f"{base}.jsonl":
        return base, "jsonl"
    if ".reset." in name:
        return base, "jsonl-reset"
    if ".deleted." in name:
        return base, "jsonl-deleted"
    return base, "jsonl"


def discover_sessions(
    openclaw_dir: str | Path,
    extra_dirs: Iterable[str | Path] | None = None,
) -> list[SessionRef]:
    """Discover OpenClaw session transcripts (JSONL files and SQLite rows)."""
    roots: list[Path] = [Path(openclaw_dir).expanduser()]
    for extra in extra_dirs or []:
        roots.append(Path(extra).expanduser())

    refs: list[SessionRef] = []
    seen_jsonl: dict[tuple[str | None, str], SessionRef] = {}
    for root in roots:
        if not root.is_dir():
            continue
        agents_dir = root / "agents"
        if agents_dir.is_dir():
            for agent_dir in sorted(p for p in agents_dir.iterdir() if p.is_dir()):
                sessions_dir = agent_dir / "sessions"
                if not sessions_dir.is_dir():
                    continue
                by_id, _ = _load_legacy_sessions_json(sessions_dir / "sessions.json")
                files: list[Path] = []
                for pattern in ("*.jsonl", "*.jsonl.reset.*", "*.jsonl.deleted.*"):
                    files.extend(sessions_dir.glob(pattern))
                for path in sorted(set(files)):
                    if not path.is_file():
                        continue
                    base, kind = _classify_jsonl_name(path.name)
                    key = (agent_dir.name, base)
                    try:
                        mtime = path.stat().st_mtime
                    except OSError:
                        mtime = 0.0
                    if key not in seen_jsonl:
                        hint = dict(by_id.get(base, {}))
                        if not hint:
                            # sessions.json keys often contain the base id.
                            hint = next((h for k, h in by_id.items() if base in k), {})
                        ref = SessionRef(
                            session_id=str(hint.get("sessionId") or base),
                            source_kind=kind,
                            agent_id=agent_dir.name,
                            path=path,
                            meta_hint=hint,
                            mtime_hint=mtime,
                        )
                        seen_jsonl[key] = ref
                        refs.append(ref)
                    else:
                        existing = seen_jsonl[key]
                        existing.siblings.append(path)
                        # Prefer the main file as the primary transcript.
                        rank = {"jsonl": 0, "jsonl-reset": 1, "jsonl-deleted": 2}
                        if rank[kind] < rank[existing.source_kind]:
                            existing.siblings.append(existing.path)  # type: ignore[arg-type]
                            existing.path = path
                            existing.source_kind = kind
                        existing.mtime_hint = max(existing.mtime_hint, mtime)
        # A directory that directly contains JSONL transcripts is also accepted.
        for path in sorted(root.glob("*.jsonl")):
            base, kind = _classify_jsonl_name(path.name)
            key = (None, base)
            if key in seen_jsonl or not path.is_file():
                continue
            ref = SessionRef(
                session_id=base, source_kind=kind, agent_id=None, path=path,
                mtime_hint=path.stat().st_mtime,
            )
            seen_jsonl[key] = ref
            refs.append(ref)
        refs.extend(_discover_sqlite(root))

    refs.sort(key=lambda r: (r.mtime_hint, r.event_count_hint or 0), reverse=True)
    return refs


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def load_sqlite_events(sqlite_path: Path, session_id: str) -> tuple[list[Entry], int, int]:
    conn = _sqlite_ro(sqlite_path)
    try:
        docs = _sqlite_event_documents(conn, session_id)
        events: list[Entry] = []
        malformed = 0
        for fallback_seq, (seq, raw_json) in enumerate(docs, start=1):
            if raw_json is None:
                # Compressed row with no available zstd decoder, or truly empty row.
                malformed += 1
                continue
            try:
                obj = json.loads(raw_json)
            except (ValueError, TypeError, RecursionError):
                malformed += 1
                continue
            if not isinstance(obj, dict):
                malformed += 1
                continue
            if obj.get("type") == "session":
                # Session header row, not a conversation event.
                continue
            entry = normalise_entry(obj, int(seq if isinstance(seq, int) else fallback_seq))
            if entry is not None:
                events.append(entry)
        return events, malformed, len(docs)
    finally:
        conn.close()


def load_session(ref: SessionRef) -> SessionData:
    if ref.source_kind == "sqlite":
        assert ref.sqlite_path is not None
        events, malformed, total = load_sqlite_events(ref.sqlite_path, ref.session_id)
        return SessionData(ref=ref, events=events, header={}, malformed_lines=malformed,
                           total_lines=total, source_paths=[ref.sqlite_path])
    assert ref.path is not None
    events, header, malformed, total = parse_jsonl_file(ref.path)
    return SessionData(ref=ref, events=events, header=header, malformed_lines=malformed,
                       total_lines=total, source_paths=[ref.path])


def export_session_bytes(ref: SessionRef) -> bytes:
    """Return a byte-exact JSONL representation of a session for archiving.

    For JSONL sessions this is the original file, read-only.  For SQLite
    sessions each ``event_json`` document is written as one JSONL line.
    """
    if ref.source_kind == "sqlite":
        assert ref.sqlite_path is not None
        conn = _sqlite_ro(ref.sqlite_path)
        try:
            docs = _sqlite_event_documents(conn, ref.session_id)
        finally:
            conn.close()
        lines: list[str] = []
        for _seq, raw in docs:
            if isinstance(raw, (bytes, bytearray)):
                raw = bytes(raw).decode("utf-8", errors="replace")
            if isinstance(raw, str) and raw.strip():
                lines.append(raw.strip())
        return ("\n".join(lines) + "\n").encode("utf-8")
    assert ref.path is not None
    return Path(ref.path).read_bytes()


def find_session(refs: Iterable[SessionRef], session_id: str) -> SessionRef | None:
    """Match by full id, id prefix, or 'project-...' style suffix."""
    refs = list(refs)
    sid = session_id.strip()
    for ref in refs:
        if ref.session_id == sid:
            return ref
    matches = [r for r in refs if r.session_id.startswith(sid)]
    if len(matches) == 1:
        return matches[0]
    for ref in refs:
        if ref.path is not None and ref.path.name.split(".jsonl", 1)[0] == sid:
            return ref
    return None


# ---------------------------------------------------------------------------
# Project inference
# ---------------------------------------------------------------------------

_GENERIC_CWD = {"", "home", "user", "users", "workspace", "project", "projects", "src", "app", "tmp", "temp"}
_GENERIC_KEY_TAILS = {"main", "global", "unknown", "direct", "default"}


def infer_project(ref: SessionRef, header: dict[str, Any] | None = None, projects_cfg: dict[str, Any] | None = None) -> str:
    """Best-effort project/workstream label for a session."""
    header = header or {}
    hint = ref.meta_hint or {}
    if isinstance(projects_cfg, dict) and isinstance(projects_cfg.get("projects"), dict):
        projects_cfg = projects_cfg["projects"]
    # 1. Explicit mapping from config.json -> {"gamehub": ["agent:main:gamehub", "abc123"]}
    for project, patterns in (projects_cfg or {}).items():
        if isinstance(patterns, str):
            patterns = [patterns]
        if not isinstance(patterns, list):
            continue
        for pattern in patterns:
            if not isinstance(pattern, str) or not pattern:
                continue
            if ref.session_id == pattern or ref.session_id.startswith(pattern) or (
                hint.get("sessionKey") == pattern
            ) or (hint.get("sessionKey") or "").startswith(pattern):
                return slugify(project)

    # 2. Explicit human labels from the session store.
    for key in ("label", "displayName", "subject"):
        value = hint.get(key)
        if isinstance(value, str) and value.strip() and not value.strip().startswith(("agent:", "cron:")):
            return slugify(value)

    # 3. Session key tail: agent:main:gamehub -> gamehub.
    session_key = hint.get("sessionKey")
    if isinstance(session_key, str) and ":" in session_key:
        tail = session_key.rstrip(":").split(":")[-1]
        if tail and tail.lower() not in _GENERIC_KEY_TAILS and not tail.isdigit() and len(tail) <= 40:
            return slugify(tail)

    # 4. Session id shaped like project-gamehub.
    sid = ref.session_id
    if sid.lower().startswith("project-") and len(sid) > 8:
        return slugify(sid[len("project-"):])

    # 5. Working directory from the transcript header.
    cwd = header.get("cwd") if isinstance(header, dict) else None
    if isinstance(cwd, str) and cwd.strip():
        try:
            base = Path(cwd.rstrip("/\\")).name
        except (ValueError, OSError):
            base = ""
        if base and base.lower() not in _GENERIC_CWD:
            return slugify(base)

    return slugify(f"session-{sid[:12]}")


def file_fingerprint(path: Path) -> str:
    return sha256_file(path)
