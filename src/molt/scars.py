"""Scar ledger: persistent behavioural rules learned from user corrections.

A *scar* is one rule with provenance.  Detected corrections start as
``candidate`` and are never activated automatically; the user must approve them
(``molt scars review``).  Every change is appended to ``scars/history.jsonl``.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .config import Paths, slugify
from .storage import append_jsonl, atomic_write_json, file_lock, utc_now_iso

# ---------------------------------------------------------------------------
# Correction detection
# ---------------------------------------------------------------------------

CORRECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("no_dont", re.compile(r"\bno[,.!;]?\s+(?:please\s+)?don'?t\b", re.I)),
    ("do_not", re.compile(
        r"\b(?:do not|don'?t)\s+(?:ever\s+)?(?:use|do|modify|touch|delete|remove|install|change|add|"
        r"rewrite|commit|push|include|write|assume|hardcode|break|overwrite|create|edit|rename|move)\b", re.I)),
    ("already_told", re.compile(r"\bi\s+(?:already\s+)?told\s+you\b", re.I)),
    ("same_mistake", re.compile(r"\b(?:you\s+)?(?:made|repeated)\s+the\s+same\s+mistake\b|\bsame mistake again\b", re.I)),
    ("not_what_asked", re.compile(r"\bthat'?s\s+not\s+what\s+i\s+(?:asked|wanted|meant)\b", re.I)),
    ("stop_doing", re.compile(
        r"\bstop\s+(?:doing|using|rewriting|adding|changing|installing|touching|deleting|assuming|asking)\b", re.I)),
    ("instead_of", re.compile(r"\binstead of\b.+\b(?:use|do|prefer|want|try|keep)\b", re.I)),
    ("remember_always", re.compile(
        r"\bremember[,:]?\s+(?:to\s+)?always\b|\balways\s+(?:use|run|check|write|include|ask|keep|prefer|verify)\b", re.I)),
    ("never", re.compile(
        r"\bnever\s+(?:use|do|modify|touch|delete|remove|install|change|add|rewrite|commit|push|include|write|"
        r"assume|hardcode|break|overwrite|create|edit|mention|send|store|log|commit)\b|\bnever\s+again\b", re.I)),
    ("why_did_you", re.compile(r"\bwhy\s+did\s+you\s+(?:use|do|add|change|delete|install|rewrite)\b", re.I)),
    ("i_said", re.compile(r"\bi\s+said\s+(?:to\s+)?(?:use|do|not|don'?t|never)\b", re.I)),
]

_TEMPORARY_RE = re.compile(
    r"\b(for now|for this demo|this time only|just this once|today only|temporarily|until further notice|"
    r"for the rest of this session|right now)\b", re.I)

_PROJECT_RE = re.compile(
    r"\b(this project|this repo|this repository|this codebase|this app|this site|this api|this service|"
    r"in this project|in this repo|in the repo|our project|in this codebase)\b", re.I)

_PERMANENT_RE = re.compile(
    r"\b(never|always|from now on|remember|i already told you|i told you|same mistake|again)\b", re.I)

_CATEGORY_KEYWORDS: list[tuple[str, re.Pattern[str]]] = [
    ("database", re.compile(r"\b(sql server|sql\b|postgres(?:ql)?|mysql|mariadb|sqlite|mongodb|mongo|database|db\b|redis|schema|migration)\b", re.I)),
    ("dependencies", re.compile(r"\b(dependenc(?:y|ies)|packages?|librar(?:y|ies)|npm|pip|install|node_modules|requirements)\b", re.I)),
    ("api-contract", re.compile(r"\b(api contract|api|endpoint|request|response|payload|graphql|rest|breaking change|status code)\b", re.I)),
    ("security", re.compile(r"\b(secret|secrets|credential|credentials|password|token|api key|permission|auth|authentication|encrypt)\b", re.I)),
    ("files-and-data", re.compile(r"\b(delete|files?\b|backups?|original|overwrite|archive|transcript|data loss)\b", re.I)),
    ("git", re.compile(r"\b(git|commit|commits|branch|merge|rebase|push|pull request|pr\b)\b", re.I)),
    ("testing", re.compile(r"\b(tests?|testing|pytest|unit test|coverage|assert)\b", re.I)),
    ("ui", re.compile(r"\b(ui|css|html|layout|theme|dark mode|component|button|font|color)\b", re.I)),
    ("architecture", re.compile(r"\b(architecture|pattern|framework|stack|microservice|monolith|design)\b", re.I)),
    ("workflow", re.compile(r"\b(always|never|before|after|whenever|every time|first|workflow|process)\b", re.I)),
    ("communication", re.compile(r"\b(explain|answer|reply|language|tone|format|concise|markdown|pdf)\b", re.I)),
]

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'`])|\n+")


def split_sentences(text: str) -> list[str]:
    out: list[str] = []
    for part in _SENTENCE_SPLIT.split(text or ""):
        s = part.strip()
        if s:
            out.append(s)
    return out


def detect_pattern_names(sentence: str) -> list[str]:
    return [name for name, rx in CORRECTION_PATTERNS if rx.search(sentence)]


def classify_category(text: str) -> str:
    for category, rx in _CATEGORY_KEYWORDS:
        if rx.search(text):
            return category
    return "general"


def classify_kind(text: str, project: str | None) -> tuple[str, str, str]:
    """Return (kind, scope, confidence) for a correction sentence."""
    confidence = "high" if re.search(
        r"\b(never|always|i already told you|i told you|same mistake|no[,.]?\s+don'?t|from now on)\b", text, re.I
    ) else "medium"
    if _TEMPORARY_RE.search(text):
        return "temporary_instruction", (f"project:{project}" if project else "global"), confidence
    mentions_project = bool(_PROJECT_RE.search(text)) or bool(
        re.search(r"\b[\w-]+\.(?:py|ts|tsx|js|jsx|md|json|sql|css|html|yml|yaml)\b|(?:src|tests?)/", text)
    )
    if mentions_project and project:
        return "project_constraint", f"project:{project}", confidence
    if _PERMANENT_RE.search(text):
        if project and re.search(r"\b(api contract|this project|this repo)\b", text, re.I):
            return "project_constraint", f"project:{project}", confidence
        return "permanent_rule", "global", confidence
    return "user_preference", (f"project:{project}" if mentions_project and project else "global"), confidence


_RULE_PREFIXES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^\s*(?:no[,.;!:]?\s+)+", re.I), ""),
    (re.compile(r"^\s*(?:please|hey|ok(?:ay)?|well|hmm+|actually|listen|look)[,;:]?\s+", re.I), ""),
    (re.compile(r"^\s*i\s+(?:already\s+)?told\s+you(?:\s+that)?(?:\s+to)?\s+", re.I), ""),
    (re.compile(r"^\s*i\s+said(?:\s+to)?\s+", re.I), ""),
    (re.compile(r"^\s*remember[,:]?\s+(?:to\s+)?always\s+", re.I), "Always "),
    (re.compile(r"^\s*remember[,:]?\s+(?:to\s+)?never\s+", re.I), "Never "),
    (re.compile(r"^\s*remember[,:]?\s+(?:to\s+)?", re.I), ""),
    (re.compile(r"^\s*from now on[,:]?\s+", re.I), ""),
]


def to_rule(sentence: str) -> str:
    rule = sentence.strip()
    for _ in range(4):
        before = rule
        for rx, replacement in _RULE_PREFIXES:
            new = rx.sub(replacement, rule)
            if new != rule:
                rule = new.strip()
        if rule == before:
            break
    rule = re.sub(r"\s+", " ", rule).strip(" -–—\t")
    if not rule:
        rule = sentence.strip()
    if rule[0].islower():
        rule = rule[0].upper() + rule[1:]
    if not rule.endswith((".", "!", "?")):
        rule += "."
    return rule[:240]


def detect_corrections(
    events: Iterable[Any],
    session_id: str,
    project: str | None,
    created_at: str | None = None,
) -> list[dict[str, Any]]:
    """Find user corrections in transcript entries and return candidate scars."""
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()
    fallback_date = created_at or utc_now_iso()
    for entry in events:
        if getattr(entry, "kind", None) != "user_message":
            continue
        text = getattr(entry, "text", "") or ""
        if not text:
            continue
        sentences = split_sentences(text)
        for idx, sentence in enumerate(sentences):
            names = detect_pattern_names(sentence)
            if not names:
                continue
            # Skip questions that are not corrections ("why did you..." is kept, pure questions are not).
            full = sentence
            if idx + 1 < len(sentences) and re.match(
                r"^(?:instead\b|use\b|do\b|don'?t\b|never\b|always\b|only\b|i\s+(?:want|need|prefer|would like|mean)\b|"
                r"please\s+use\b|should\b|it\s+should\b|we\s+(?:use|want|need)\b|make\s+it\b|keep\b|prefer\b|rather\b)",
                sentences[idx + 1], re.I,
            ):
                # Keep the follow-up sentence when it states the desired behaviour
                # ("No, don't use SQL Server. I want PostgreSQL support too.").
                full = f"{sentence} {sentences[idx + 1]}"
            rule = to_rule(full)
            norm = normalise_rule(rule)
            if norm in seen or len(norm) < 8:
                continue
            seen.add(norm)
            kind, scope, confidence = classify_kind(full, project)
            candidates.append({
                "rule": rule,
                "original_correction": full[:500],
                "category": classify_category(full),
                "scope": scope,
                "kind": kind,
                "source_session": session_id,
                "source_event_id": getattr(entry, "entry_id", None),
                "created_at": getattr(entry, "timestamp", None) or fallback_date,
                "confidence": confidence,
                "status": "candidate",
                "violations": 0,
                "last_violation_date": None,
                "patterns": names,
            })
    return candidates


# ---------------------------------------------------------------------------
# Duplicate detection
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_DUP_STOP = {"the", "a", "an", "to", "of", "and", "or", "in", "on", "for", "is", "it", "this", "that", "be", "with"}


def _tokens(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.findall((text or "").lower()) if len(t) > 1 and t not in _DUP_STOP}


def normalise_rule(rule: str) -> str:
    return " ".join(_TOKEN_RE.findall((rule or "").lower()))


def similarity(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def find_duplicate(scars: Iterable[dict[str, Any]], rule: str, threshold: float = 0.85) -> dict[str, Any] | None:
    target_norm = normalise_rule(rule)
    for scar in scars:
        if scar.get("status") == "rejected":
            continue
        if normalise_rule(scar.get("rule", "")) == target_norm:
            return scar
        if similarity(scar.get("rule", ""), rule) >= threshold:
            return scar
    return None


def find_rejected_match(scars: Iterable[dict[str, Any]], rule: str, threshold: float = 0.85) -> dict[str, Any] | None:
    """Find an earlier rejected scar with the same or near-identical rule text."""
    target_norm = normalise_rule(rule)
    for scar in scars:
        if scar.get("status") != "rejected":
            continue
        if normalise_rule(scar.get("rule", "")) == target_norm:
            return scar
        if similarity(scar.get("rule", ""), rule) >= threshold:
            return scar
    return None


def scopes_overlap(a: str | None, b: str | None) -> bool:
    a, b = a or "global", b or "global"
    return a == b or a == "global" or b == "global"


def conflicting_scars(scars: Iterable[dict[str, Any]], candidate: dict[str, Any]) -> list[dict[str, Any]]:
    """Active scars in the same category whose scope overlaps the candidate's."""
    out = [
        s for s in scars
        if s.get("id") != candidate.get("id")
        and s.get("status") == "active"
        and s.get("category") == candidate.get("category")
        and scopes_overlap(s.get("scope"), candidate.get("scope"))
    ]
    out.sort(key=lambda s: str(s.get("id", "")))
    return out


class ScarConflictError(ValueError):
    """Raised when approving a candidate that overlaps an active rule in its category."""

    def __init__(self, scar: dict[str, Any], conflicts: list[dict[str, Any]]):
        self.scar = scar
        self.conflicts = conflicts
        super().__init__(self._message(scar, conflicts))

    @staticmethod
    def _message(scar: dict[str, Any], conflicts: list[dict[str, Any]]) -> str:
        lines = [
            f"{scar['id']} conflicts with active scar(s) in the same category ({scar.get('category')}):"
        ]
        for s in conflicts + [scar]:
            lines.append(f"  {s['id']:<9} {str(s.get('scope', 'global')):<18} {s.get('rule', '')}")
        lines.append("Nothing changed. Choose:")
        first = conflicts[0]["id"]
        lines.append(f"  molt scars approve {scar['id']} --supersedes {first}               deactivate old everywhere")
        lines.append(f"  molt scars approve {scar['id']} --supersedes {first} --scope-only  old stays active outside its project")
        lines.append(f"  molt scars approve {scar['id']} --keep-both")
        return "\n".join(lines)


def _shadow_map(active_scars: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Map superseded scar id -> the applicable active scar that supersedes it."""
    active = [s for s in active_scars if s.get("status") == "active"]
    ids = {s.get("id") for s in active}
    out: dict[str, dict[str, Any]] = {}
    for scar in active:
        target = scar.get("supersedes")
        if target and target in ids and target != scar.get("id"):
            out[str(target)] = scar
    return out


# ---------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------

def empty_ledger() -> dict[str, Any]:
    return {"next_id": 1, "scars": []}


class Ledger:
    """File-backed scar ledger with locking and JSONL history."""

    def __init__(self, paths: Paths):
        self.paths = paths
        self.paths.scars_dir.mkdir(parents=True, exist_ok=True)

    # --- persistence -----------------------------------------------------
    def load(self) -> dict[str, Any]:
        if not self.paths.ledger_file.exists():
            return empty_ledger()
        try:
            data = json.loads(self.paths.ledger_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return empty_ledger()
        if not isinstance(data, dict) or not isinstance(data.get("scars"), list):
            return empty_ledger()
        data.setdefault("next_id", len(data["scars"]) + 1)
        return data

    def _save(self, ledger: dict[str, Any]) -> None:
        atomic_write_json(self.paths.ledger_file, ledger)

    def _history(self, event: str, scar_id: str | None, detail: str = "", **extra: Any) -> None:
        record = {"ts": utc_now_iso(), "event": event, "scar_id": scar_id, "detail": detail}
        record.update(extra)
        append_jsonl(self.paths.scar_history_file, record)

    # --- lifecycle -------------------------------------------------------
    def add(
        self,
        rule: str,
        *,
        original_correction: str = "",
        scope: str | None = None,
        category: str | None = None,
        kind: str = "permanent_rule",
        confidence: str = "high",
        status: str = "active",
        source_session: str | None = None,
        source_event_id: str | None = None,
        created_at: str | None = None,
        allow_temporary: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        """Add a scar. Returns (scar, created). Duplicates return the existing scar."""
        rule = re.sub(r"\s+", " ", (rule or "").strip())[:240]
        if len(rule) < 4:
            raise ValueError("Rule text is too short.")
        if kind == "temporary_instruction" and not allow_temporary:
            raise ValueError("Temporary instructions are not stored as permanent scars.")
        with file_lock(self.paths.lock_file):
            ledger = self.load()
            dup = find_duplicate(ledger["scars"], rule)
            if dup is not None:
                self._history("duplicate_ignored", dup["id"], rule, existing_rule=dup["rule"])
                return dup, False
            previous_rejected = find_rejected_match(ledger["scars"], rule)
            scar_id = f"SCAR-{int(ledger['next_id']):03d}"
            ledger["next_id"] = int(ledger["next_id"]) + 1
            scar = {
                "id": scar_id,
                "rule": rule,
                "original_correction": original_correction or rule,
                "category": category or classify_category(rule),
                "scope": scope or "global",
                "kind": kind,
                "source_session": source_session,
                "source_event_id": source_event_id,
                "created_at": created_at or utc_now_iso(),
                "confidence": confidence,
                "status": status,
                "violations": 0,
                "last_violation_date": None,
            }
            if previous_rejected is not None:
                # Keep the reason it was rejected earlier visible on the fresh candidate.
                scar["previously_rejected_as"] = previous_rejected.get("id")
                scar["previously_rejected_at"] = (previous_rejected.get("rejected_at")
                                                  or previous_rejected.get("created_at"))
                if previous_rejected.get("rejected_reason"):
                    scar["previously_rejected_reason"] = previous_rejected["rejected_reason"]
            ledger["scars"].append(scar)
            self._save(ledger)
            extra: dict[str, Any] = {"status": status, "scope": scar["scope"]}
            if previous_rejected is not None:
                extra["previously_rejected_as"] = previous_rejected.get("id")
            self._history("created" if status == "active" else "candidate_detected", scar_id, rule, **extra)
            return scar, True

    def add_candidates(self, candidates: Iterable[dict[str, Any]]) -> list[tuple[dict[str, Any], bool]]:
        """Store detected corrections as candidates. Temporary instructions are skipped."""
        results: list[tuple[dict[str, Any], bool]] = []
        skipped_temporary = 0
        for cand in candidates:
            if cand.get("kind") == "temporary_instruction":
                skipped_temporary += 1
                continue
            results.append(self.add(
                cand["rule"],
                original_correction=cand.get("original_correction", ""),
                scope=cand.get("scope", "global"),
                category=cand.get("category", "general"),
                kind=cand.get("kind", "permanent_rule"),
                confidence=cand.get("confidence", "medium"),
                status="candidate",
                source_session=cand.get("source_session"),
                source_event_id=cand.get("source_event_id"),
                created_at=cand.get("created_at"),
            ))
        if skipped_temporary:
            self._history("temporary_skipped", None, f"{skipped_temporary} temporary instruction(s) not stored")
        return results

    def _transition(self, scar_id: str, allowed_from: set[str], new_status: str, event: str, detail: str = "") -> dict[str, Any]:
        with file_lock(self.paths.lock_file):
            ledger = self.load()
            scar = _find(ledger["scars"], scar_id)
            if scar is None:
                raise KeyError(f"Unknown scar id: {scar_id}")
            if scar["status"] not in allowed_from:
                raise ValueError(f"{scar_id} is '{scar['status']}', cannot {event} from that state.")
            old = scar["status"]
            scar["status"] = new_status
            self._save(ledger)
            self._history(event, scar_id, detail, previous_status=old, status=new_status)
            return scar

    def approve(
        self,
        scar_id: str,
        *,
        supersedes: str | None = None,
        scope_only: bool = False,
        keep_both: bool = False,
    ) -> dict[str, Any]:
        """Approve a candidate. Blocks on same-category active conflicts unless resolved.

        - keep_both: approve alongside the conflicting rules.
        - supersedes ID: approve and deactivate the old rule everywhere.
        - supersedes ID + scope_only: approve a project-scoped rule that overrides a
          global rule only inside that project; the old rule stays active elsewhere.
        """
        with file_lock(self.paths.lock_file):
            ledger = self.load()
            scar = _find(ledger["scars"], scar_id)
            if scar is None:
                raise KeyError(f"Unknown scar id: {scar_id}")
            if scar["status"] != "candidate":
                raise ValueError(f"{scar_id} is '{scar['status']}', cannot approve from that state.")
            if supersedes and keep_both:
                raise ValueError("Choose either --supersedes or --keep-both, not both.")
            conflicts = conflicting_scars(ledger["scars"], scar)
            if conflicts and not (supersedes or keep_both):
                raise ScarConflictError(scar, conflicts)
            target = None
            if supersedes:
                target = _find(ledger["scars"], supersedes)
                if target is None:
                    raise KeyError(f"Unknown scar id: {supersedes}")
                if target["id"] == scar["id"]:
                    raise ValueError("A scar cannot supersede itself.")
                if target.get("status") != "active":
                    raise ValueError(
                        f"{target['id']} is '{target.get('status')}', cannot supersede a scar that is not active."
                    )
                if scope_only and (
                    target.get("scope") != "global" or not str(scar.get("scope", "")).startswith("project:")
                ):
                    raise ValueError("--scope-only requires a project-scoped rule superseding a global one.")
            now = utc_now_iso()
            detail = ""
            scar["status"] = "active"
            if target is not None:
                scar["supersedes"] = target["id"]
                scar["supersedes_at"] = now
                scar["supersedes_scope_only"] = bool(scope_only)
                if scope_only:
                    detail = f"supersedes {target['id']} in {scar.get('scope')} only"
                    self._history(
                        "overridden", target["id"],
                        f"overridden by {scar['id']} in {scar.get('scope')}; remains active elsewhere",
                        by=scar["id"], scope=scar.get("scope"),
                    )
                else:
                    target["status"] = "superseded"
                    target["superseded_by"] = scar["id"]
                    target["superseded_at"] = now
                    detail = f"supersedes {target['id']}"
                    self._history(
                        "superseded", target["id"], f"superseded by {scar['id']}",
                        previous_status="active", status="superseded", superseded_by=scar["id"],
                    )
            elif conflicts and keep_both:
                detail = "conflicts kept: " + ", ".join(c["id"] for c in conflicts)
            self._save(ledger)
            self._history("approved", scar["id"], detail, previous_status="candidate", status="active")
            return scar

    def reject(self, scar_id: str, reason: str | None = None) -> dict[str, Any]:
        reason_text = (reason or "").strip()[:300]
        with file_lock(self.paths.lock_file):
            ledger = self.load()
            scar = _find(ledger["scars"], scar_id)
            if scar is None:
                raise KeyError(f"Unknown scar id: {scar_id}")
            if scar["status"] != "candidate":
                raise ValueError(f"{scar_id} is '{scar['status']}', cannot reject from that state.")
            old = scar["status"]
            scar["status"] = "rejected"
            scar["rejected_at"] = utc_now_iso()
            if reason_text:
                scar["rejected_reason"] = reason_text
            self._save(ledger)
            self._history("rejected", scar["id"], reason_text, previous_status=old, status="rejected")
            return scar

    def deactivate(self, scar_id: str) -> dict[str, Any]:
        return self._transition(scar_id, {"active"}, "deactivated", "deactivated")

    def activate(self, scar_id: str) -> dict[str, Any]:
        return self._transition(scar_id, {"deactivated", "candidate"}, "active", "activated")

    def update_scar(
        self,
        scar_id: str,
        *,
        rule: str | None = None,
        scope: str | None = None,
        category: str | None = None,
        kind: str | None = None,
        strict: bool = True,
    ) -> dict[str, Any]:
        """Edit a scar in place. Duplicate rules are refused unless strict=False."""
        changes: list[str] = []
        new_rule = None
        if rule is not None:
            new_rule = re.sub(r"\s+", " ", rule.strip())[:240]
            if len(new_rule) < 4:
                raise ValueError("Rule text is too short.")
        new_scope = None
        if scope is not None:
            new_scope = scope.strip()
            if new_scope.startswith("project:"):
                name = new_scope.split(":", 1)[1].strip().lower()
                if not name:
                    raise ValueError("Scope must be 'global' or 'project:<name>'.")
                new_scope = f"project:{slugify(name)}"
            elif new_scope != "global":
                raise ValueError("Scope must be 'global' or 'project:<name>'.")
        new_category = None
        if category is not None:
            new_category = re.sub(r"\s+", "-", category.strip().lower())[:40]
            if not new_category:
                raise ValueError("Category cannot be empty.")
        if kind is not None and kind not in ("permanent_rule", "project_constraint", "user_preference"):
            raise ValueError("Kind must be permanent_rule, project_constraint or user_preference.")
        if new_rule is None and new_scope is None and new_category is None and kind is None:
            raise ValueError("Nothing to update. Pass --rule, --scope, --category or --kind.")

        with file_lock(self.paths.lock_file):
            ledger = self.load()
            scar = _find(ledger["scars"], scar_id)
            if scar is None:
                raise KeyError(f"Unknown scar id: {scar_id}")
            if new_rule is not None:
                others = [s for s in ledger["scars"] if s["id"] != scar["id"] and s.get("status") != "rejected"]
                dup = find_duplicate(others, new_rule)
                if dup is not None:
                    if not strict:
                        return dup
                    raise ValueError(f"Rule matches existing {dup['id']}; nothing changed.")
                if new_rule != scar.get("rule"):
                    changes.append(f"rule: {scar.get('rule')} -> {new_rule}")
                    scar["rule"] = new_rule
            if new_scope is not None and new_scope != scar.get("scope"):
                changes.append(f"scope: {scar.get('scope')} -> {new_scope}")
                scar["scope"] = new_scope
            if new_category is not None and new_category != scar.get("category"):
                changes.append(f"category: {scar.get('category')} -> {new_category}")
                scar["category"] = new_category
            if kind is not None and kind != scar.get("kind"):
                changes.append(f"kind: {scar.get('kind')} -> {kind}")
                scar["kind"] = kind
            if changes:
                self._save(ledger)
                self._history("updated", scar["id"], "; ".join(changes))
            return scar

    def update_rule(self, scar_id: str, rule: str) -> dict[str, Any]:
        # Backwards-compatible helper: duplicates return the existing scar.
        return self.update_scar(scar_id, rule=rule, strict=False)

    def record_violation(self, scar_id: str, evidence: str = "") -> dict[str, Any]:
        with file_lock(self.paths.lock_file):
            ledger = self.load()
            scar = _find(ledger["scars"], scar_id)
            if scar is None:
                raise KeyError(f"Unknown scar id: {scar_id}")
            scar["violations"] = int(scar.get("violations") or 0) + 1
            scar["last_violation_date"] = utc_now_iso()
            self._save(ledger)
            self._history("violation_recorded", scar_id, evidence[:300])
            return scar

    # --- queries ---------------------------------------------------------
    def list(self, status: str | None = None) -> list[dict[str, Any]]:
        scars = self.load()["scars"]
        if status:
            return [s for s in scars if s.get("status") == status]
        return scars

    def get(self, scar_id: str) -> dict[str, Any] | None:
        return _find(self.load()["scars"], scar_id)


def _find(scars: Iterable[dict[str, Any]], scar_id: str) -> dict[str, Any] | None:
    target = scar_id.strip().upper()
    for scar in scars:
        if str(scar.get("id", "")).upper() == target:
            return scar
    return None


def active_scars_for_project(
    scars: Iterable[dict[str, Any]],
    project: str | None,
    query: str | None = None,
) -> list[dict[str, Any]]:
    """Return active scars applicable to a project, best match first.

    A project-scoped rule that supersedes a global rule shadows it inside that
    project only; the global rule stays active for other projects.
    """
    proj_scope = f"project:{project}" if project else None
    applicable = [
        s for s in scars
        if s.get("status") == "active" and (s.get("scope") == "global" or (proj_scope and s.get("scope") == proj_scope))
    ]
    shadowed = _shadow_map(applicable)
    applicable = [s for s in applicable if s.get("id") not in shadowed]
    if not query:
        # Project-specific rules first, then global rules.
        return sorted(applicable, key=lambda s: (0 if s.get("scope") == proj_scope else 1, s.get("id", "")))
    q = _tokens(query)
    if not q:
        return applicable
    scored = []
    for s in applicable:
        overlap = len(q & _tokens(s.get("rule", "") + " " + s.get("original_correction", "")))
        score = overlap + (0.5 if overlap and s.get("scope") == proj_scope else 0.0)
        scored.append((score, s))
    scored.sort(key=lambda pair: (-pair[0], pair[1].get("id", "")))
    return [s for score, s in scored if score > 0] or sorted(
        applicable, key=lambda s: (0 if s.get("scope") == proj_scope else 1, s.get("id", ""))
    )


def superseded_scars_for_project(
    scars: Iterable[dict[str, Any]],
    project: str | None = None,
) -> list[dict[str, Any]]:
    """Return superseded or project-overridden scars to show demoted in recall.

    Each item is {"scar": dict, "by": scar_id, "at": iso_or_none, "scope_only": bool}.
    """
    proj_scope = f"project:{project}" if project else None
    scars = list(scars)
    applicable = [
        s for s in scars
        if s.get("scope") == "global" or (proj_scope and s.get("scope") == proj_scope)
    ]
    out: list[dict[str, Any]] = []
    for scar in applicable:
        if scar.get("status") == "superseded" and scar.get("superseded_by"):
            out.append({
                "scar": scar, "by": scar.get("superseded_by"),
                "at": scar.get("superseded_at"), "scope_only": False,
            })
    shadowed = _shadow_map([s for s in applicable if s.get("status") == "active"])
    for old_id, new in shadowed.items():
        old = _find(scars, old_id)
        if old is not None:
            out.append({"scar": old, "by": new.get("id"), "at": new.get("supersedes_at"), "scope_only": True})
    out.sort(key=lambda item: str(item["scar"].get("id", "")))
    return out


def format_superseded_line(item: dict[str, Any]) -> str:
    scar = item["scar"]
    when = str(item.get("at") or "")[:10] or "unknown date"
    if item.get("scope_only"):
        return (f"- [{scar.get('id')}] {scar.get('rule')} -> overridden here by {item.get('by')} "
                f"on {when} (still active outside this project)")
    return f"- [{scar.get('id')}] {scar.get('rule')} -> superseded by {item.get('by')} on {when}"


def format_scar(scar: dict[str, Any]) -> str:
    lines = [
        f"{scar.get('id', '?')}",
        "",
        "Rule:",
        str(scar.get("rule", "")),
        "",
        "Category:",
        str(scar.get("category", "general")),
        "",
        "Scope:",
        _scope_label(scar.get("scope", "global")),
        "",
        "Original correction:",
        str(scar.get("original_correction", "")),
        "",
        "Source:",
        f"{scar.get('source_session') or 'manual'}"
        + (f"#{scar.get('source_event_id')}" if scar.get("source_event_id") else ""),
        "",
        "Confidence:",
        str(scar.get("confidence", "medium")).capitalize(),
        "",
        "Status:",
        str(scar.get("status", "candidate")).capitalize(),
        "",
        "Violations:",
        str(scar.get("violations", 0)),
    ]
    if scar.get("last_violation_date"):
        lines.extend(["", "Last violation:", str(scar["last_violation_date"])])
    if scar.get("supersedes"):
        extra = " (this project only; old rule stays active elsewhere)" if scar.get("supersedes_scope_only") else ""
        lines.extend(["", "Supersedes:", f"{scar['supersedes']}{extra}"])
    if scar.get("superseded_by"):
        when = f" on {str(scar.get('superseded_at'))[:10]}" if scar.get("superseded_at") else ""
        lines.extend(["", "Superseded by:", f"{scar['superseded_by']}{when}"])
    if scar.get("rejected_at") or scar.get("rejected_reason"):
        when = str(scar.get("rejected_at") or "")[:10]
        reason = f" - {scar['rejected_reason']}" if scar.get("rejected_reason") else ""
        lines.extend(["", "Rejection:", f"{when}{reason}"])
    if scar.get("previously_rejected_as"):
        note = f"{scar['previously_rejected_as']} on {str(scar.get('previously_rejected_at') or '')[:10]}"
        if scar.get("previously_rejected_reason"):
            note += f" ({scar['previously_rejected_reason']})"
        lines.extend(["", "Previously rejected:", note])
    return "\n".join(lines)


def _scope_label(scope: str) -> str:
    if scope == "global":
        return "Global (all projects)"
    if scope.startswith("project:"):
        return f"{scope.split(':', 1)[1]} project"
    return scope


def format_scar_line(scar: dict[str, Any]) -> str:
    return (
        f"[{scar.get('id')}] ({scar.get('status')}, {scar.get('scope')}, {scar.get('category')}) "
        f"{scar.get('rule')}"
    )
