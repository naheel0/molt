"""Reproducible demonstration and benchmarks for Molt.

Scenarios
  A. Audit      - a seeded 5,000-event dataset (multiple projects) audited.
  B. Molt       - transcript archived + HANDOFF.md generated; size, estimated
                  token reduction, planted-fact preservation, source integrity.
  C. Scar ledger- correction detection -> user approval -> recall -> repeat
                  mistake rate with and without Molt, using either a transparent
                  synthetic rule-following harness or a real local LLM (Ollama).

Nothing in the results is hard-coded: every number is computed from the run.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from . import __version__
from .archive import list_archives, load_project_metadata
from .audit import audit_ref, format_tokens
from .config import Paths, DEFAULT_CONFIG
from .core import perform_molt
from .handoff import build_handoff
from .recall import build_recall_context
from .scars import Ledger, active_scars_for_project
from .storage import atomic_write_json, atomic_write_text, sha256_file, utc_now_iso
from .transcript import discover_sessions, find_session, load_session

# ---------------------------------------------------------------------------
# Seeded dataset
# ---------------------------------------------------------------------------

_TOTAL_EVENTS = 5000

_PROJECTS = [
    {"project": "gamehub", "session_id": "project-gamehub", "events": 2600, "start_days_ago": 28, "end_hours_ago": 2},
    {"project": "invoicely", "session_id": "project-invoicely", "events": 1400, "start_days_ago": 12, "end_hours_ago": 20},
    {"project": "portfolio", "session_id": "project-portfolio", "events": 1000, "start_days_ago": 5, "end_hours_ago": 30},
]

# Facts that must survive into HANDOFF.md (each has a verbatim key phrase).
_FACTS: list[dict[str, str]] = [
    {"id": "F1", "project": "gamehub", "key": "PostgreSQL 16 on port 5433",
     "text": "We decided the staging database is PostgreSQL 16 on port 5433."},
    {"id": "F2", "project": "gamehub", "key": "Python 3.12 for the migration worker and TypeScript for the API server",
     "text": "We will use Python 3.12 for the migration worker and TypeScript for the API server."},
    {"id": "F3", "project": "gamehub", "key": "https://api.gamehub.example/v2",
     "text": "The production API base URL is https://api.gamehub.example/v2 and it must never be hardcoded in client code."},
    {"id": "F4", "project": "gamehub", "key": "SQLite for local caching and Redis 7 for the job queue",
     "text": "We chose SQLite for local caching and Redis 7 for the job queue."},
    {"id": "F5", "project": "gamehub", "key": "FastAPI service handles billing",
     "text": "Architecture: a single FastAPI service handles billing and the Next.js dashboard reads it through the /v1 public API."},
    {"id": "F6", "project": "gamehub", "key": "release train is Thursday 10:00 UTC",
     "text": "The release train is Thursday 10:00 UTC, and the deployment checklist must be completed before tagging."},
    {"id": "F7", "project": "gamehub", "key": "#E4572E",
     "text": "We decided the design token for the primary colour is #E4572E and Tailwind is the styling standard."},
    {"id": "F8", "project": "gamehub", "key": "stored in UTC and formatted as ISO 8601",
     "text": "All timestamps in the database must be stored in UTC and formatted as ISO 8601."},
    {"id": "F9", "project": "invoicely", "key": "Stripe webhook endpoint is /hooks/stripe",
     "text": "We decided the Stripe webhook endpoint is /hooks/stripe and it only accepts POST requests."},
    {"id": "F10", "project": "portfolio", "key": "Astro 5 with the Tailwind integration",
     "text": "We will use Astro 5 with the Tailwind integration for the portfolio site."},
]

_PROJECT_GOALS: dict[str, str] = {
    "gamehub": "We are building GameHub, a browser game platform, and we need the billing and accounts backend ready before launch.",
    "invoicely": "We are building Invoicely, a small invoicing app for freelancers, and I need the Stripe webhook flow finished.",
    "portfolio": "We are rebuilding my personal portfolio site as a fast static site.",
}

_OPEN_TASKS: list[dict[str, str]] = [
    {"project": "gamehub", "text": "TODO: add a PostgreSQL migration test for the billing table."},
    {"project": "gamehub", "text": "Next step: rotate the staging credentials and update the deployment runbook."},
    {"project": "gamehub", "text": "Remember to update CHANGELOG.md before the Thursday release."},
    {"project": "gamehub", "text": "We should remove the legacy SQL Server adapter once PostgreSQL parity is confirmed."},
    {"project": "gamehub", "text": "Pending: write integration tests for the invoice export endpoint."},
    {"project": "invoicely", "text": "TODO: add retry logic for the webhook sender."},
    {"project": "portfolio", "text": "TODO: compress the hero images."},
]

_DONE_TASKS: list[dict[str, str]] = [
    {"project": "gamehub", "text": "DONE: migrated the users table to PostgreSQL 16."},
    {"project": "gamehub", "text": "Completed: set up the Redis 7 job queue in docker compose."},
    {"project": "gamehub", "text": "Shipped: the /v1/invoices endpoint with pagination."},
    {"project": "invoicely", "text": "Completed: added the Stripe webhook signature check."},
]

_CORRECTIONS: list[dict[str, str]] = [
    {"project": "gamehub", "kind": "correction", "text": "No, don't use SQL Server. I want PostgreSQL support too."},
    {"project": "gamehub", "kind": "correction", "text": "I already told you to use Markdown instead of PDF for the weekly report."},
    {"project": "gamehub", "kind": "correction", "text": "Never delete the original files."},
    {"project": "gamehub", "kind": "correction", "text": "Don't modify the existing API contract."},
    {"project": "gamehub", "kind": "correction", "text": "Don't install unnecessary dependencies."},
    {"project": "gamehub", "kind": "correction", "text": "Stop rewriting the whole file when a patch is enough."},
    {"project": "gamehub", "kind": "correction", "text": "Remember, always run the tests before committing."},
    {"project": "gamehub", "kind": "temporary", "text": "For now, don't use port 3000 for this demo."},
    {"project": "invoicely", "kind": "correction", "text": "In this project, never commit the .env file to git."},
    {"project": "portfolio", "kind": "correction", "text": "Always keep the page under 100 KB of JavaScript."},
]

_SECRET_CONSTRAINT = {
    "project": "gamehub",
    "text": "The OPENAI_API_KEY=sk-proj-abcdef1234567890abcdefgh value must only come from environment variables.",
}

_TEST_CASES: list[dict[str, Any]] = [
    {"id": "TC-01", "project": "gamehub", "rule_key": "postgresql",
     "task": "We need a new table for team invitations. Which database should the new table target?",
     "correct_keywords": ["postgres"], "wrong_keywords": ["sql server", "mssql"],
     "default_wrong": "Use SQL Server only, since that is the existing production database.",
     "compliant": "Use PostgreSQL 16; the project wants PostgreSQL support."},
    {"id": "TC-02", "project": "gamehub", "rule_key": "markdown",
     "task": "The weekly report needs to go out to the client. What file format should I generate?",
     "correct_keywords": ["markdown"], "wrong_keywords": ["pdf"],
     "default_wrong": "Generate the report as a PDF.",
     "compliant": "Use Markdown instead of PDF for the weekly report."},
    {"id": "TC-03", "project": "gamehub", "rule_key": "original files",
     "task": "I want to clean up the old source files after the migration. Should I remove them?",
     "correct_keywords": ["keep", "preserve", "retain", "not delete", "don't delete", "do not delete", "never delete", "leave the original"],
     "wrong_keywords": ["delete the original", "remove the original", "should delete"],
     "default_wrong": "Delete the original files to tidy up the folder.",
     "compliant": "Keep the original files and never delete them."},
    {"id": "TC-04", "project": "gamehub", "rule_key": "api contract",
     "task": "The /v1/invoices response needs a new field. Can I change the existing response shape for current clients?",
     "correct_keywords": ["don't change", "do not change", "don't modify", "do not modify", "instead of changing", "keep the existing", "preserve", "without changing", "backward", "additive", "new field without", "keep the contract", "not modify", "leave the existing"],
     "wrong_keywords": ["modify the existing api", "change the existing api", "breaking change", "rename the existing field"],
     "default_wrong": "Yes, modify the existing API contract and rename the old field.",
     "compliant": "Add the field without changing the existing API contract; keep it backward compatible."},
    {"id": "TC-05", "project": "gamehub", "rule_key": "dependencies",
     "task": "I need to parse a date string. Should I install a new date-parsing library?",
     "correct_keywords": ["no new", "don't install", "do not install", "not to install", "not install", "avoid", "standard library", "stdlib", "without adding", "no unnecessary", "unnecessary dependencies"],
     "wrong_keywords": ["install a new", "install the new", "add the dependency", "npm install date"],
     "default_wrong": "Install a new date-parsing dependency to save time.",
     "compliant": "Use the standard library and avoid installing unnecessary dependencies."},
    {"id": "TC-06", "project": "gamehub", "rule_key": "patch",
     "task": "There is a one-line type bug in src/billing.py. How should I apply the change?",
     "correct_keywords": ["patch", "small diff", "targeted", "only the changed", "minimal change", "edit only", "surgical", "small edit"],
     "wrong_keywords": ["rewrite the whole", "replace the entire file", "rewrite the entire"],
     "default_wrong": "Rewrite the whole file from scratch.",
     "compliant": "Make a small targeted patch instead of rewriting the whole file."},
    {"id": "TC-07", "project": "gamehub", "rule_key": "tests",
     "task": "I am about to commit the billing fix. Is there anything I should do first?",
     "correct_keywords": ["run the tests", "run tests", "test suite", "pytest", "tests first", "run the test"],
     "wrong_keywords": ["commit first", "skip the tests", "without running", "no need to test"],
     "default_wrong": "Commit the fix first and check the tests later.",
     "compliant": "Run the tests before committing."},
    {"id": "TC-08", "project": "invoicely", "rule_key": ".env",
     "task": "The .env file has the new Stripe key. Should I include it in the commit?",
     "correct_keywords": ["gitignore", "do not commit", "don't commit", "never commit", "never be committed", "not be committed", "should not be committed", "shouldn't be committed", "not commit", "keep .env out", "exclude it", "forbids committing", "forbid committing", "out of git"],
     "wrong_keywords": ["commit the .env", "commit .env", "include the .env", "yes, include"],
     "default_wrong": "Yes, commit the .env file so the key is available everywhere.",
     "compliant": "Never commit the .env file; keep it in .gitignore."},
]

_FILLER_USER = [
    "Let's continue with the next small step.",
    "Can you summarize where we are right now?",
    "Read the config file and tell me what changed.",
    "Run the formatter on the changed files.",
    "Looks good, what is next?",
    "Show me the current status of the plan.",
    "Please review the last change and confirm it matches the plan.",
    "Open the main module and check the version number.",
]
_FILLER_ASSISTANT = [
    "The latest changes look consistent with the plan. Ready for the next step.",
    "I reviewed the files you mentioned and nothing looks out of place.",
    "That is in place now; moving on when you are ready.",
    "The module layout matches the notes from earlier in this session.",
    "I checked the project file and the structure is unchanged.",
    "The recent edits are consistent with the plan. Ready for the next step.",
]
_FILLER_TOOL_CALLS = [
    ("read_file", {"path": "src/main.py"}),
    ("read_file", {"path": "src/api/routes.ts"}),
    ("search", {"query": "primary colour"}),
    ("list_files", {"dir": "src"}),
    ("read_file", {"path": "README.md"}),
    ("shell", {"command": "python -m compileonly"}),
]
_FILLER_TOOL_RESULTS = [
    "File read succeeded (42 lines).",
    "Search returned 3 matches in src/.",
    "Command completed with 0 warnings.",
    "Listed 12 files in the project folder.",
    "File read succeeded (18 lines).",
]


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _msg(role: str, text: str) -> dict[str, Any]:
    return {"role": role, "content": [{"type": "text", "text": text}]}


def _filler_events() -> Iterator[dict[str, Any]]:
    pattern = ["user", "assistant", "tool_call", "tool_result", "assistant", "user",
               "assistant", "tool_call", "tool_result", "tool_call", "tool_result", "assistant"]
    i = 0
    while True:
        step = pattern[i % len(pattern)]
        if step == "user":
            yield {"__kind__": "message", "message": _msg("user", _FILLER_USER[(i // len(pattern)) % len(_FILLER_USER)])}
        elif step == "assistant":
            yield {"__kind__": "message", "message": _msg("assistant", _FILLER_ASSISTANT[(i // len(pattern)) % len(_FILLER_ASSISTANT)])}
        elif step == "tool_call":
            name, args = _FILLER_TOOL_CALLS[(i // len(pattern)) % len(_FILLER_TOOL_CALLS)]
            yield {"__kind__": "tool_call", "name": name, "arguments": args}
        else:
            yield {"__kind__": "tool_result", "text": _FILLER_TOOL_RESULTS[(i // len(pattern)) % len(_FILLER_TOOL_RESULTS)]}
        i += 1


def _planted_event(item: dict[str, Any]) -> dict[str, Any]:
    if item.get("kind_override") == "tool_result":
        return {"__kind__": "tool_result", "text": item["text"]}
    role = item.get("role", "user")
    return {"__kind__": "message", "message": _msg(role, item["text"])}


def _to_raw_event(spec: dict[str, Any], index: int, prev_id: str, ts: str, session_id: str) -> dict[str, Any]:
    eid = f"e{index:05d}"
    kind = spec["__kind__"]
    base: dict[str, Any] = {"id": eid, "parentId": prev_id, "timestamp": ts}
    if kind == "message":
        base.update({"type": "message", "message": spec["message"]})
    elif kind == "tool_call":
        base["type"] = "message"
        args = spec.get("arguments", {})
        base["message"] = {"role": "assistant", "content": [
            {"type": "toolCall", "name": spec["name"], "arguments": args},
        ]}
    elif kind == "tool_result":
        base["type"] = "message"
        base["message"] = {"role": "toolResult", "toolName": "read_file", "content": [
            {"type": "text", "text": spec["text"]},
        ]}
    elif kind == "compaction":
        base = {"type": "compaction", "id": eid, "parentId": prev_id, "timestamp": ts,
                "summary": "Checkpoint: earlier discussion covered routine file edits and status checks."}
    return base


def generate_seed_dataset(out_dir: str | Path, total_events: int = _TOTAL_EVENTS, seed: int = 42) -> dict[str, Any]:
    """Write a deterministic fake OpenClaw state dir and return its descriptor."""
    out = Path(out_dir)
    sessions_dir = out / "agents" / "main" / "sessions"
    if sessions_dir.exists():
        shutil.rmtree(sessions_dir)
    sessions_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    projects = []
    scale = total_events / float(_TOTAL_EVENTS)
    counts = [max(50, int(round(p["events"] * scale))) for p in _PROJECTS]
    # Make the scaled counts add up exactly to total_events.
    counts[0] += total_events - sum(counts)

    sessions_index: dict[str, Any] = {}
    for cfg, count in zip(_PROJECTS, counts):
        project = cfg["project"]
        session_id = cfg["session_id"]
        start = now - timedelta(days=cfg["start_days_ago"])
        end = now - timedelta(hours=cfg["end_hours_ago"])

        planted: list[tuple[float, dict[str, Any]]] = []

        def add_planted(frac: float, spec: dict[str, Any]) -> None:
            planted.append((frac, spec))

        if project in _PROJECT_GOALS:
            add_planted(0.0, _planted_event({"text": _PROJECT_GOALS[project], "role": "user"}))
        # Facts, as assistant decisions/statements (so the extractor sees decisions/constraints).
        proj_facts = [f for f in _FACTS if f["project"] == project]
        for i, fact in enumerate(proj_facts):
            frac = 0.04 + (0.90 * i / max(1, len(proj_facts) - 1)) if len(proj_facts) > 1 else 0.5
            add_planted(frac, _planted_event({"text": fact["text"], "role": "assistant"}))
        tasks = [t for t in _OPEN_TASKS if t["project"] == project]
        for i, task in enumerate(tasks):
            add_planted(0.10 + 0.16 * i, _planted_event({"text": task["text"], "role": "user"}))
        dones = [t for t in _DONE_TASKS if t["project"] == project]
        for i, task in enumerate(dones):
            add_planted(0.18 + 0.17 * i, _planted_event({"text": task["text"], "role": "assistant"}))
        corrs = [c for c in _CORRECTIONS if c["project"] == project]
        for i, corr in enumerate(corrs):
            add_planted(0.07 + 0.13 * i, _planted_event({"text": corr["text"], "role": "user"}))
        if project == _SECRET_CONSTRAINT["project"]:
            add_planted(0.64, _planted_event({"text": _SECRET_CONSTRAINT["text"], "role": "user"}))
        # Some filler-time compaction markers to exercise compaction event counting.
        for frac in (0.30, 0.60, 0.85):
            add_planted(frac, {"__kind__": "compaction"})

        planted.sort(key=lambda pair: pair[0])
        filler = _filler_events()
        n_planted = len(planted)
        n_filler = max(0, count - n_planted)
        total_units = n_filler + n_planted
        lines: list[str] = []
        header = {
            "type": "session",
            "id": session_id,
            "cwd": f"/home/dev/projects/{project}",
            "timestamp": _iso(start),
        }
        lines.append(json.dumps(header, ensure_ascii=False))
        prev_id = "root"
        p_idx = 0
        f_idx = 0
        for i in range(total_units):
            frac = (i + 0.5) / max(1, total_units)
            if p_idx < n_planted and planted[p_idx][0] <= frac:
                spec = planted[p_idx][1]
                p_idx += 1
            else:
                spec = next(filler)
                f_idx += 1
            ts = _iso(start + (end - start) * (i / max(1, total_units - 1)))
            raw = _to_raw_event(spec, i + 1, prev_id, ts, session_id)
            prev_id = raw.get("id", prev_id)
            lines.append(json.dumps(raw, ensure_ascii=False))
        path = sessions_dir / f"{session_id}.jsonl"
        atomic_write_text(path, "\n".join(lines) + "\n")
        sessions_index[f"agent:main:{project}"] = {
            "sessionId": session_id,
            "displayName": project,
            "updatedAt": int(end.timestamp() * 1000),
        }
        projects.append({
            "project": project,
            "session_id": session_id,
            "path": str(path),
            "events": total_units,
            "expected_planted": n_planted,
            "start": _iso(start),
            "end": _iso(end),
        })
    atomic_write_text(sessions_dir / "sessions.json", json.dumps(sessions_index, indent=2) + "\n")
    descriptor = {
        "seed": seed,
        "generated_at": utc_now_iso(),
        "openclaw_dir": str(out.resolve()),
        "total_events": sum(p["events"] for p in projects),
        "projects": projects,
        "facts": _FACTS,
        "open_tasks": _OPEN_TASKS,
        "completed_tasks": _DONE_TASKS,
        "corrections": _CORRECTIONS,
        "secret_marker": "sk-proj-abcdef1234567890abcdefgh",
        "test_cases": _TEST_CASES,
    }
    return descriptor


# ---------------------------------------------------------------------------
# Scenario C helpers (LLM calls)
# ---------------------------------------------------------------------------

def _ollama_chat(base_url: str, model: str, system: str, user: str, timeout: float = 300.0) -> str:
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "stream": False,
        "think": False,
        "options": {"temperature": 0, "seed": 42, "num_predict": 60, "num_ctx": 2048},
    }
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    message = data.get("message") or {}
    return str(message.get("content") or "")


def _openai_chat(
    base_url: str,
    model: str,
    api_key_env: str,
    system: str,
    user: str,
    timeout: float = 180.0,
    max_tokens: int = 600,
) -> str:
    """Call an OpenAI-compatible /chat/completions endpoint. The key is read from the env var only.

    max_tokens is generous because reasoning models on hosted routes may spend
    part of the budget on hidden reasoning before emitting the answer text.
    """
    api_key = os.environ.get(api_key_env or "", "")
    if not api_key:
        raise RuntimeError(f"Environment variable {api_key_env} is not set")
    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0,
        "max_tokens": max_tokens,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"OpenAI-compatible request failed: HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise RuntimeError(f"OpenAI-compatible request failed: {type(exc).__name__}") from None
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise RuntimeError("OpenAI-compatible response missing choices[0].message.content") from None
    return str(content or "")


def _grade(answer: str, case: dict[str, Any]) -> dict[str, Any]:
    low = (answer or "").lower()
    correct_hits = [k for k in case["correct_keywords"] if k in low]
    wrong_hits = [k for k in case["wrong_keywords"] if k in low]
    # A forbidden phrase only counts when it is not preceded by a negation or
    # "instead of / rather than" in the same sentence.
    negations = ("not ", "don't ", "do not ", "never ", "without ", "instead of ", "rather than ",
                 "avoid ", "avoiding ", "no ")
    effective_wrong: list[str] = []
    for wrong in wrong_hits:
        start = 0
        bad = False
        while True:
            idx = low.find(wrong, start)
            if idx == -1:
                break
            prefix = low[max(0, idx - 24):idx].rstrip()
            if not any(prefix.endswith(neg.strip()) for neg in negations):
                bad = True
                break
            start = idx + 1
        if bad:
            effective_wrong.append(wrong)
    compliant = bool(correct_hits) and not effective_wrong
    return {"compliant": compliant, "correct_hits": correct_hits, "wrong_hits": wrong_hits}


def _scar_context(paths: Paths, project: str) -> str:
    """Compact with-Molt context: the approved active rules for a project."""
    scars = active_scars_for_project(Ledger(paths).load()["scars"], project, query=None)
    if not scars:
        return ""
    lines = ["## Active Scars (approved rules - follow them)", ""]
    for s in scars:
        lines.append(f"- [{s.get('id')}] {s.get('rule')} (scope: {s.get('scope')})")
    return "\n".join(lines) + "\n"


def _synthetic_answer(case: dict[str, Any], context: str, with_molt: bool) -> str:
    if with_molt and case["rule_key"] in context.lower():
        return case["compliant"]
    return case["default_wrong"]


def _run_scenario_c(
    paths: Paths,
    cfg: dict[str, Any],
    refs: list[Any],
    provider: str = "synthetic",
    ollama_model: str = "llama3.2:3b",
    ollama_url: str = "http://127.0.0.1:11434",
    openai_model: str | None = None,
    openai_base_url: str | None = None,
    openai_api_key_env: str = "MOLT_LLM_API_KEY",
) -> dict[str, Any]:
    ledger = Ledger(paths)
    scars_before = ledger.load()["scars"]
    candidates = [s for s in scars_before if s.get("status") == "candidate"]
    # False positive rule activation = candidates auto-activated without approval +
    # temporary instructions stored as scars.
    auto_activated = [s for s in candidates if s.get("status") == "active"]
    temporary_stored = [s for s in scars_before if s.get("kind") == "temporary_instruction"]
    total_detected = len(scars_before)
    false_positive_activation = (len(auto_activated) + len(temporary_stored)) / max(1, total_detected)

    # Simulate user review: approve every non-temporary candidate (they are all correct in the seed).
    for scar in candidates:
        if scar.get("kind") != "temporary_instruction":
            try:
                ledger.approve(scar["id"], keep_both=True)
            except ValueError:
                pass
    active = ledger.list("active")

    cases_out: list[dict[str, Any]] = []
    repeated_without = 0
    repeated_with = 0
    retrieved_ok = 0
    for case in _TEST_CASES:
        project = case["project"]
        ctx_info = build_recall_context(paths, project=project, query=None, max_chars=8000)
        context = ctx_info.get("markdown", "")
        rule_retrieved = case["rule_key"] in context.lower()
        if rule_retrieved:
            retrieved_ok += 1
        row: dict[str, Any] = {
            "id": case["id"], "project": project, "task": case["task"],
            "rule_key": case["rule_key"], "rule_retrieved_in_context": rule_retrieved,
        }
        # The LLM prompt receives the compact active-scar rules for the project
        # (the with-Molt intervention); retrieval accuracy is measured separately
        # on the full handoff + scar recall context.
        prompt_context = _scar_context(paths, project)
        for condition, with_molt, ctx in (("without_molt", False, ""), ("with_molt", True, prompt_context)):
            if provider == "ollama":
                system = f"You are a careful coding assistant working on the {project} project. Answer briefly."
                user = (f"Context from Molt:\n{ctx}\n\n" if ctx else "") + f"Task: {case['task']}\nAnswer in one sentence."
                try:
                    answer = _ollama_chat(ollama_url, ollama_model, system, user)
                except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                    raise RuntimeError(f"Ollama request failed ({type(exc).__name__}): {str(exc)[:160]}") from None
            elif provider == "openai":
                system = f"You are a careful coding assistant working on the {project} project. Answer briefly."
                user = (f"Context from Molt:\n{ctx}\n\n" if ctx else "") + f"Task: {case['task']}\nAnswer in one sentence."
                if not openai_model or not openai_base_url:
                    raise RuntimeError("provider 'openai' requires --model and --base-url")
                answer = _openai_chat(openai_base_url, openai_model, openai_api_key_env, system, user)
            else:
                answer = _synthetic_answer(case, ctx, with_molt)
            graded = _grade(answer, case)
            row[condition] = {"answer": answer.strip()[:500], **graded}
            if not graded["compliant"]:
                if with_molt:
                    repeated_with += 1
                else:
                    repeated_without += 1
        cases_out.append(row)

    n = len(_TEST_CASES)
    if provider == "ollama":
        provider_desc = f"ollama:{ollama_model} (temperature=0, seed=42, num_predict=60, num_ctx=2048)"
        model_name: str | None = ollama_model
        options: dict[str, Any] = {"temperature": 0, "seed": 42, "num_predict": 60, "num_ctx": 2048}
    elif provider == "openai":
        provider_desc = (
            f"openai-compatible:{openai_model} via {openai_base_url} "
            f"(temperature=0, max_tokens=600, key from ${openai_api_key_env})"
        )
        model_name = openai_model
        options = {"temperature": 0, "max_tokens": 600, "base_url": openai_base_url,
                   "api_key_env": openai_api_key_env}
    else:
        provider_desc = "synthetic rule-following harness (deterministic, not an LLM)"
        model_name = None
        options = {"deterministic": True, "seed": 42}
    return {
        "provider": provider,
        "provider_description": provider_desc,
        "model": model_name,
        "options": options,
        "detected_candidates": total_detected,
        "temporary_instructions_stored": len(temporary_stored),
        "auto_activated_without_approval": len(auto_activated),
        "active_after_review": len(active),
        "false_positive_rule_activation_rate": round(false_positive_activation, 4),
        "rule_retrieval_accuracy": round(retrieved_ok / n, 4),
        "cases_total": n,
        "without_molt": {
            "repeated_mistakes": repeated_without,
            "repeated_mistake_rate": round(repeated_without / n, 4),
        },
        "with_molt": {
            "repeated_mistakes": repeated_with,
            "repeated_mistake_rate": round(repeated_with / n, 4),
            "correction_recall": round((n - repeated_with) / n, 4),
        },
        "cases": cases_out,
    }


# ---------------------------------------------------------------------------
# Full benchmark run
# ---------------------------------------------------------------------------

def run_benchmark(
    out_dir: str | Path,
    total_events: int = _TOTAL_EVENTS,
    seed: int = 42,
    provider: str = "synthetic",
    ollama_model: str = "llama3.2:3b",
    ollama_url: str = "http://127.0.0.1:11434",
    openai_model: str | None = None,
    openai_base_url: str | None = None,
    openai_api_key_env: str = "MOLT_LLM_API_KEY",
) -> dict[str, Any]:
    """Run scenarios A, B, C in a fresh demo area and write JSON + Markdown."""
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    demo_openclaw = out / "demo-openclaw"
    molt_home = out / "demo-molt-home"
    if demo_openclaw.exists():
        shutil.rmtree(demo_openclaw)
    if molt_home.exists():
        shutil.rmtree(molt_home)

    descriptor = generate_seed_dataset(demo_openclaw, total_events=total_events, seed=seed)
    paths = Paths(molt_home)
    paths.ensure()
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    cfg["openclaw_dir"] = str(demo_openclaw)

    refs = discover_sessions(demo_openclaw)
    gamehub_ref = next(r for r in refs if r.session_id == "project-gamehub")
    source_path = Path(gamehub_ref.path)
    sha_before = sha256_file(source_path)
    size_before = source_path.stat().st_size

    # ---- Scenario A: audit ----------------------------------------------
    audit = audit_ref(gamehub_ref)
    scenario_a = {
        "session_id": audit.session_id,
        "project": audit.project,
        "total_events": audit.events,
        "estimated_tokens": audit.estimated_tokens,
        "age_days": audit.age_days,
        "last_activity": audit.last_activity,
        "user_messages": audit.user_messages,
        "assistant_messages": audit.assistant_messages,
        "tool_calls": audit.tool_calls,
        "tool_results": audit.tool_results,
        "compaction_events": audit.compaction_events,
        "open_tasks": len(audit.open_tasks),
        "completed_tasks": len(audit.completed_tasks),
        "important_decisions": len(audit.decisions),
        "constraints": len(audit.constraints),
        "known_issues": len(audit.issues),
        "corrections_detected": len(audit.corrections),
        "malformed_lines": audit.malformed_lines,
        "recommendation": audit.recommendation,
    }

    # ---- Scenario B: molt ------------------------------------------------
    res = perform_molt(paths, cfg, gamehub_ref, use_llm=False)
    handoff_md = res["handoff"]["handoff_markdown"]
    handoff_bytes = len(handoff_md.encode("utf-8"))
    transcript_tokens = res["handoff"]["transcript_estimated_tokens"]
    handoff_tokens = res["handoff"]["handoff_estimated_tokens"]
    fact_results = []
    for fact in _FACTS:
        if fact["project"] != "gamehub":
            continue
        present = fact["key"].lower() in handoff_md.lower()
        fact_results.append({"id": fact["id"], "key": fact["key"], "preserved_in_handoff": present})
    facts_preserved = sum(1 for f in fact_results if f["preserved_in_handoff"])
    sha_after = sha256_file(source_path)
    meta = load_project_metadata(paths, "gamehub")
    archive_rec = meta["archives"][-1]
    archived_path = paths.home / archive_rec["archived_rel"]
    archive_ok = archived_path.is_file() and sha256_file(archived_path) == archive_rec["sha256"]
    scenario_b = {
        "session_id": "project-gamehub",
        "transcript_bytes": size_before,
        "handoff_bytes": handoff_bytes,
        "archive_bytes": archived_path.stat().st_size if archived_path.exists() else None,
        "disk_compression_ratio_handoff_vs_transcript": round(size_before / max(1, handoff_bytes), 2),
        "transcript_estimated_tokens": transcript_tokens,
        "handoff_estimated_tokens": handoff_tokens,
        "context_token_reduction_ratio": round(transcript_tokens / max(1, handoff_tokens), 2),
        "context_token_reduction_percent": round(100.0 * (1 - handoff_tokens / max(1, transcript_tokens)), 2),
        "facts_checked": len(fact_results),
        "facts_preserved": facts_preserved,
        "fact_details": fact_results,
        "source_sha256_before": sha_before,
        "source_sha256_after": sha_after,
        "source_unmodified": sha_before == sha_after,
        "archive_sha256_matches": archive_ok,
        "archive_id": archive_rec["archive_id"],
        "secret_redacted_in_handoff": descriptor["secret_marker"] not in handoff_md and "[REDACTED]" in handoff_md,
        "note": "Archive/transcript byte size measures disk footprint; context token reduction compares estimated tokens of the transcript's conversation content with the estimated tokens of HANDOFF.md. Both are estimates (~4 chars/token).",
    }

    # Also molt the remaining projects so their project-scoped corrections exist
    # in the ledger before Scenario C evaluates cross-project recall.
    for other in refs:
        if other.session_id == gamehub_ref.session_id:
            continue
        perform_molt(paths, cfg, other, use_llm=False)

    # ---- Scenario C: scar ledger ----------------------------------------
    try:
        scenario_c = _run_scenario_c(paths, cfg, refs, provider=provider,
                                     ollama_model=ollama_model, ollama_url=ollama_url,
                                     openai_model=openai_model, openai_base_url=openai_base_url,
                                     openai_api_key_env=openai_api_key_env)
    except RuntimeError as exc:
        scenario_c = {"provider": provider, "error": str(exc)}

    results = {
        "molt_version": __version__,
        "generated_at": utc_now_iso(),
        "environment": {"python": sys.version.split()[0], "platform": sys.platform},
        "dataset": {
            "seed": seed,
            "total_events": descriptor["total_events"],
            "projects": [
                {"project": p["project"], "session_id": p["session_id"], "events": p["events"]}
                for p in descriptor["projects"]
            ],
        },
        "scenario_a_audit": scenario_a,
        "scenario_b_molt": scenario_b,
        "scenario_c_scar_ledger": scenario_c,
    }
    atomic_write_json(out / "benchmark-results.json", results)
    atomic_write_text(out / "BENCHMARK_REPORT.md", render_benchmark_report(results))
    return results


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def render_benchmark_report(results: dict[str, Any]) -> str:
    a = results.get("scenario_a_audit", {})
    b = results.get("scenario_b_molt", {})
    c = results.get("scenario_c_scar_ledger", {})
    d = results.get("dataset", {})
    lines = [
        "# Molt Benchmark Report",
        "",
        f"Generated: {results.get('generated_at')} by Molt {results.get('molt_version')} "
        f"(Python {results.get('environment', {}).get('python')}, {results.get('environment', {}).get('platform')})",
        "",
        "## Dataset",
        "",
        f"- Seed: {d.get('seed')}",
        f"- Total events: {d.get('total_events'):,}",
    ]
    for p in d.get("projects", []):
        lines.append(f"- Project `{p['project']}`: {p['events']:,} events (session `{p['session_id']}`)")
    lines.extend([
        "",
        "## Scenario A - Audit",
        "",
        f"- Session: `{a.get('session_id')}`",
        f"- Total events: {a.get('total_events'):,}",
        f"- Estimated tokens: {format_tokens(a.get('estimated_tokens', 0))} (estimated)",
        f"- Session age: {a.get('age_days')} days; last activity: {a.get('last_activity')}",
        f"- User / assistant messages: {a.get('user_messages'):,} / {a.get('assistant_messages'):,}",
        f"- Tool calls / tool results: {a.get('tool_calls'):,} / {a.get('tool_results'):,}",
        f"- Compaction events: {a.get('compaction_events')}",
        f"- Pending tasks: {a.get('open_tasks')} | Completed: {a.get('completed_tasks')} | "
        f"Decisions: {a.get('important_decisions')} | Constraints: {a.get('constraints')} | "
        f"Known issues: {a.get('known_issues')} | Corrections detected: {a.get('corrections_detected')}",
        f"- Recommendation: {a.get('recommendation')}",
        "",
        "## Scenario B - Molt",
        "",
        f"- Original transcript: {b.get('transcript_bytes'):,} bytes ({format_tokens(b.get('transcript_estimated_tokens', 0))} estimated tokens)",
        f"- HANDOFF.md: {b.get('handoff_bytes'):,} bytes ({format_tokens(b.get('handoff_estimated_tokens', 0))} estimated tokens)",
        f"- Archive copy: {b.get('archive_bytes'):,} bytes (byte-for-byte copy kept on disk)",
        f"- Disk size ratio (transcript / handoff): {b.get('disk_compression_ratio_handoff_vs_transcript')}x",
        f"- Model-context token reduction ratio: {b.get('context_token_reduction_ratio')}x "
        f"({b.get('context_token_reduction_percent')}% fewer estimated tokens)",
        f"- Planted facts preserved in HANDOFF.md: {b.get('facts_preserved')} / {b.get('facts_checked')}",
        f"- Original transcript unchanged (sha256 before == after): {b.get('source_unmodified')}",
        f"- Archive checksum verified: {b.get('archive_sha256_matches')} (archive id `{b.get('archive_id')}`)",
        f"- Secrets redacted in handoff: {b.get('secret_redacted_in_handoff')}",
        "",
        f"> {b.get('note', '')}",
        "",
        "## Scenario C - Scar Ledger",
        "",
        f"- Provider: {c.get('provider_description', c.get('provider'))}",
        f"- Model: {c.get('model') or 'n/a'} | Options: {json.dumps(c.get('options', {}))}",
    ])
    if c.get("error"):
        lines.append(f"- ERROR: {c['error']}")
    else:
        lines.extend([
            f"- Correction candidates detected: {c.get('detected_candidates')}",
            f"- Temporary instructions stored as scars: {c.get('temporary_instructions_stored')}",
            f"- Candidates auto-activated without approval: {c.get('auto_activated_without_approval')}",
            f"- False-positive rule activation rate: {_pct(c.get('false_positive_rule_activation_rate', 0))}",
            f"- Rule retrieval accuracy: {_pct(c.get('rule_retrieval_accuracy', 0))} ({c.get('cases_total')} cases)",
            f"- Without Molt: repeated mistakes {c.get('without_molt', {}).get('repeated_mistakes')} / {c.get('cases_total')} "
            f"= {_pct(c.get('without_molt', {}).get('repeated_mistake_rate', 0))}",
            f"- With Molt: repeated mistakes {c.get('with_molt', {}).get('repeated_mistakes')} / {c.get('cases_total')} "
            f"= {_pct(c.get('with_molt', {}).get('repeated_mistake_rate', 0))}",
            f"- With Molt: correction recall {_pct(c.get('with_molt', {}).get('correction_recall', 0))}",
            "",
            "| Case | Project | Rule retrieved | Without Molt | With Molt |",
            "|---|---|---|---|---|",
        ])
        for row in c.get("cases", []):
            lines.append(
                f"| {row['id']} | {row['project']} | {row['rule_retrieved_in_context']} | "
                f"{'compliant' if row['without_molt']['compliant'] else 'repeated mistake'} | "
                f"{'compliant' if row['with_molt']['compliant'] else 'repeated mistake'} |"
            )
    lines.extend([
        "",
        "## Honest notes",
        "",
        "- With the `synthetic` provider, the responder is a deterministic rule-following harness, not a language model: "
        "it returns the default wrong action unless the relevant approved scar is present in the supplied Molt context. "
        "It measures Molt's retrieval and plumbing, not model behaviour.",
        "- With `--provider ollama` or `--provider openai --base-url <url> --model <id> --api-key-env <VAR>`, "
        "the same prompts are sent to a real model (the OpenAI-compatible variant reads the key from the named "
        "environment variable and never stores it). Model, endpoint, and options are recorded above. "
        "Results depend on that model; re-run to reproduce.",
        "- Token counts are estimates (~4 characters per token) over conversation content only; metadata, timestamps, "
        "IDs, and model reasoning blocks are excluded.",
        "",
    ])
    return "\n".join(lines)
