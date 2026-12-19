"""HANDOFF.md generation and project memory files.

The deterministic extractive generator is always available and needs no model.
An optional LLM refinement is used only when explicitly configured.
"""
from __future__ import annotations

import math
import re
from typing import Any

from .archive import load_project_metadata, save_project_metadata
from .audit import AuditResult
from .config import Paths, slugify
from .llm import llm_enabled, llm_settings, refine_handoff
from .redact import redact
from .scars import active_scars_for_project
from .storage import atomic_write_text, sha256_bytes, utc_now_iso
from .transcript import Entry

TECH_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("PostgreSQL", re.compile(r"\bpostgres(?:ql)?\b", re.I)),
    ("SQL Server", re.compile(r"\bsql\s*server\b|\bmssql\b", re.I)),
    ("SQLite", re.compile(r"\bsqlite\b", re.I)),
    ("MySQL/MariaDB", re.compile(r"\b(?:mysql|mariadb)\b", re.I)),
    ("MongoDB", re.compile(r"\b(?:mongodb|mongo)\b", re.I)),
    ("Redis", re.compile(r"\bredis\b", re.I)),
    ("Python", re.compile(r"\bpython\b", re.I)),
    ("TypeScript", re.compile(r"\btypescript\b", re.I)),
    ("JavaScript", re.compile(r"\bjavascript\b", re.I)),
    ("Node.js", re.compile(r"\bnode(?:\.js|js)?\b", re.I)),
    ("React", re.compile(r"\breact\b", re.I)),
    ("Next.js", re.compile(r"\bnext\.?js\b", re.I)),
    ("FastAPI", re.compile(r"\bfastapi\b", re.I)),
    ("Django", re.compile(r"\bdjango\b", re.I)),
    ("Flask", re.compile(r"\bflask\b", re.I)),
    ("Docker", re.compile(r"\bdocker\b", re.I)),
    ("Kubernetes", re.compile(r"\bkubernetes|k8s\b", re.I)),
    ("Prisma", re.compile(r"\bprisma\b", re.I)),
    ("Tailwind CSS", re.compile(r"\btailwind\b", re.I)),
    ("GraphQL", re.compile(r"\bgraphql\b", re.I)),
    ("REST API", re.compile(r"\brest(?:ful)?\s*api\b", re.I)),
    ("GitHub Actions", re.compile(r"\bgithub\s+actions\b", re.I)),
    ("Ollama", re.compile(r"\bollama\b", re.I)),
]

_ARCHITECTURE_DECISION_RE = re.compile(
    r"\b(?:architecture|stack|database|postgres|sql|api|framework|redis|docker|deploy|prisma|react|next|"
    r"typescript|python|schema|backend|frontend|service)\b", re.I)

_NONE = "- None recorded."


def _clean(text: str, limit: int = 240) -> str:
    text = re.sub(r"\s+", " ", (text or "")).strip()
    if len(text) > limit:
        text = text[: limit - 3].rstrip() + "..."
    return text


def _items_md(items: list[dict[str, Any]], limit: int, item_len: int = 240) -> list[str]:
    if not items:
        return [_NONE]
    out: list[str] = []
    for item in items[:limit]:
        out.append(f"- {_clean(item.get('text', ''), item_len)} [src: {item.get('ref', 'unknown')}]")
    return out


def _first_goal(entries: list[Entry]) -> str:
    for entry in entries:
        if entry.kind == "user_message":
            text = _clean(entry.text, 400)
            if len(text) >= 15:
                return text
    return "Not captured in transcript."


def _current_state(result: AuditResult) -> list[str]:
    lines: list[str] = []
    assistant = [e for e in result.entries if e.kind == "assistant_message" and len((e.text or "").strip()) >= 30]
    for entry in assistant[-2:]:
        lines.append(f"- Last assistant update: {_clean(entry.text, 360)} [src: {result.session_id}#{entry.entry_id}]")
    if not lines:
        lines.append("- No assistant summary found in transcript.")
    lines.append(
        f"- Counts: {len(result.open_tasks)} open task(s), {len(result.completed_tasks)} completed, "
        f"{len(result.decisions)} decision(s), {len(result.issues)} known issue(s), "
        f"{len(result.corrections)} correction(s) detected."
    )
    return lines


def _tech_stack(result: AuditResult) -> list[str]:
    counts: dict[str, int] = {}
    for entry in result.entries:
        text = entry.text or ""
        if not text or entry.meta:
            continue
        for name, rx in TECH_PATTERNS:
            hits = len(rx.findall(text))
            if hits:
                counts[name] = counts.get(name, 0) + hits
    lines: list[str] = []
    if counts:
        top = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
        lines.append("- Detected stack (keyword scan): " + ", ".join(f"{name} ({n})" for name, n in top))
    else:
        lines.append("- No technologies detected by keyword scan.")
    arch = [d for d in result.decisions if _ARCHITECTURE_DECISION_RE.search(d.get("text", ""))]
    seen: set[str] = set()
    for item in arch:
        key = item.get("text", "").lower()
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"- {_clean(item.get('text', ''), 240)} [src: {item.get('ref')}]")
        if len(seen) >= 5:
            break
    return lines


def build_handoff(
    result: AuditResult,
    scars: list[dict[str, Any]],
    archive_record: dict[str, Any] | None = None,
    generator: str = "extractive",
    max_items: int = 12,
) -> str:
    """Build the deterministic HANDOFF.md text."""
    project = result.project
    active = active_scars_for_project(scars, project)
    pending = [
        s for s in scars
        if s.get("status") == "candidate"
        and (s.get("scope") == "global" or s.get("scope") == f"project:{project}")
    ]
    archive_id = (archive_record or {}).get("archive_id") or "not archived yet"
    archived_rel = (archive_record or {}).get("archived_rel") or "not archived yet"
    digest = (archive_record or {}).get("sha256") or "n/a"
    source_path = (archive_record or {}).get("source_path") or result.source_path
    first_ts = result.created_at or "unknown"
    last_ts = result.last_activity or "unknown"

    lines: list[str] = [
        "# Project Handoff",
        "",
        "## Project Overview",
        f"- **Project:** {project}",
        f"- **Goal / first request:** {_first_goal(result.entries)}",
        f"- **Session:** {result.session_id} ({result.events} events, {result.source_kind})",
        f"- **Time range:** {first_ts} to {last_ts}",
        f"- **Estimated transcript tokens:** {result.estimated_tokens:,} (estimated, conversation content only)",
        "",
        "## Current State",
        *_current_state(result),
        "",
        "## Completed Work",
        *_items_md(result.completed_tasks, max_items),
        "",
        "## Pending Tasks",
        *_items_md(result.open_tasks, max_items),
        "",
        "## Important Decisions",
        *_items_md(result.decisions, max_items),
        "",
        "## Technical Architecture",
        *_tech_stack(result),
        "",
        "## Constraints",
        *_items_md(result.constraints, max_items),
        "",
        "## Known Issues",
        *_items_md(result.issues, max_items),
        "",
        "## Lessons Learned",
    ]
    if active:
        for scar in active:
            src = scar.get("source_session") or "manual"
            if scar.get("source_event_id"):
                src = f"{src}#{scar['source_event_id']}"
            lines.append(f"- [{scar.get('id')}] {_clean(scar.get('rule', ''), 240)} (scope: {scar.get('scope')}; source: {src})")
    else:
        lines.append("- No active scars yet. Corrections become rules only after `molt scars review`.")
    if pending:
        lines.append(f"- {len(pending)} correction candidate(s) awaiting review: run `molt scars review`.")
    lines.extend([
        "",
        "## Important References",
        *_items_md(result.references, max_items, 200),
        "",
        "## Original Session References",
        f"- Session ID: {result.session_id}",
        f"- Source: {source_path}",
        f"- Source kind: {result.source_kind}",
        f"- Archive ID: {archive_id}",
        f"- Archived transcript: {archived_rel}",
        f"- SHA-256: {digest}",
        f"- Events: {result.events}",
        f"- Malformed lines skipped: {result.malformed_lines}",
        f"- Archive integrity: {'sha256 verified' if archive_record else 'not archived'}",
        "",
        "## Last Updated",
        f"- {utc_now_iso()} (generator: {generator})",
        "",
    ])
    return redact("\n".join(lines))


def _decisions_md(result: AuditResult, scars: list[dict[str, Any]]) -> str:
    lines = [f"# Decisions - {result.project}", "", f"Updated: {utc_now_iso()}", "", "## Decisions"]
    lines.extend(_items_md(result.decisions, 50))
    lines.extend(["", "## Constraints"])
    lines.extend(_items_md(result.constraints, 50))
    active = active_scars_for_project(scars, result.project)
    lines.extend(["", "## Active Rules (Scars)"])
    if active:
        lines.extend(f"- [{s['id']}] {_clean(s['rule'], 240)}" for s in active)
    else:
        lines.append(_NONE)
    return redact("\n".join(lines) + "\n")


def _tasks_md(result: AuditResult) -> str:
    lines = [f"# Tasks - {result.project}", "", f"Updated: {utc_now_iso()}", "", "## Pending Tasks"]
    lines.extend(_items_md(result.open_tasks, 50))
    lines.extend(["", "## Completed Work"])
    lines.extend(_items_md(result.completed_tasks, 50))
    return redact("\n".join(lines) + "\n")


def write_handoff(
    paths: Paths,
    cfg: dict[str, Any],
    result: AuditResult,
    scars: list[dict[str, Any]],
    archive_record: dict[str, Any] | None = None,
    use_llm: bool | None = None,
) -> dict[str, Any]:
    """Write HANDOFF.md, decisions.md, tasks.md and update project metadata."""
    paths.ensure()
    max_items = int((cfg.get("handoff") or {}).get("max_items_per_section") or 12)
    generator = "extractive"
    md = build_handoff(result, scars, archive_record=archive_record, generator=generator, max_items=max_items)

    use_llm = llm_enabled(cfg) if use_llm is None else use_llm
    if use_llm:
        refined = refine_handoff(cfg, md)
        if refined:
            md = redact(refined.rstrip() + "\n")
            generator = f"llm:{llm_settings(cfg).get('model', 'unknown')}"

    project_dir = paths.project_dir(result.project)
    handoff_path = project_dir / "HANDOFF.md"
    atomic_write_text(handoff_path, md)
    atomic_write_text(project_dir / "decisions.md", _decisions_md(result, scars))
    atomic_write_text(project_dir / "tasks.md", _tasks_md(result))

    handoff_tokens = int(math.ceil(len(md) / 4.0))
    handoff_sha = sha256_bytes(md.encode("utf-8"))

    from .storage import file_lock

    with file_lock(paths.lock_file):
        meta = load_project_metadata(paths, result.project)
        meta["sessions"][result.session_id] = {
            "session_id": result.session_id,
            "handoff": "HANDOFF.md",
            "handoff_sha256": handoff_sha,
            "archive_id": (archive_record or {}).get("archive_id"),
            "events": result.events,
            "estimated_tokens": result.estimated_tokens,
            "handoff_estimated_tokens": handoff_tokens,
            "generator": generator,
            "updated_at": utc_now_iso(),
        }
        save_project_metadata(paths, result.project, meta)

    return {
        "project": result.project,
        "session_id": result.session_id,
        "handoff_path": str(handoff_path),
        "handoff_markdown": md,
        "handoff_sha256": handoff_sha,
        "handoff_estimated_tokens": handoff_tokens,
        "transcript_estimated_tokens": result.estimated_tokens,
        "generator": generator,
        "archive_id": (archive_record or {}).get("archive_id"),
        "archive_created": bool(archive_record),
    }
