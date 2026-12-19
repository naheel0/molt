"""Session auditing and deterministic extraction of actionable information."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Paths, slugify
from .scars import detect_corrections
from .storage import human_int, parse_iso, utc_now
from .transcript import CONTENT_KINDS, Entry, SessionData, SessionRef, infer_project, load_session

# ---------------------------------------------------------------------------
# Patterns
# ---------------------------------------------------------------------------

_OPEN_TASK_RE = re.compile(
    r"^(?:[-*+]\s*)?(?:\[\s?\]|TODO\b|TASK\b|NEXT(?:\s+STEP)?\b|ACTION(?:\s+ITEM)?\b|PENDING\b|"
    r"REMEMBER\s+TO\b|DON'?T\s+FORGET\s+TO\b|NEED\s+TO\b|WE\s+SHOULD\b|I\s+NEED\s+TO\b|"
    r"FOLLOW[- ]?UP\b|STILL\s+(?:NEED|HAVE)\s+TO\b|OPEN\s*:)\s*[:\-]?\s*(.+)$",
    re.I,
)
_DONE_TASK_RE = re.compile(
    r"^(?:[-*+]\s*)?(?:\[[xX]\]|DONE\b|COMPLETED\b|FINISHED\b|FIXED\b|SHIPPED\b|MERGED\b|RESOLVED\b|CLOSED\b)"
    r"\s*[:\-]?\s*(.+)$",
    re.I,
)
_DONE_PHRASE_RE = re.compile(
    r"\b(?:is\s+done|has\s+been\s+(?:fixed|completed|shipped|merged|resolved)|is\s+now\s+(?:fixed|done|working)|"
    r"successfully\s+(?:shipped|merged|deployed|completed))\b", re.I)

_DECISION_RE = re.compile(
    r"\b(?:we(?:'ve|\s+have)?\s+decided|decided\s+to|we(?:'ll|\s+will)\s+use|let'?s\s+use|going\s+with|"
    r"we\s+chose|chose\s+to|choose|switched\s+to|migrat(?:e|ed|ing)\s+to|must\s+use|we(?:'re|\s+are)\s+using|"
    r"we(?:'ll|\s+will)\s+standardize\s+on|the\s+standard\s+is|architecture\s*:|decision\s*:|requirement\s*:)", re.I)

_CONSTRAINT_RE = re.compile(
    r"\b(?:must\s+(?:not\s+)?|never\b|always\b|don'?t\b|do\s+not\b|only\b|required?\b|requirement\b|constraint\b|"
    r"has\s+to\b|have\s+to\b|should\s+not\b|shouldn'?t\b|cannot\b|can'?t\b)\b", re.I)

_ISSUE_RE = re.compile(
    r"\b(?:bug\b|bugs\b|broken\b|fails?\b|failing\b|failed\b|error\b|errors\b|crash(?:es|ed)?\b|issue\b|issues\b|"
    r"problem\b|blocked\b|flaky\b|doesn'?t\s+work|not\s+working|regression\b|leak(?:s|ing)?\b|timeout\b|exception\b)\b",
    re.I)

_URL_RE = re.compile(r"https?://[^\s<>()\"'`]+")
_PATH_RE = re.compile(r"(?:^|[\s(\"'`])((?:[A-Za-z]:\\|/|\./|\.\./)?[\w.\-]+(?:[\\/][\w.\-]+)+\.[A-Za-z0-9]{1,8})")
_FILE_RE = re.compile(r"\b[\w\-]+\.(?:py|ts|tsx|js|jsx|json|md|sql|yml|yaml|toml|css|html|sh|ps1|env)\b")

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'`(\[])|\n+")


def sentences(text: str) -> list[str]:
    out: list[str] = []
    for part in _SENTENCE_SPLIT.split(text or ""):
        s = re.sub(r"\s+", " ", part).strip(" \t-*")
        if s:
            out.append(s)
    return out


def make_ref(session_id: str, entry: Entry) -> str:
    return f"{session_id}#{entry.entry_id}"


def _add_unique(items: list[dict[str, Any]], seen: set[str], text: str, ref: str, ts: str | None, limit: int = 40) -> None:
    text = re.sub(r"\s+", " ", (text or "")).strip()
    if not text or len(text) < 8:
        return
    key = text.lower().rstrip(" .!?")
    if key in seen:
        return
    seen.add(key)
    if len(items) < limit:
        items.append({"text": text[:240], "ref": ref, "ts": ts})


def estimate_tokens(entries: list[Entry]) -> int:
    """Rough token estimate: ~4 characters per token over conversation content only."""
    chars = 0
    for entry in entries:
        if entry.kind in CONTENT_KINDS and not entry.meta:
            chars += entry.content_chars or len(entry.text)
    return int(math.ceil(chars / 4.0))


@dataclass
class AuditResult:
    session_id: str
    project: str
    name: str
    source_kind: str
    source_path: str
    agent_id: str | None = None
    created_at: str | None = None
    last_activity: str | None = None
    age_days: int | None = None
    events: int = 0
    user_messages: int = 0
    assistant_messages: int = 0
    tool_calls: int = 0
    tool_results: int = 0
    compaction_events: int = 0
    estimated_tokens: int = 0
    actual_tokens: int | None = None
    malformed_lines: int = 0
    size_bytes: int = 0
    open_tasks: list[dict[str, Any]] = field(default_factory=list)
    completed_tasks: list[dict[str, Any]] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    constraints: list[dict[str, Any]] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)
    references: list[dict[str, Any]] = field(default_factory=list)
    corrections: list[dict[str, Any]] = field(default_factory=list)
    header: dict[str, Any] = field(default_factory=dict)
    entries: list[Entry] = field(default_factory=list, repr=False)

    @property
    def recommendation(self) -> str:
        if (
            self.events >= 500
            or self.estimated_tokens >= 50_000
            or len(self.corrections) >= 3
            or len(self.open_tasks) >= 6
        ):
            return "MOLT THIS SESSION"
        if self.events >= 150 or self.estimated_tokens >= 15_000:
            return "CONSIDER MOLTING SOON"
        return "HEALTHY - NO MOLT NEEDED YET"

    def to_dict(self, include_entries: bool = False) -> dict[str, Any]:
        data = {
            "session_id": self.session_id,
            "name": self.name,
            "project": self.project,
            "source_kind": self.source_kind,
            "source_path": self.source_path,
            "agent_id": self.agent_id,
            "created_at": self.created_at,
            "last_activity": self.last_activity,
            "age_days": self.age_days,
            "events": self.events,
            "user_messages": self.user_messages,
            "assistant_messages": self.assistant_messages,
            "tool_calls": self.tool_calls,
            "tool_results": self.tool_results,
            "compaction_events": self.compaction_events,
            "estimated_tokens": self.estimated_tokens,
            "estimated_tokens_label": "estimated (~4 chars/token, conversation content only)",
            "actual_tokens": self.actual_tokens,
            "malformed_lines": self.malformed_lines,
            "size_bytes": self.size_bytes,
            "open_tasks": self.open_tasks,
            "completed_tasks": self.completed_tasks,
            "decisions": self.decisions,
            "constraints": self.constraints,
            "issues": self.issues,
            "references": self.references,
            "corrections_detected": len(self.corrections),
            "recommendation": self.recommendation,
        }
        if include_entries:
            data["entries"] = [e.to_dict() for e in self.entries]
        return data


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def analyse_session(
    data: SessionData,
    project: str | None = None,
    now: datetime | None = None,
    max_items: int = 40,
) -> AuditResult:
    """Compute all audit metrics and extracted items for loaded session data."""
    ref = data.ref
    now = now or utc_now()
    proj = slugify(project) if project else infer_project(ref, data.header)
    name = (
        (ref.meta_hint or {}).get("label")
        or (ref.meta_hint or {}).get("displayName")
        or (ref.meta_hint or {}).get("sessionKey")
        or ref.session_id
    )

    result = AuditResult(
        session_id=ref.session_id,
        project=proj,
        name=str(name),
        source_kind=ref.source_kind,
        source_path=ref.display_source,
        agent_id=ref.agent_id,
        malformed_lines=data.malformed_lines,
        header=dict(data.header or {}),
        entries=data.events,
    )

    src_path = ref.source_path
    if src_path is not None:
        try:
            result.size_bytes = int(Path(src_path).stat().st_size)
        except OSError:
            result.size_bytes = 0

    timestamps: list[datetime] = []
    header_ts = parse_iso((data.header or {}).get("timestamp"))
    if header_ts:
        timestamps.append(header_ts)

    seen_open: set[str] = set()
    seen_done: set[str] = set()
    seen_dec: set[str] = set()
    seen_con: set[str] = set()
    seen_iss: set[str] = set()
    seen_ref: set[str] = set()

    for entry in data.events:
        ts = parse_iso(entry.timestamp)
        if ts:
            timestamps.append(ts)
        result.events += 1
        if entry.kind == "user_message":
            result.user_messages += 1
        elif entry.kind == "assistant_message":
            result.assistant_messages += 1
        elif entry.kind == "tool_call":
            result.tool_calls += max(1, len(entry.tool_calls))
        elif entry.kind == "tool_result":
            result.tool_results += max(1, entry.tool_results)
        elif entry.kind == "compaction":
            result.compaction_events += 1
        result.tool_calls += len(entry.tool_calls) if entry.kind not in ("tool_call",) else 0
        result.tool_results += entry.tool_results if entry.kind not in ("tool_result",) else 0
        if entry.tokens_actual is not None:
            result.actual_tokens = (result.actual_tokens or 0) + int(entry.tokens_actual)

        text = entry.text or ""
        if not text:
            continue
        ref_str = make_ref(ref.session_id, entry)
        is_user = entry.kind == "user_message"
        is_assistant = entry.kind == "assistant_message"
        is_tool = entry.kind in ("tool_result", "tool_call")

        # References are collected from all conversation entries.
        for match in _URL_RE.findall(text):
            _add_unique(result.references, seen_ref, match.rstrip(".,;:)"), ref_str, entry.timestamp, max_items)
        for match in _PATH_RE.findall(text):
            _add_unique(result.references, seen_ref, match, ref_str, entry.timestamp, max_items)
        for match in _FILE_RE.findall(text):
            _add_unique(result.references, seen_ref, match, ref_str, entry.timestamp, max_items)

        if is_user or is_assistant:
            for sentence in sentences(text):
                if len(sentence) < 8:
                    continue
                m_done = _DONE_TASK_RE.match(sentence)
                if m_done:
                    _add_unique(result.completed_tasks, seen_done, m_done.group(1), ref_str, entry.timestamp, max_items)
                    continue
                m_open = _OPEN_TASK_RE.match(sentence)
                if m_open:
                    _add_unique(result.open_tasks, seen_open, m_open.group(1), ref_str, entry.timestamp, max_items)
                    continue
                if _DONE_PHRASE_RE.search(sentence):
                    _add_unique(result.completed_tasks, seen_done, sentence, ref_str, entry.timestamp, max_items)
                    continue
                if _DECISION_RE.search(sentence):
                    _add_unique(result.decisions, seen_dec, sentence, ref_str, entry.timestamp, max_items)
                    continue
                if (is_user or is_assistant) and _CONSTRAINT_RE.search(sentence):
                    _add_unique(result.constraints, seen_con, sentence, ref_str, entry.timestamp, max_items)
                    continue
                if _ISSUE_RE.search(sentence) and not re.search(r"\bno\s+issues?\b", sentence, re.I):
                    _add_unique(result.issues, seen_iss, sentence, ref_str, entry.timestamp, max_items)
        elif is_tool:
            # Tool output is noisy; only keep the first issue-like line per tool result.
            for sentence in sentences(text)[:4]:
                if _ISSUE_RE.search(sentence) and len(sentence) <= 220:
                    _add_unique(result.issues, seen_iss, sentence, ref_str, entry.timestamp, max_items)
                    break

    result.estimated_tokens = estimate_tokens(data.events)
    result.corrections = detect_corrections(data.events, ref.session_id, proj)
    if timestamps:
        created = min(timestamps)
        last = max(timestamps)
        result.created_at = _iso(created)
        result.last_activity = _iso(last)
        result.age_days = max(0, (now - created).days)
    return result


def audit_ref(ref: SessionRef, project: str | None = None, now: datetime | None = None) -> AuditResult:
    return analyse_session(load_session(ref), project=project, now=now)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def format_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def describe_when(iso_value: str | None, now: datetime | None = None) -> str:
    dt = parse_iso(iso_value)
    if not dt:
        return "Unknown"
    now = now or utc_now()
    days = (now.date() - dt.date()).days
    if days <= 0:
        return "Today"
    if days == 1:
        return "Yesterday"
    return f"{days} days ago ({dt.strftime('%Y-%m-%d')})"


def render_audit(result: AuditResult, now: datetime | None = None) -> str:
    age = "Unknown" if result.age_days is None else f"{result.age_days} day{'s' if result.age_days != 1 else ''}"
    lines = [
        "MOLT AUDIT",
        "",
        f"Session: {result.session_id}",
        f"Project: {result.project}",
        f"Source: {result.source_path}",
        f"Events: {human_int(result.events)}",
        f"Estimated Tokens: {format_tokens(result.estimated_tokens)} (estimated)",
    ]
    if result.actual_tokens is not None:
        lines.append(f"Provider-Reported Tokens: {format_tokens(result.actual_tokens)} (actual usage)")
    lines.extend([
        f"Age: {age}",
        f"Last Activity: {describe_when(result.last_activity, now)}",
        f"Estimated Disk Size: {result.size_bytes / 1024:.1f} KB",
        "",
        f"User Messages: {human_int(result.user_messages)}",
        f"Assistant Messages: {human_int(result.assistant_messages)}",
        f"Tool Calls: {human_int(result.tool_calls)}",
        f"Tool Results: {human_int(result.tool_results)}",
        f"Compaction Events: {human_int(result.compaction_events)}",
        "",
        f"Open Tasks: {len(result.open_tasks)}",
        f"Completed Tasks: {len(result.completed_tasks)}",
        f"Important Decisions: {len(result.decisions)}",
        f"Constraints: {len(result.constraints)}",
        f"Known Issues: {len(result.issues)}",
        f"Corrections Detected: {len(result.corrections)}",
    ])
    if result.malformed_lines:
        lines.append(f"Malformed Lines Skipped: {result.malformed_lines}")
    lines.extend(["", f"Recommendation: {result.recommendation}"])
    return "\n".join(lines)


def render_audit_list(results: list[AuditResult]) -> str:
    if not results:
        return "No OpenClaw sessions found. Use --openclaw-dir or set openclaw_dir in config.json."
    lines = [
        "MOLT AUDIT - ALL SESSIONS",
        "",
        f"{'SESSION':<34} {'PROJECT':<16} {'EVENTS':>8} {'EST TOKENS':>11} {'AGE':>6} {'TASKS':>6} {'CORR':>5}  RECOMMENDATION",
        "-" * 116,
    ]
    for r in results:
        age = "-" if r.age_days is None else f"{r.age_days}d"
        lines.append(
            f"{r.session_id[:34]:<34} {r.project[:16]:<16} {human_int(r.events):>8} "
            f"{format_tokens(r.estimated_tokens):>11} {age:>6} {len(r.open_tasks):>6} {len(r.corrections):>5}  {r.recommendation}"
        )
    return "\n".join(lines)


def save_audit_report(paths: Paths, result: AuditResult) -> Path:
    paths.ensure()
    base = slugify(f"{result.project}-{result.session_id}")
    json_path = paths.audit_dir / f"{base}.json"
    md_path = paths.audit_dir / f"{base}.md"
    from .storage import atomic_write_json, atomic_write_text

    atomic_write_json(json_path, result.to_dict(include_entries=True))
    atomic_write_text(md_path, render_audit(result) + "\n")
    return json_path


def audit_all(refs: list[SessionRef], project: str | None = None, now: datetime | None = None) -> list[AuditResult]:
    return [audit_ref(ref, project=project, now=now) for ref in refs]
