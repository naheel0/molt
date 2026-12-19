"""Secret redaction for generated memory files.

Handoffs are meant to be read inside prompts, so credentials that might appear
in transcripts must not be copied into them.  Molt redacts common secret shapes
and explicit key/value assignments.  Transcripts themselves are never modified.
"""
from __future__ import annotations

import re

REDACTED = "[REDACTED]"

_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.S)),
    ("url_credentials", re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@")),
    ("bearer", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+\-/=]{10,}")),
    ("openai_anthropic_style", re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_\-]{16,}")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b")),
    ("google_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b")),
    ("npm_token", re.compile(r"\bnpm_[A-Za-z0-9]{20,}\b")),
]

# key = value / key: value assignments for sensitive key names
_ASSIGNMENT = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|client[_-]?secret)\b"
    r"(\s*[:=]\s*)"
    r"(\"[^\"]{4,}\"|'[^']{4,}'|[^\s,;]{4,})"
)


def redact(text: str) -> str:
    """Return text with common secrets replaced by [REDACTED]."""
    if not text:
        return text
    out = text
    for _, pattern in _PATTERNS:
        if pattern.pattern.startswith("([a-zA-Z][a-zA-Z0-9+.-]*://)"):
            out = pattern.sub(lambda m: f"{m.group(1)}{REDACTED}@", out)
        elif pattern.pattern.startswith("(?i)\\bBearer"):
            out = pattern.sub(f"Bearer {REDACTED}", out)
        elif pattern.pattern.startswith("(?i)\\b(password"):
            pass
        else:
            out = pattern.sub(REDACTED, out)
    out = _ASSIGNMENT.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", out)
    return out


def find_secrets(text: str) -> int:
    """Count how many secret-like spans redact() would replace."""
    if not text:
        return 0
    return sum(1 for _ in _ASSIGNMENT.finditer(text)) + sum(
        len(list(pattern.finditer(text))) for _, pattern in _PATTERNS
    )
