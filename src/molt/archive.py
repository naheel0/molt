"""Copy-first transcript archival with checksum verification and safe restore.

Original transcripts are opened read-only and are never moved, edited, or
deleted by Molt.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from .config import Paths, slugify
from .storage import (
    MoltError,
    atomic_write_json,
    file_lock,
    parse_iso,
    safe_join,
    sha256_bytes,
    sha256_file,
    utc_now_iso,
)
from .transcript import SessionRef, export_session_bytes


def _metadata_file(paths: Paths, project: str) -> Path:
    return paths.project_dir(project) / "metadata.json"


def _empty_metadata(project: str) -> dict[str, Any]:
    return {
        "project": slugify(project),
        "updated_at": utc_now_iso(),
        "sessions": {},
        "archives": [],
        "restores": [],
    }


def load_project_metadata(paths: Paths, project: str) -> dict[str, Any]:
    path = _metadata_file(paths, project)
    if not path.exists():
        return _empty_metadata(project)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty_metadata(project)
    if not isinstance(data, dict):
        return _empty_metadata(project)
    data.setdefault("project", slugify(project))
    data.setdefault("sessions", {})
    data.setdefault("archives", [])
    data.setdefault("restores", [])
    return data


def save_project_metadata(paths: Paths, project: str, meta: dict[str, Any]) -> None:
    meta["updated_at"] = utc_now_iso()
    atomic_write_json(_metadata_file(paths, project), meta)


def _write_bytes_atomic(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def archive_session(
    paths: Paths,
    ref: SessionRef,
    project: str,
    events: int | None = None,
    malformed_lines: int = 0,
) -> tuple[dict[str, Any], bool]:
    """Archive a transcript copy. Returns (archive_record, was_created).

    Idempotent: the same transcript bytes produce the same archive id and the
    existing verified archive is reused instead of duplicated.
    """
    paths.ensure()
    proj = slugify(project)
    data = export_session_bytes(ref)  # read-only access to the source
    digest = sha256_bytes(data)
    size = len(data)
    archive_id = f"{slugify(ref.session_id)}-{digest[:12]}"
    dest = safe_join(paths.project_dir(proj) / "transcripts", f"{archive_id}.jsonl")
    rel = dest.relative_to(paths.home).as_posix()

    with file_lock(paths.lock_file):
        meta = load_project_metadata(paths, proj)
        existing = next((a for a in meta["archives"] if a.get("archive_id") == archive_id), None)
        created = False
        if existing is None:
            if dest.exists():
                # Leftover from an interrupted run; verify before reuse.
                if sha256_file(dest) != digest:
                    _write_bytes_atomic(dest, data)
            else:
                _write_bytes_atomic(dest, data)
            if sha256_file(dest) != digest:
                raise MoltError(f"Checksum verification failed after archiving {ref.session_id}")
            record = {
                "archive_id": archive_id,
                "project": proj,
                "session_id": ref.session_id,
                "source_kind": ref.source_kind,
                "source_path": ref.display_source,
                "archived_rel": rel,
                "sha256": digest,
                "size_bytes": size,
                "events": events,
                "malformed_lines": malformed_lines,
                "archived_at": utc_now_iso(),
                "original_filename": ref.path.name if ref.path is not None else f"{ref.session_id}.jsonl",
            }
            meta["archives"].append(record)
            save_project_metadata(paths, proj, meta)
            created = True
        else:
            # Verify the existing archive copy; repair from source if damaged.
            if not dest.exists() or sha256_file(dest) != existing.get("sha256"):
                _write_bytes_atomic(dest, data)
                if sha256_file(dest) != digest:
                    raise MoltError(f"Could not repair archive copy for {archive_id}")
            record = existing
    return record, created


def list_archives(paths: Paths) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not paths.archive_dir.is_dir():
        return out
    for meta_file in sorted(paths.archive_dir.glob("*/metadata.json")):
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for record in meta.get("archives", []):
            if isinstance(record, dict):
                out.append(record)
    out.sort(key=lambda r: str(r.get("archived_at", "")), reverse=True)
    return out


def find_archive(paths: Paths, archive_id: str) -> dict[str, Any] | None:
    target = archive_id.strip().lower()
    for record in list_archives(paths):
        rid = str(record.get("archive_id", "")).lower()
        if rid == target or rid.startswith(target):
            return record
    return None


def verify_archives(paths: Paths) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for record in list_archives(paths):
        try:
            path = safe_join(paths.home, str(record.get("archived_rel", "")))
            exists = path.is_file()
            actual = sha256_file(path) if exists else None
            results.append({
                "archive_id": record.get("archive_id"),
                "project": record.get("project"),
                "path": str(path),
                "exists": exists,
                "ok": bool(exists and actual == record.get("sha256")),
                "expected_sha256": record.get("sha256"),
                "actual_sha256": actual,
            })
        except (MoltError, OSError) as exc:
            results.append({
                "archive_id": record.get("archive_id"),
                "project": record.get("project"),
                "path": None,
                "exists": False,
                "ok": False,
                "error": str(exc),
            })
    return results


def restore_archive(
    paths: Paths,
    archive_id: str,
    to: str | os.PathLike[str] | None = None,
    force: bool = False,
) -> Path:
    """Restore an archived transcript copy, verifying its checksum first."""
    record = find_archive(paths, archive_id)
    if record is None:
        raise MoltError(f"No archive found matching '{archive_id}'. Try: molt archive list")
    src = safe_join(paths.home, str(record["archived_rel"]))
    if not src.is_file():
        raise MoltError(f"Archive file is missing: {src}")
    actual = sha256_file(src)
    if actual != record.get("sha256"):
        raise MoltError(
            f"Checksum mismatch for {record['archive_id']}: archive may be corrupted. Restore aborted."
        )

    basename = str(record.get("original_filename") or f"{record.get('session_id', 'session')}.jsonl")
    basename = Path(basename).name  # strip any directory component from metadata
    if to is None:
        target = safe_join(paths.restore_dir, str(record["archive_id"]), basename)
    else:
        target = Path(to).expanduser()
        if target.is_dir() or str(to).endswith(("/", "\\")):
            target = target / basename
    target = target.resolve()

    if target.exists():
        if not force:
            raise MoltError(f"Refusing to overwrite existing file: {target} (use --force to replace)")
        backup = target.with_name(f"{target.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
        _write_bytes_atomic(backup, target.read_bytes())

    data = src.read_bytes()
    _write_bytes_atomic(target, data)
    if sha256_file(target) != record.get("sha256"):
        raise MoltError("Restored file failed checksum verification.")
    with file_lock(paths.lock_file):
        meta = load_project_metadata(paths, str(record.get("project") or ""))
        meta["restores"].append({
            "archive_id": record["archive_id"],
            "restored_to": str(target),
            "restored_at": utc_now_iso(),
        })
        save_project_metadata(paths, str(record.get("project") or ""), meta)
    return target


def render_archive_list(records: list[dict[str, Any]]) -> str:
    if not records:
        return "No archives yet. Run: molt molt --session <session-id>"
    lines = [
        "MOLT ARCHIVES",
        "",
        f"{'ARCHIVE ID':<44} {'PROJECT':<14} {'SIZE':>10} {'EVENTS':>8}  ARCHIVED AT",
        "-" * 104,
    ]
    for r in records:
        lines.append(
            f"{str(r.get('archive_id', ''))[:44]:<44} {str(r.get('project', ''))[:14]:<14} "
            f"{int(r.get('size_bytes') or 0):>10} {str(r.get('events') if r.get('events') is not None else '-'):>8}  "
            f"{r.get('archived_at', '')}"
        )
    return "\n".join(lines)
