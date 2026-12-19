"""Small storage helpers: atomic writes, a portable lock, hashing, safe paths.

Standard library only, works on Windows, Linux, and macOS.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


class MoltError(Exception):
    """User-facing Molt error."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        # Epoch: milliseconds vs seconds.
        seconds = float(value) / (1000.0 if float(value) > 1e11 else 1.0)
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def atomic_write_text(path: Path, text: str) -> None:
    """Write UTF-8 text via a same-directory temp file + atomic replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            if tmp.exists():
                tmp.unlink()


def atomic_write_json(path: Path, obj: Any) -> None:
    atomic_write_text(path, json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


@contextlib.contextmanager
def file_lock(
    lock_path: Path,
    timeout: float = 10.0,
    stale_after: float = 120.0,
) -> Iterator[None]:
    """Portable exclusive lock using O_CREAT|O_EXCL lock file creation."""
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    acquired = False
    while not acquired:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {time.time()}".encode("ascii"))
            os.close(fd)
            acquired = True
        except FileExistsError:
            # Stale lock recovery (e.g. process killed).
            try:
                age = time.time() - lock_path.stat().st_mtime
                if age > stale_after:
                    with contextlib.suppress(OSError):
                        lock_path.unlink()
                    continue
            except OSError:
                continue
            if time.monotonic() >= deadline:
                raise MoltError(
                    f"Could not acquire lock {lock_path} within {timeout:.0f}s. "
                    "Another Molt process may be running."
                )
            time.sleep(0.05)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            lock_path.unlink()


def safe_join(base: Path, *parts: str) -> Path:
    """Join paths and refuse anything that escapes ``base``."""
    base_resolved = Path(base).resolve()
    candidate = base_resolved.joinpath(*parts).resolve()
    if candidate != base_resolved and base_resolved not in candidate.parents:
        raise MoltError(f"Unsafe path outside {base_resolved}: {candidate}")
    return candidate


def is_within(base: Path, candidate: Path) -> bool:
    try:
        base_r = Path(base).resolve()
        cand_r = Path(candidate).resolve()
    except OSError:
        return False
    return cand_r == base_r or base_r in cand_r.parents


def copy_file_atomic(src: Path, dest: Path, chunk_size: int = 1 << 20) -> None:
    """Copy bytes without ever touching the source; verify size after copy."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        with open(src, "rb") as fin, open(tmp, "wb") as fout:
            while True:
                chunk = fin.read(chunk_size)
                if not chunk:
                    break
                fout.write(chunk)
            fout.flush()
            os.fsync(fout.fileno())
        if os.path.getsize(tmp) != os.path.getsize(src):
            raise MoltError(f"Copy size mismatch while archiving {src}")
        os.replace(tmp, dest)
    finally:
        with contextlib.suppress(OSError):
            if tmp.exists():
                tmp.unlink()


def human_size(num: float) -> str:
    n = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} GB"


def human_int(num: int) -> str:
    return f"{int(num):,}"
