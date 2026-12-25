"""Molt command line interface."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .archive import (
    find_archive,
    list_archives,
    render_archive_list,
    restore_archive,
    verify_archives,
)
from .audit import audit_all, audit_ref, render_audit, render_audit_list, save_audit_report
from .benchmark import run_benchmark
from .config import Paths, load_config, resolve_home, resolve_openclaw_dir
from .core import discover, perform_molt, resolve_project, run_status, select_session
from .recall import build_recall_context, save_recall, search_memory
from .scars import (
    Ledger,
    active_scars_for_project,
    classify_category,
    classify_kind,
    format_scar,
    format_scar_line,
)
from .storage import MoltError
from .transcript import load_session, parse_jsonl_file


def _common_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--home", help="Molt storage directory (default: ~/.molt or MOLT_HOME)")
    p.add_argument("--openclaw-dir", help="OpenClaw state directory (default: ~/.openclaw or OPENCLAW_STATE_DIR)")
    return p


def build_parser() -> argparse.ArgumentParser:
    common = _common_parser()
    parser = argparse.ArgumentParser(
        prog="molt",
        description="Molt - an evidence-backed memory lifecycle for OpenClaw agents. "
                    "Your agent forgets. Molt remembers why.",
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"molt {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    # ---- audit -----------------------------------------------------------
    p_audit = sub.add_parser("audit", parents=[common], help="Audit OpenClaw sessions")
    p_audit.add_argument("--session", help="Audit one session id (or unique id prefix)")
    p_audit.add_argument("--all", action="store_true", help="Audit every discovered session")
    p_audit.add_argument("--project", help="Override the inferred project name")
    p_audit.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_audit.add_argument("--no-save", action="store_true", help="Do not write reports/audit files")

    # ---- molt ------------------------------------------------------------
    p_molt = sub.add_parser("molt", parents=[common], help="Archive a session and generate HANDOFF.md")
    p_molt.add_argument("--session", help="Session id (or unique prefix) to molt")
    p_molt.add_argument("--project", help="Project name to molt (latest matching session)")
    p_molt.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_molt.add_argument("--llm", dest="llm", action="store_true", default=None, help="Force optional LLM refinement")
    p_molt.add_argument("--no-llm", dest="llm", action="store_false", help="Disable LLM refinement for this run")
    p_molt.add_argument("--print-handoff", action="store_true", help="Print the generated HANDOFF.md")

    # ---- archive ---------------------------------------------------------
    p_archive = sub.add_parser("archive", parents=[common], help="List, verify, or restore archived transcripts")
    archive_sub = p_archive.add_subparsers(dest="archive_command", metavar="<action>")
    p_alist = archive_sub.add_parser("list", parents=[common], help="List archives")
    p_alist.add_argument("--json", action="store_true")
    p_averify = archive_sub.add_parser("verify", parents=[common], help="Verify archive checksums")
    p_averify.add_argument("--json", action="store_true")
    p_arestore = archive_sub.add_parser("restore", parents=[common], help="Restore an archived transcript copy")
    p_arestore.add_argument("archive_id", help="Archive id (or unique prefix)")
    p_arestore.add_argument("--to", help="Destination file or directory (default: <molt-home>/restore/<archive-id>/)")
    p_arestore.add_argument("--force", action="store_true", help="Replace an existing destination file (keeps a .bak copy)")

    # ---- scars -----------------------------------------------------------
    p_scars = sub.add_parser("scars", parents=[common], help="Inspect and manage the scar ledger")
    scars_sub = p_scars.add_subparsers(dest="scars_command", metavar="<action>")
    p_slist = scars_sub.add_parser("list", parents=[common], help="List scars")
    p_slist.add_argument("--status", choices=["active", "candidate", "deactivated", "rejected", "superseded"], help="Filter by status")
    p_slist.add_argument("--json", action="store_true")
    p_sadd = scars_sub.add_parser("add", parents=[common], help="Add a rule manually")
    p_sadd.add_argument("rule", help="Rule text, e.g. 'Never force-push to main.'")
    p_sadd.add_argument("--scope", help="'global' (default) or 'project:<name>'")
    p_sadd.add_argument("--category", help="Category (default: auto-detected)")
    p_sadd.add_argument("--kind", default="permanent_rule",
                        choices=["permanent_rule", "project_constraint", "user_preference"],
                        help="Scar kind")
    p_sadd.add_argument("--project", help="Project context used for default scope/category")
    p_sadd.add_argument("--session", help="Optional source session id")
    p_sadd.add_argument("--json", action="store_true")
    p_sreview = scars_sub.add_parser("review", parents=[common], help="Review pending correction candidates")
    p_sreview.add_argument("--approve", action="append", default=[], metavar="ID", help="Approve a candidate id")
    p_sreview.add_argument("--reject", action="append", default=[], metavar="ID", help="Reject a candidate id")
    p_sreview.add_argument("--json", action="store_true")
    p_sshow = scars_sub.add_parser("show", parents=[common], help="Show one scar in full")
    p_sshow.add_argument("scar_id")
    p_sshow.add_argument("--json", action="store_true")
    p_sapprove = scars_sub.add_parser("approve", parents=[common], help="Approve a candidate rule")
    p_sapprove.add_argument("scar_id")
    p_sapprove.add_argument("--supersedes", metavar="ID", help="Approve and supersede this active scar")
    p_sapprove.add_argument("--scope-only", action="store_true",
                            help="With --supersedes: project-scoped rule overrides a global one only in its project")
    p_sapprove.add_argument("--keep-both", action="store_true",
                            help="Approve alongside same-category active scars")
    p_sreject = scars_sub.add_parser("reject", parents=[common], help="Reject a candidate rule")
    p_sreject.add_argument("scar_id")
    p_sreject.add_argument("--reason", help="Why this candidate is rejected (stored on the scar)")
    p_sdeact = scars_sub.add_parser("deactivate", parents=[common], help="Deactivate an active rule")
    p_sdeact.add_argument("scar_id")
    p_sact = scars_sub.add_parser("activate", parents=[common], help="Reactivate a deactivated rule")
    p_sact.add_argument("scar_id")
    p_supd = scars_sub.add_parser("update", parents=[common], help="Edit a rule, scope, category, or kind")
    p_supd.add_argument("scar_id")
    p_supd.add_argument("--rule", help="Replacement rule text")
    p_supd.add_argument("--scope", help="'global' or 'project:<name>'")
    p_supd.add_argument("--category", help="Category label")
    p_supd.add_argument("--kind", choices=["permanent_rule", "project_constraint", "user_preference"])
    p_supd.add_argument("--json", action="store_true")
    p_sviol = scars_sub.add_parser("violations", parents=[common], help="Show recorded rule violations")
    p_sviol.add_argument("--json", action="store_true")
    p_svrec = scars_sub.add_parser("violation", parents=[common], help="Record a violation for a scar")
    p_svrec.add_argument("scar_id")
    p_svrec.add_argument("--evidence", default="", help="Short evidence note")
    p_svrec.add_argument("--json", action="store_true")

    # ---- recall ----------------------------------------------------------
    p_recall = sub.add_parser("recall", parents=[common], help="Show the context a new session should load")
    p_recall.add_argument("--project", help="Project name")
    p_recall.add_argument("--query", help="Keywords to focus the recall")
    p_recall.add_argument("--max-chars", type=int, default=8000, help="Context budget (default 8000)")
    p_recall.add_argument("--no-transcripts", action="store_true", help="Skip archived transcript search")
    p_recall.add_argument("--save", action="store_true", help="Also write <molt-home>/recall/<project>.md")
    p_recall.add_argument("--json", action="store_true")

    # ---- status ----------------------------------------------------------
    p_status = sub.add_parser("status", parents=[common], help="Show Molt and OpenClaw integration status")
    p_status.add_argument("--json", action="store_true")

    # ---- benchmark -------------------------------------------------------
    p_bench = sub.add_parser("benchmark", parents=[common], help="Run the reproducible demo and benchmarks")
    p_bench.add_argument("--out", default=str(Path.cwd() / "benchmarks" / "results"),
                         help="Output directory (default: ./benchmarks/results)")
    p_bench.add_argument("--events", type=int, default=5000, help="Total seeded events across projects (default 5000)")
    p_bench.add_argument("--seed", type=int, default=42)
    p_bench.add_argument("--provider", choices=["synthetic", "ollama", "openai"], default="synthetic",
                         help="Scenario C responder: synthetic harness (default), local Ollama, or an OpenAI-compatible endpoint")
    p_bench.add_argument("--model", default=None,
                         help="Model id for --provider ollama (default llama3.2:3b) or openai (required)")
    p_bench.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    p_bench.add_argument("--base-url", help="OpenAI-compatible endpoint root for --provider openai (e.g. https://api.tokenrouter.com/v1)")
    p_bench.add_argument("--api-key-env", default="MOLT_LLM_API_KEY",
                         help="Environment variable holding the API key for --provider openai (default MOLT_LLM_API_KEY)")

    # ---- install-skill ---------------------------------------------------
    p_install = sub.add_parser("install-skill", parents=[common],
                               help="Install Molt into an OpenClaw workspace as a skill (and optionally the hook)")
    p_install.add_argument("--with-hook", action="store_true",
                           help="Also install the optional molt-memory OpenClaw hook into <openclaw-dir>/hooks/")
    p_install.add_argument("--force", action="store_true", help="Overwrite an existing installation")
    p_install.add_argument("--json", action="store_true")

    return parser


def _out(text: str = "") -> None:
    sys.stdout.write(text + "\n")


def _json(obj: Any) -> None:
    sys.stdout.write(json.dumps(obj, indent=2, ensure_ascii=False, default=str) + "\n")


def _context(args: argparse.Namespace) -> tuple[Paths, dict[str, Any], Path]:
    paths = resolve_home(args.home)
    cfg = load_config(paths)
    openclaw = resolve_openclaw_dir(paths, cfg, args.openclaw_dir)
    return paths, cfg, openclaw


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------

def cmd_audit(args: argparse.Namespace) -> int:
    paths, cfg, openclaw = _context(args)
    refs = discover(cfg, openclaw)
    if args.session:
        ref = select_session(refs, cfg, session_id=args.session)
        result = audit_ref(ref, project=args.project)
        if not args.no_save:
            save_audit_report(paths, result)
        if args.json:
            _json(result.to_dict())
        else:
            _out(render_audit(result))
    elif args.all or not args.project:
        results = audit_all(refs, project=None)
        if not args.all and len(results) == 1:
            result = results[0]
            if not args.no_save:
                save_audit_report(paths, result)
            if args.json:
                _json(result.to_dict())
            else:
                _out(render_audit(result))
        else:
            if not args.no_save:
                for result in results:
                    save_audit_report(paths, result)
            if args.json:
                _json([r.to_dict() for r in results])
            else:
                _out(render_audit_list(results))
    else:
        refs = [r for r in refs if resolve_project(r, cfg) == args.project.lower()]
        results = audit_all(refs, project=args.project)
        if args.json:
            _json([r.to_dict() for r in results])
        else:
            _out(render_audit_list(results))
    if not args.json and not refs:
        _out("No sessions found. Check --openclaw-dir or set openclaw_dir in config.json.")
    return 0


def cmd_molt(args: argparse.Namespace) -> int:
    paths, cfg, openclaw = _context(args)
    refs = discover(cfg, openclaw)
    ref = select_session(refs, cfg, session_id=args.session, project=args.project)
    res = perform_molt(paths, cfg, ref, project=args.project, use_llm=args.llm)
    audit = res["audit"]
    if args.json:
        _json({
            "session_id": audit.session_id,
            "project": res["project"],
            "archive": res["archive"],
            "archive_created": res["archive_created"],
            "handoff_path": res["handoff"]["handoff_path"],
            "handoff_sha256": res["handoff"]["handoff_sha256"],
            "handoff_estimated_tokens": res["handoff"]["handoff_estimated_tokens"],
            "transcript_estimated_tokens": res["handoff"]["transcript_estimated_tokens"],
            "generator": res["handoff"]["generator"],
            "candidates_detected": res["candidates_detected"],
            "candidates_new": res["candidates_new"],
            "pending_candidates": res["pending_candidates"],
            "previously_rejected": res.get("previously_rejected", []),
        })
        return 0
    _out("MOLT COMPLETE")
    _out("")
    _out(f"Session: {audit.session_id} (project: {res['project']})")
    _out(f"Archive: {res['archive']['archive_id']} "
         f"({'created' if res['archive_created'] else 'already existed, checksum verified'})")
    _out(f"Handoff: {res['handoff']['handoff_path']}")
    _out(f"Generator: {res['handoff']['generator']}")
    _out(f"Estimated tokens: transcript {audit.estimated_tokens:,} -> handoff {res['handoff']['handoff_estimated_tokens']:,}")
    _out(f"Corrections detected: {res['candidates_detected']} "
         f"({res['candidates_new']} new candidate(s), {res['pending_candidates']} pending review)")
    for item in res.get("previously_rejected", []):
        when = str(item.get("previously_rejected_at") or "")[:10]
        reason = f" - {item['previously_rejected_reason']}" if item.get("previously_rejected_reason") else ""
        _out(f"  Note: {item['id']} matches previously rejected {item['previously_rejected_as']} on {when}{reason}")
    if res["pending_candidates"]:
        _out("")
        _out("Next step: run `molt scars review` to approve or reject the detected rules.")
    if args.print_handoff:
        _out("")
        _out(res["handoff"]["handoff_markdown"])
    return 0


def cmd_archive(args: argparse.Namespace) -> int:
    paths, _cfg, _openclaw = _context(args)
    action = args.archive_command or "list"
    if action == "list":
        records = list_archives(paths)
        if getattr(args, "json", False):
            _json(records)
        else:
            _out(render_archive_list(records))
        return 0
    if action == "verify":
        results = verify_archives(paths)
        if getattr(args, "json", False):
            _json(results)
        else:
            if not results:
                _out("No archives to verify.")
            for r in results:
                status = "OK" if r.get("ok") else "FAILED"
                _out(f"{status}  {r.get('archive_id')}  {r.get('path')}")
        return 0 if all(r.get("ok") for r in results) else 1
    if action == "restore":
        target = restore_archive(paths, args.archive_id, to=args.to, force=args.force)
        _out(f"Restored and verified: {target}")
        return 0
    raise MoltError(f"Unknown archive action: {action}")


def _print_scar_list(scars: list[dict[str, Any]], title: str = "MOLT SCARS") -> None:
    _out(title)
    _out("")
    if not scars:
        _out("No scars recorded yet.")
        return
    for scar in scars:
        _out(format_scar_line(scar))
        src = scar.get("source_session") or "manual"
        if scar.get("source_event_id"):
            src += f"#{scar['source_event_id']}"
        _out(f"    source: {src} | violations: {scar.get('violations', 0)}")
    _out("")


def cmd_scars(args: argparse.Namespace) -> int:
    paths, cfg, _openclaw = _context(args)
    paths.ensure()
    ledger = Ledger(paths)
    action = getattr(args, "scars_command", None) or "list"
    if action == "list":
        scars = ledger.list(getattr(args, "status", None))
        if getattr(args, "json", False):
            _json(scars)
        else:
            _print_scar_list(scars, "MOLT SCARS" + (f" ({args.status})" if getattr(args, "status", None) else ""))
        return 0
    if action == "add":
        scope = args.scope
        category = args.category
        if args.project:
            project = args.project.lower()
            if not scope:
                kind, auto_scope, _conf = classify_kind(args.rule, project)
                scope = f"project:{project}" if auto_scope.startswith("project:") else "global"
            if not category:
                category = classify_category(args.rule)
        scar, created = ledger.add(
            args.rule, original_correction=args.rule, scope=scope, category=category,
            kind=args.kind, confidence="high", status="active", source_session=args.session,
        )
        if args.json:
            _json({"created": created, "scar": scar})
        elif created:
            _out(f"Added {scar['id']}: {scar['rule']}")
            _out(f"Scope: {scar['scope']} | Category: {scar['category']} | Status: {scar['status']}")
            if scar.get("previously_rejected_as"):
                when = str(scar.get("previously_rejected_at") or "")[:10]
                reason = f" - {scar['previously_rejected_reason']}" if scar.get("previously_rejected_reason") else ""
                _out(f"Note: matches previously rejected {scar['previously_rejected_as']} on {when}{reason}")
        else:
            _out(f"Duplicate of existing {scar['id']} ({scar['status']}); nothing changed.")
            _out(f"  {scar['rule']}")
        return 0
    if action == "review":
        changed: list[dict[str, Any]] = []
        for sid in args.approve or []:
            changed.append(ledger.approve(sid))
        for sid in args.reject or []:
            changed.append(ledger.reject(sid))
        candidates = ledger.list("candidate")
        if args.json:
            _json({"changed": changed, "candidates": candidates})
            return 0
        if changed:
            for scar in changed:
                _out(f"{scar['id']} -> {scar['status']}: {scar['rule']}")
            _out("")
        if not candidates:
            _out("No correction candidates waiting for review.")
            return 0
        _out("MOLT SCARS - PENDING REVIEW")
        _out("")
        for scar in candidates:
            _out(format_scar(scar))
            _out("-" * 60)
        if sys.stdin.isatty() and not changed:
            _out("Type 'a <id>' to approve, 'r <id> [reason]' to reject, or press Enter to finish.")
            while True:
                try:
                    line = input("> ").strip()
                except EOFError:
                    break
                if not line:
                    break
                parts = line.split(None, 2)
                if len(parts) < 2 or parts[0].lower() not in ("a", "r"):
                    _out("Use: a SCAR-001  |  r SCAR-001 reason  |  Enter to finish")
                    continue
                try:
                    if parts[0].lower() == "a":
                        scar = ledger.approve(parts[1])
                    else:
                        reason = parts[2] if len(parts) > 2 else None
                        scar = ledger.reject(parts[1], reason=reason)
                    _out(f"{scar['id']} -> {scar['status']}")
                except (KeyError, ValueError) as exc:
                    _out(str(exc))
        else:
            _out("Approve with: molt scars approve <id> [--supersedes ID [--scope-only] | --keep-both]")
            _out("Reject with:  molt scars reject <id> [--reason \"...\"]")
        return 0
    if action == "show":
        scar = ledger.get(args.scar_id)
        if scar is None:
            raise MoltError(f"Unknown scar id: {args.scar_id}")
        if args.json:
            _json(scar)
        else:
            _out(format_scar(scar))
        return 0
    if action == "approve":
        scar = ledger.approve(
            args.scar_id,
            supersedes=args.supersedes,
            scope_only=args.scope_only,
            keep_both=args.keep_both,
        )
        _out(f"{scar['id']} -> active: {scar['rule']}")
        if scar.get("supersedes"):
            extra = f" in {scar.get('scope')} only (old rule stays active elsewhere)" if scar.get("supersedes_scope_only") else " everywhere"
            _out(f"  Supersedes {scar['supersedes']}{extra}")
        return 0
    if action == "reject":
        scar = ledger.reject(args.scar_id, reason=args.reason)
        _out(f"{scar['id']} -> rejected: {scar['rule']}")
        if scar.get("rejected_reason"):
            _out(f"  Reason: {scar['rejected_reason']}")
        return 0
    if action == "deactivate":
        scar = ledger.deactivate(args.scar_id)
        _out(f"{scar['id']} -> deactivated: {scar['rule']}")
        return 0
    if action == "activate":
        scar = ledger.activate(args.scar_id)
        _out(f"{scar['id']} -> active: {scar['rule']}")
        return 0
    if action == "update":
        scar = ledger.update_scar(
            args.scar_id, rule=args.rule, scope=args.scope, category=args.category, kind=args.kind
        )
        if args.json:
            _json(scar)
        else:
            _out(f"Updated {scar['id']}")
            _out(f"  Rule:     {scar['rule']}")
            _out(f"  Scope:    {scar['scope']}")
            _out(f"  Category: {scar['category']}")
            _out(f"  Kind:     {scar['kind']}")
            _out(f"  Status:   {scar['status']}")
        return 0
    if action == "violation":
        scar = ledger.record_violation(args.scar_id, evidence=args.evidence)
        if args.json:
            _json(scar)
        else:
            _out(f"{scar['id']} violations: {scar['violations']} (last: {scar['last_violation_date']})")
        return 0
    if action == "violations":
        scars = ledger.list()
        with_v = [s for s in scars if int(s.get("violations") or 0) > 0]
        if args.json:
            _json(with_v)
        else:
            _out("MOLT SCAR VIOLATIONS")
            _out("")
            if not with_v:
                _out("No violations recorded.")
            for scar in sorted(with_v, key=lambda s: (-int(s.get("violations") or 0), s.get("id", ""))):
                _out(f"{scar['id']}  violations={scar['violations']}  last={scar.get('last_violation_date')}  "
                     f"[{scar.get('status')}] {scar.get('rule')}")
        return 0
    raise MoltError(f"Unknown scars action: {action}")


def cmd_recall(args: argparse.Namespace) -> int:
    paths, _cfg, _openclaw = _context(args)
    if args.save:
        info = save_recall(paths, args.project, query=args.query, max_chars=args.max_chars)
    else:
        info = build_recall_context(
            paths, project=args.project, query=args.query, max_chars=args.max_chars,
            include_transcripts=not args.no_transcripts,
        )
    if args.json:
        payload = {k: v for k, v in info.items() if k != "markdown"}
        payload["markdown"] = info.get("markdown", "")
        _json(payload)
        return 0
    if not info.get("found"):
        _out(info.get("reason") or "No memory found yet. Run `molt molt` first.")
        return 0
    _out(info.get("markdown", ""))
    if args.save and info.get("saved_to"):
        _out(f"[saved to {info['saved_to']}]")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    paths, cfg, openclaw = _context(args)
    status = run_status(paths, cfg, openclaw)
    if args.json:
        _json(status)
        return 0
    _out("MOLT STATUS")
    _out("")
    _out(f"Version: {status['molt_version']}")
    _out(f"Molt home: {status['molt_home']} ({status['storage_bytes']:,} bytes)")
    _out(f"OpenClaw dir: {status['openclaw_dir']} ({'found' if status['openclaw_dir_exists'] else 'not found'})")
    _out(f"Sessions discovered: {status['sessions_discovered']} {status['sessions_by_source']}")
    _out(f"Archives: {status['archives']}")
    _out(f"Projects with handoffs: {', '.join(status['projects_with_handoffs']) or 'none'}")
    sc = status["scars"]
    _out(f"Scars: {sc['total']} total | {sc['active']} active | {sc['candidate']} pending review | "
         f"{sc['deactivated']} deactivated | {sc['rejected']} rejected | {sc.get('superseded', 0)} superseded")
    llm = status["llm"]
    _out(f"LLM: {'enabled' if llm['enabled'] else 'disabled'} ({llm.get('provider')}, {llm.get('model') or 'no model'})")
    if sc["candidate"]:
        _out("")
        _out(f"{sc['candidate']} candidate(s) need review: run `molt scars review`.")
    return 0


def cmd_benchmark(args: argparse.Namespace) -> int:
    kwargs: dict[str, Any] = {"total_events": args.events, "seed": args.seed, "provider": args.provider}
    if args.provider == "ollama":
        kwargs["ollama_model"] = args.model or "llama3.2:3b"
        kwargs["ollama_url"] = args.ollama_url
    elif args.provider == "openai":
        if not args.model or not args.base_url:
            raise MoltError("--provider openai requires --model and --base-url")
        if not os.environ.get(args.api_key_env):
            raise MoltError(f"Environment variable {args.api_key_env} is not set")
        kwargs["openai_model"] = args.model
        kwargs["openai_base_url"] = args.base_url
        kwargs["openai_api_key_env"] = args.api_key_env
    results = run_benchmark(args.out, **kwargs)
    out = Path(args.out).resolve()
    a, b, c = results["scenario_a_audit"], results["scenario_b_molt"], results["scenario_c_scar_ledger"]
    _out("MOLT BENCHMARK COMPLETE")
    _out("")
    _out(f"Dataset: {results['dataset']['total_events']:,} events across {len(results['dataset']['projects'])} projects")
    _out(f"A. Audit: {a['total_events']:,} events, {a['estimated_tokens']:,} estimated tokens (estimated), "
         f"{a['open_tasks']} open tasks, {a['important_decisions']} decisions, {a['corrections_detected']} corrections")
    _out(f"B. Molt: transcript {b['transcript_bytes']:,} bytes -> handoff {b['handoff_bytes']:,} bytes; "
         f"facts preserved {b['facts_preserved']}/{b['facts_checked']}; "
         f"estimated context tokens {b['transcript_estimated_tokens']:,} -> {b['handoff_estimated_tokens']:,} "
         f"({b['context_token_reduction_percent']}% reduction); source unmodified={b['source_unmodified']}; "
         f"archive verified={b['archive_sha256_matches']}")
    if c.get("error"):
        _out(f"C. Scar ledger: ERROR {c['error']}")
    else:
        _out(f"C. Scar ledger [{c['provider_description']}]: repeated mistakes without Molt "
             f"{c['without_molt']['repeated_mistakes']}/{c['cases_total']}, with Molt "
             f"{c['with_molt']['repeated_mistakes']}/{c['cases_total']}; "
             f"rule retrieval {c['rule_retrieval_accuracy'] * 100:.1f}%; "
             f"false-positive activation {c['false_positive_rule_activation_rate'] * 100:.1f}%")
    _out("")
    _out(f"Results: {out / 'benchmark-results.json'}")
    _out(f"Report:  {out / 'BENCHMARK_REPORT.md'}")
    return 0


def _repo_root() -> Path:
    # src/molt/cli.py -> repository root
    return Path(__file__).resolve().parents[2]


def cmd_install_skill(args: argparse.Namespace) -> int:
    _paths, cfg, openclaw = _context(args)
    root = _repo_root()
    skill_src = root / "skills" / "molt"
    if not (skill_src / "SKILL.md").is_file():
        raise MoltError(f"Skill source not found at {skill_src}. Run install-skill from a Molt source checkout.")
    dest = openclaw / "workspace" / "skills" / "molt"
    if dest.exists():
        if not args.force:
            raise MoltError(f"{dest} already exists. Re-run with --force to replace it.")
        shutil.rmtree(dest)
    (dest / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copy2(skill_src / "SKILL.md", dest / "SKILL.md")
    launcher_src = skill_src / "scripts" / "molt.py"
    if launcher_src.is_file():
        shutil.copy2(launcher_src, dest / "scripts" / "molt.py")
    # Bundle the Python package inside the skill so it is self-contained.
    pkg_src = Path(__file__).resolve().parent
    shutil.copytree(pkg_src, dest / "lib" / "molt", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    installed: list[str] = [str(dest / "SKILL.md")]
    hook_info = None
    if args.with_hook:
        hook_src = root / "hooks" / "molt-memory"
        if not (hook_src / "HOOK.md").is_file():
            raise MoltError(f"Hook source not found at {hook_src}")
        hook_dest = openclaw / "hooks" / "molt-memory"
        if hook_dest.exists():
            shutil.rmtree(hook_dest)
        shutil.copytree(hook_src, hook_dest)
        hook_info = str(hook_dest)
        installed.extend([str(hook_dest / "HOOK.md"), str(hook_dest / "handler.js")])
    payload = {"skill_dir": str(dest), "hook_dir": hook_info, "openclaw_dir": str(openclaw), "installed": installed}
    if args.json:
        _json(payload)
        return 0
    _out("MOLT SKILL INSTALLED")
    _out("")
    _out(f"Skill: {dest}")
    _out(f"Run it: python \"{dest / 'scripts' / 'molt.py'}\" status --openclaw-dir \"{openclaw}\"")
    if hook_info:
        _out(f"Hook:  {hook_info}")
        _out("Enable the optional session-start hook on the Gateway host:")
        _out("  openclaw hooks info molt-memory")
        _out("  openclaw hooks enable molt-memory")
    else:
        _out("Session-start hook not installed (re-run with --with-hook to add it).")
    _out("Restart the Gateway or start a new chat with /new so OpenClaw reloads skills.")
    return 0


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 1
    handlers = {
        "audit": cmd_audit,
        "molt": cmd_molt,
        "archive": cmd_archive,
        "scars": cmd_scars,
        "recall": cmd_recall,
        "status": cmd_status,
        "benchmark": cmd_benchmark,
        "install-skill": cmd_install_skill,
    }
    try:
        return handlers[args.command](args)
    except MoltError as exc:
        sys.stderr.write(f"molt: error: {exc}\n")
        return 1
    except KeyError as exc:
        sys.stderr.write(f"molt: error: {exc}\n")
        return 1
    except ValueError as exc:
        sys.stderr.write(f"molt: error: {exc}\n")
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
