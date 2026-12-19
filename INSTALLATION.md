# Installation

## Requirements

- Python **3.11 or newer** (standard library only; no third-party runtime
  dependencies).
- Optional: a local OpenClaw install (`~/.openclaw`) with at least one session.
- Optional: Node.js 18+ only if you want to run OpenClaw's own hooks CLI (the
  hook handler itself has no npm dependencies).
- Optional: Ollama or any OpenAI-compatible endpoint only if you want LLM
  handoff refinement or the real-LLM benchmark. Molt works fully without it.

## 1. Install Molt

From the repository root:

```bash
python -m pip install -e .
molt --version
```

or with uv:

```bash
uv tool install .
molt --version
```

Without installing, run it as a module:

```bash
# Linux/macOS
PYTHONPATH=src python -m molt.cli status
# Windows PowerShell
$env:PYTHONPATH="$PWD\src"; python -m molt.cli status
```

## 2. First run

```bash
molt status                 # shows OpenClaw dir, discovered sessions, archives, scars
molt audit                  # audits the most recent session
molt audit --all            # audits every discovered session
molt molt --project gamehub # archives + writes a handoff for that project
molt scars review           # approve or reject detected correction candidates
molt recall --project gamehub
```

Defaults:

- Molt home: `~/.molt` (override: `--home DIR`, or `MOLT_HOME=DIR`).
- OpenClaw state dir: `~/.openclaw` (override: `--openclaw-dir DIR`,
  `MOLT_OPENCLAW_DIR`, or `OPENCLAW_STATE_DIR`; profile state directories such
  as `~/.openclaw-<profile>` can be passed explicitly).

## 3. Install the OpenClaw skill

```bash
molt install-skill --with-hook
```

This copies:

- `<openclaw>/workspace/skills/molt/SKILL.md`
- `<openclaw>/workspace/skills/molt/scripts/molt.py` (launcher)
- `<openclaw>/workspace/skills/molt/lib/molt/**` (bundled Python package, so the
  skill works even when Molt is not pip-installed)
- `<openclaw>/hooks/molt-memory/HOOK.md` and `handler.js` (with `--with-hook`)

Then, on the Gateway host, enable the hook **while the Gateway is stopped**.
`openclaw hooks enable` is offline-only: if the Gateway is running it exits with
"This operation requires exclusive offline state ownership":

```bash
# stop the Gateway first (service, or Ctrl+C your foreground "gateway run")
openclaw hooks enable molt-memory
openclaw hooks info molt-memory      # should show Ready and Events: agent:bootstrap, command:new, command:reset
openclaw gateway start               # or: openclaw gateway run
```

After a successful start, the Gateway log contains
`[gateway] startup outcomes: internal-hooks=loaded` and
`[hooks] loaded 1 internal hook handler`. If you prefer not to use hooks, run
`molt recall --project <name>` at the start of a session (the SKILL.md tells the
agent to do this when no automatic recall is present).

> Verified against OpenClaw 2026.12.16: with a handoff in `~/.molt/archive/demo/`
> and an approved scar, the first message in session `agent:main:demo` caused the
> hook's `agent:bootstrap` handler to write `~/.molt/recall/demo.boot.md`
> containing the handoff and `[SCAR-001]`. Default `agent:main:main` sessions use
> the single-project fallback when only one project has a handoff.

### Using the skill in chat

- `/molt audit` - audit OpenClaw sessions
- `/molt molt` - archive + handoff + detect corrections
- `/molt recall` - load the project handoff and active scars
- `/molt scars` - list rules (use `molt scars review` to approve candidates)
- `/molt status` - integration and storage summary

The skill runs the bundled launcher through the `exec` tool, for example:

```bash
python ~/.openclaw/workspace/skills/molt/scripts/molt.py audit --session project-gamehub
```

On Windows the same command works with `py` or `python`; the launcher resolves
paths relative to itself.

## 4. Optional: automatic session-start memory (hook)

A `SKILL.md` is instructions for the model, not an event handler. Automatic
loading of memory at session start is provided by the **`molt-memory` internal
hook**:

1. On `agent:bootstrap` it resolves the project from `context.sessionKey`
   (`agent:main:gamehub` -> `gamehub`) or the basename of
   `context.workspaceDir`, reads `~/.molt/archive/<project>/HANDOFF.md` and the
   approved scars for that project, and adds a `MOLT_RECALL.md` record to the
   mutable `context.bootstrapFiles` array.
2. On `/new` and `/reset` it appends a one-line note to the reply
   (`Molt: loaded handoff and N active scar(s) for project gamehub.`).

It requires the hook to be copied to `~/.openclaw/hooks/molt-memory/` (managed
hook location) and enabled explicitly:

```bash
molt install-skill --with-hook
openclaw hooks info molt-memory      # eligibility / loadability report
openclaw hooks enable molt-memory
```

If your Gateway reload mode is `off`, run `openclaw gateway restart` or restart
the foreground Gateway. Disable any time with `openclaw hooks disable molt-memory`.

If you prefer not to use hooks, run `molt recall --project <name>` at the start
of a session (the SKILL.md tells the agent to do this when no automatic recall
is present).

## 5. Verify the installation

```bash
molt status
python -m unittest discover -s tests -v          # from the repo root
molt benchmark --out benchmarks/results          # reproducible demo
```

Expected from a healthy install: `status` lists discovered sessions, the skill
directory exists under the OpenClaw workspace, and `openclaw hooks info
molt-memory` reports the hook as eligible.

## Platform notes

- **Windows**: no POSIX-only modules are used. Use `python` or `py`;
  PowerShell accepts the same CLI flags. Paths with spaces are quoted
  automatically by the skill instructions. If `openclaw` is installed under
  WSL, run Molt wherever the OpenClaw state directory actually lives and pass
  `--openclaw-dir` if needed.
- **macOS / Linux**: if OpenClaw uses a profile (for example
  `~/.openclaw-work`), pass `--openclaw-dir ~/.openclaw-work` or set
  `MOLT_OPENCLAW_DIR`.
- **Multiple agents**: Molt scans `agents/*/` under the OpenClaw dir and
  supports per-agent SQLite databases and JSONL session folders.

## Uninstall

- Remove the skill directory `<openclaw>/workspace/skills/molt/`.
- `openclaw hooks disable molt-memory` and remove `<openclaw>/hooks/molt-memory/`.
- `python -m pip uninstall molt-openclaw` (if installed with pip).
- Delete `~/.molt` to remove all derived memory, archives and reports. Original
  OpenClaw transcripts are never touched.
