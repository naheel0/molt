"""High-level Molt operations shared by the CLI, benchmark, and hook docs."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from . import __version__
from .archive import archive_session, list_archives, load_project_metadata
from .audit import AuditResult, analyse_session
from .config import Paths, slugify
from .handoff import write_handoff
from .llm import llm_enabled, llm_settings, suggest_extra_corrections
from .scars import Ledger
from .storage import MoltError, atomic_write_json, file_lock, utc_now_iso
from .transcript import SessionData, SessionRef, discover_sessions, find_session, infer_project, load_session


def discover(cfg: dict[str, Any], openclaw_dir: str | Path) -> list[SessionRef]:
    return discover_sessions(openclaw_dir, extra_dirs=cfg.get("session_dirs") or [])


def resolve_project(ref: SessionRef, cfg: dict[str, Any]) -> str:
    header: dict[str, Any] = {}
    if ref.source_kind != "sqlite" and ref.path is not None:
        try:
            from .transcript import parse_jsonl_file

            _events, header, _m, _t = parse_jsonl_file(ref.path)
        except OSError:
            header = {}
    return infer_project(ref, header, cfg.get("projects") or {})


def select_session(
    refs: list[SessionRef],
    cfg: dict[str, Any],
    session_id: str | None = None,
    project: str | None = None,
) -> SessionRef:
    if session_id:
        ref = find_session(refs, session_id)
        if ref is None:
            raise MoltError(
                f"No session matches '{session_id}'. Run `molt audit --all` to list sessions."
            )
        return ref
    if project:
        wanted = slugify(project)
        matches: list[SessionRef] = []
        for ref in refs:
            meta = ref.meta_hint or {}
            hint_text = " ".join(str(meta.get(k) or "") for k in ("label", "displayName", "subject", "sessionKey"))
            if wanted in slugify(hint_text) or resolved_project_matches(ref, cfg, wanted):
                matches.append(ref)
        if not matches:
            raise MoltError(
                f"No session found for project '{wanted}'. Run `molt audit --all`, or pass --session."
            )
        return matches[0]
    if not refs:
        raise MoltError("No OpenClaw sessions found. Use --openclaw-dir or set openclaw_dir in config.json.")
    return refs[0]


def resolved_project_matches(ref: SessionRef, cfg: dict[str, Any], wanted: str) -> bool:
    try:
        return resolve_project(ref, cfg) == wanted
    except OSError:
        return False


def update_session_index(paths: Paths, result: AuditResult, archive_record: dict[str, Any], handoff_info: dict[str, Any]) -> None:
    paths.ensure()
    with file_lock(paths.lock_file):
        index: dict[str, Any] = {}
        if paths.sessions_index.exists():
            try:
                loaded = json.loads(paths.sessions_index.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    index = loaded
            except (OSError, ValueError):
                index = {}
        index[result.session_id] = {
            "session_id": result.session_id,
            "project": result.project,
            "source_kind": result.source_kind,
            "source_path": result.source_path,
            "events": result.events,
            "estimated_tokens": result.estimated_tokens,
            "open_tasks": len(result.open_tasks),
            "decisions": len(result.decisions),
            "corrections_detected": len(result.corrections),
            "archive_id": archive_record.get("archive_id"),
            "handoff": handoff_info.get("handoff_path"),
            "updated_at": utc_now_iso(),
        }
        atomic_write_json(paths.sessions_index, index)


def perform_molt(
    paths: Paths,
    cfg: dict[str, Any],
    ref: SessionRef,
    project: str | None = None,
    use_llm: bool | None = None,
) -> dict[str, Any]:
    """Run the full molt: analyse -> archive -> detect scars -> HANDOFF.md."""
    paths.ensure()
    data: SessionData = load_session(ref)
    proj = slugify(project) if project else infer_project(ref, data.header, cfg.get("projects") or {})
    result = analyse_session(data, project=proj)

    archive_record, archive_created = archive_session(
        paths, ref, proj, events=result.events, malformed_lines=result.malformed_lines
    )

    ledger = Ledger(paths)
    candidates = result.corrections
    if use_llm is None:
        use_llm = llm_enabled(cfg)
    if use_llm:
        user_messages = [
            {"event_id": e.entry_id, "text": e.text[:1200]}
            for e in data.events
            if e.kind == "user_message" and e.text
        ]
        for extra in suggest_extra_corrections(cfg, user_messages):
            extra.setdefault("scope", f"project:{proj}")
            extra.setdefault("source_session", ref.session_id)
            candidates = list(candidates) + [extra]
    stored = ledger.add_candidates(candidates)
    new_candidates = sum(1 for _scar, created in stored if created)
    rejected_before = [
        {
            "id": scar["id"],
            "rule": scar["rule"],
            "previously_rejected_as": scar.get("previously_rejected_as"),
            "previously_rejected_at": scar.get("previously_rejected_at"),
            "previously_rejected_reason": scar.get("previously_rejected_reason") or "",
        }
        for scar, created in stored
        if created and scar.get("previously_rejected_as")
    ]

    ledger_scars = ledger.load()["scars"]
    handoff_info = write_handoff(
        paths, cfg, result, ledger_scars, archive_record=archive_record, use_llm=use_llm
    )
    update_session_index(paths, result, archive_record, handoff_info)

    pending = [s for s in ledger_scars if s.get("status") == "candidate"]
    return {
        "audit": result,
        "project": proj,
        "archive": archive_record,
        "archive_created": archive_created,
        "candidates_new": new_candidates,
        "candidates_detected": len(candidates),
        "pending_candidates": len(pending),
        "previously_rejected": rejected_before,
        "handoff": handoff_info,
    }


def run_status(paths: Paths, cfg: dict[str, Any], openclaw_dir: Path) -> dict[str, Any]:
    refs = discover(cfg, openclaw_dir)
    ledger = Ledger(paths).load()["scars"]
    by_status: dict[str, int] = {}
    for scar in ledger:
        by_status[str(scar.get("status", "unknown"))] = by_status.get(str(scar.get("status", "unknown")), 0) + 1
    handoffs = sorted(p.parent.name for p in paths.archive_dir.glob("*/HANDOFF.md")) if paths.archive_dir.is_dir() else []
    llm_cfg = llm_settings(cfg)
    return {
        "molt_version": __version__,
        "molt_home": str(paths.home),
        "openclaw_dir": str(openclaw_dir),
        "openclaw_dir_exists": Path(openclaw_dir).is_dir(),
        "sessions_discovered": len(refs),
        "sessions_by_source": _count_by(refs, "source_kind"),
        "projects_with_handoffs": handoffs,
        "archives": len(list_archives(paths)),
        "scars": {
            "total": len(ledger),
            "active": by_status.get("active", 0),
            "candidate": by_status.get("candidate", 0),
            "deactivated": by_status.get("deactivated", 0),
            "rejected": by_status.get("rejected", 0),
            "superseded": by_status.get("superseded", 0),
        },
        "llm": {
            "enabled": llm_enabled(cfg),
            "provider": llm_cfg.get("provider"),
            "model": llm_cfg.get("model") or None,
        },
        "storage_bytes": dir_size(paths.home),
    }


def _count_by(refs: Iterable[SessionRef], attr: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for ref in refs:
        value = str(getattr(ref, attr, "unknown"))
        out[value] = out.get(value, 0) + 1
    return out


def dir_size(path: Path) -> int:
    total = 0
    try:
        for p in Path(path).rglob("*"):
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total
