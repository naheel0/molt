"""Configuration and path resolution for Molt.

Everything Molt needs lives under a single local directory (``~/.molt`` by
default).  No cloud service, database server, or API key is required.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

ENV_HOME = "MOLT_HOME"
ENV_OPENCLAW_DIR = "MOLT_OPENCLAW_DIR"

DEFAULT_CONFIG: dict[str, Any] = {
    "openclaw_dir": None,
    "session_dirs": [],
    # Explicit project mapping: {"gamehub": ["agent:main:gamehub", "project-gamehub"]}
    "projects": {},
    "handoff": {"max_items_per_section": 12, "max_item_length": 240},
    "redact": {"enabled": True},
    "llm": {
        "enabled": False,
        # "openai-compatible" (any /chat/completions endpoint) or "ollama" (/api/chat)
        "provider": "openai-compatible",
        "base_url": "",
        "model": "",
        # Name of the environment variable holding the key. The key itself is
        # never written to config.json, logs, or handoffs.
        "api_key_env": "MOLT_LLM_API_KEY",
        "timeout_seconds": 90,
    },
}


class Paths:
    """All Molt filesystem locations derived from one home directory."""

    def __init__(self, home: str | os.PathLike[str]):
        self.home = Path(home).expanduser().resolve()

    @property
    def config_file(self) -> Path:
        return self.home / "config.json"

    @property
    def archive_dir(self) -> Path:
        return self.home / "archive"

    @property
    def scars_dir(self) -> Path:
        return self.home / "scars"

    @property
    def ledger_file(self) -> Path:
        return self.scars_dir / "ledger.json"

    @property
    def scar_history_file(self) -> Path:
        return self.scars_dir / "history.jsonl"

    @property
    def index_dir(self) -> Path:
        return self.home / "index"

    @property
    def sessions_index(self) -> Path:
        return self.index_dir / "sessions.json"

    @property
    def reports_dir(self) -> Path:
        return self.home / "reports"

    @property
    def audit_dir(self) -> Path:
        return self.reports_dir / "audit"

    @property
    def recall_dir(self) -> Path:
        return self.home / "recall"

    @property
    def restore_dir(self) -> Path:
        return self.home / "restore"

    @property
    def lock_file(self) -> Path:
        return self.home / ".molt.lock"

    def project_dir(self, project: str) -> Path:
        return self.archive_dir / slugify(project)

    def ensure(self) -> None:
        for d in (
            self.home,
            self.archive_dir,
            self.scars_dir,
            self.index_dir,
            self.audit_dir,
            self.recall_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)


def slugify(value: str, fallback: str = "untitled") -> str:
    """Filesystem and cross-platform safe lowercase slug."""
    out: list[str] = []
    last_dash = False
    for ch in (value or "").strip().lower():
        if ch.isalnum():
            out.append(ch)
            last_dash = False
        elif ch in " _-./\\:@":
            if not last_dash and out:
                out.append("-")
                last_dash = True
    slug = "".join(out).strip("-")[:64]
    return slug or fallback


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def resolve_home(explicit: str | os.PathLike[str] | None = None) -> Paths:
    if explicit:
        return Paths(explicit)
    env = os.environ.get(ENV_HOME)
    if env:
        return Paths(env)
    return Paths(Path.home() / ".molt")


def load_config(home: Paths) -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if home.config_file.exists():
        try:
            loaded = json.loads(home.config_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg = _deep_merge(cfg, loaded)
        except (OSError, ValueError):
            # A broken config must never stop Molt from running on defaults.
            pass
    return cfg


def save_config(home: Paths, cfg: dict[str, Any]) -> None:
    from .storage import atomic_write_text

    home.home.mkdir(parents=True, exist_ok=True)
    atomic_write_text(home.config_file, json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")


def resolve_openclaw_dir(
    home: Paths,
    cfg: dict[str, Any],
    explicit: str | os.PathLike[str] | None = None,
) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get(ENV_OPENCLAW_DIR) or os.environ.get("OPENCLAW_STATE_DIR")
    if env:
        return Path(env).expanduser().resolve()
    configured = cfg.get("openclaw_dir")
    if configured:
        return Path(str(configured)).expanduser().resolve()
    return (Path.home() / ".openclaw").resolve()
