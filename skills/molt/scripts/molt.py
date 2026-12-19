#!/usr/bin/env python3
"""Launcher used by the installed OpenClaw skill (and from a source checkout)."""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve()
SKILL_DIR = HERE.parents[1]
# Installed layout: <skill>/lib/molt ; repository layout: <repo>/src/molt
for candidate in (SKILL_DIR / "lib", SKILL_DIR.parents[1] / "src"):
    if (candidate / "molt" / "__init__.py").is_file() and str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from molt.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
