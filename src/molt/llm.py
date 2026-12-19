"""Optional LLM support (OpenAI-compatible endpoints and local Ollama).

Molt works completely without this module.  When enabled explicitly in
``config.json`` (or via ``MOLT_LLM_*`` environment variables), it is used only
for handoff refinement and extra correction suggestions.  API keys are read
from an environment variable and never logged or written to disk.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any

from .config import DEFAULT_CONFIG


class LLMError(Exception):
    pass


def _merged_llm_config(cfg: dict[str, Any]) -> dict[str, Any]:
    raw = dict(DEFAULT_CONFIG["llm"])
    raw.update((cfg or {}).get("llm") or {})
    env = os.environ
    if env.get("MOLT_LLM_ENABLED", "").lower() in ("1", "true", "yes"):
        raw["enabled"] = True
    if env.get("MOLT_LLM_PROVIDER"):
        raw["provider"] = env["MOLT_LLM_PROVIDER"]
    if env.get("MOLT_LLM_BASE_URL"):
        raw["base_url"] = env["MOLT_LLM_BASE_URL"]
    if env.get("MOLT_LLM_MODEL"):
        raw["model"] = env["MOLT_LLM_MODEL"]
    if env.get("MOLT_LLM_API_KEY_ENV"):
        raw["api_key_env"] = env["MOLT_LLM_API_KEY_ENV"]
    return raw


def llm_enabled(cfg: dict[str, Any]) -> bool:
    llm = _merged_llm_config(cfg)
    return bool(llm.get("enabled") and llm.get("model"))


def llm_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    return _merged_llm_config(cfg)


def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json",
        **headers,
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
        # Never include request headers (and therefore keys) in the error text.
        raise LLMError(f"LLM request failed: {type(exc).__name__}: {str(exc)[:200]}") from None
    try:
        parsed = json.loads(body)
    except ValueError as exc:
        raise LLMError("LLM endpoint returned non-JSON response") from exc
    if not isinstance(parsed, dict):
        raise LLMError("LLM endpoint returned an unexpected response shape")
    return parsed


def chat(
    cfg: dict[str, Any],
    system: str,
    user: str,
    max_tokens: int = 1200,
    temperature: float = 0.1,
    timeout: float | None = None,
) -> str:
    """Call the configured LLM and return the assistant text."""
    llm = _merged_llm_config(cfg)
    if not llm.get("enabled") or not llm.get("model"):
        raise LLMError("LLM is not enabled (set llm.enabled and llm.model in config.json)")
    timeout = float(timeout or llm.get("timeout_seconds") or 90)
    provider = str(llm.get("provider") or "openai-compatible").lower()
    base_url = str(llm.get("base_url") or "").rstrip("/")
    if provider == "ollama":
        base_url = base_url or "http://127.0.0.1:11434"
        payload = {
            "model": llm["model"],
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens, "seed": 42},
        }
        resp = _post_json(f"{base_url}/api/chat", payload, {}, timeout)
        message = resp.get("message")
        content = message.get("content") if isinstance(message, dict) else resp.get("response")
        if not isinstance(content, str):
            raise LLMError("Ollama response did not include message content")
        return content
    # OpenAI-compatible /chat/completions
    if not base_url:
        raise LLMError("llm.base_url is required for the openai-compatible provider")
    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    headers: dict[str, str] = {}
    key_env = str(llm.get("api_key_env") or "MOLT_LLM_API_KEY")
    key = os.environ.get(key_env)
    if key:
        headers["Authorization"] = f"Bearer {key}"
    payload = {
        "model": llm["model"],
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    resp = _post_json(url, payload, headers, timeout)
    try:
        content = resp["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise LLMError("LLM response did not include choices[0].message.content") from None
    if not isinstance(content, str):
        raise LLMError("LLM response content was not text")
    return content


REQUIRED_HANDOFF_HEADINGS = [
    "## Project Overview",
    "## Current State",
    "## Completed Work",
    "## Pending Tasks",
    "## Important Decisions",
    "## Technical Architecture",
    "## Constraints",
    "## Known Issues",
    "## Lessons Learned",
    "## Important References",
    "## Original Session References",
    "## Last Updated",
]


def refine_handoff(cfg: dict[str, Any], extractive_markdown: str) -> str | None:
    """Ask the LLM to tighten an extractive handoff. Returns None on any failure.

    The output is rejected unless it keeps every required heading and still
    contains source references and the archive integrity line.
    """
    try:
        system = (
            "You are Molt, a precise technical archivist. Rewrite the handoff below so it is "
            "more useful to a future coding agent: keep every section heading exactly as given, "
            "keep every '[src: ...]' reference attached to the item it supports, never invent "
            "facts, and drop filler. Output Markdown only."
        )
        out = chat(cfg, system, extractive_markdown, max_tokens=1800, temperature=0.1)
    except LLMError:
        return None
    out = out.strip()
    if out.startswith("```"):
        out = re.sub(r"^```[a-zA-Z]*\n", "", out)
        out = re.sub(r"\n```\s*$", "", out)
    if any(h not in out for h in REQUIRED_HANDOFF_HEADINGS):
        return None
    if "[src:" not in out or "Archive ID:" not in out:
        return None
    return out


def suggest_extra_corrections(cfg: dict[str, Any], user_messages: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Optionally ask the LLM for correction candidates regexes missed.

    Each input item: {"event_id": "...", "text": "..."}.  Returns validated dicts
    with rule/original/event_id/kind/category.  Never raises.
    """
    if not llm_enabled(cfg) or not user_messages:
        return []
    try:
        system = (
            "You extract behavioural corrections a user gave to an AI assistant. "
            "Return a JSON array. Each item: {\"event_id\": str, \"original\": str (verbatim sentence), "
            "\"rule\": str (imperative rule, <=160 chars), \"category\": str, "
            "\"kind\": one of temporary_instruction|project_constraint|user_preference|permanent_rule, "
            "\"confidence\": high|medium|low}. Only include sentences that are clearly corrections. "
            "Return [] when none. Output JSON only."
        )
        raw = chat(cfg, system, json.dumps(user_messages[:120], ensure_ascii=False), max_tokens=900, temperature=0.0)
    except LLMError:
        return []
    raw = raw.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\n", "", raw)
        raw = re.sub(r"\n```\s*$", "", raw)
    try:
        items = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(items, list):
        return []
    valid_ids = {m.get("event_id") for m in user_messages}
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        rule = str(item.get("rule") or "").strip()
        original = str(item.get("original") or "").strip()
        event_id = str(item.get("event_id") or "")
        if len(rule) < 8 or event_id not in valid_ids:
            continue
        kind = str(item.get("kind") or "user_preference")
        if kind not in ("temporary_instruction", "project_constraint", "user_preference", "permanent_rule"):
            kind = "user_preference"
        out.append({
            "rule": rule[:240],
            "original_correction": (original or rule)[:500],
            "category": str(item.get("category") or "general")[:40],
            "kind": kind,
            "confidence": str(item.get("confidence") or "medium"),
            "source_event_id": event_id,
        })
    return out
