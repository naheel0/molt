# Molt

**Your agent forgets. Molt remembers why.**

Molt is a local-first, open-source memory lifecycle skill for
[OpenClaw](https://openclaw.ai) agents. It audits growing sessions, archives
transcripts without modifying them, writes a compact evidence-backed
`HANDOFF.md`, and keeps a user-approved ledger of rules ("scars") learned from
corrections so an agent stops repeating the same mistake.

Built for the **OpenClaw Challenge: Round 2** (Workshop Wonders track).

> Molt complements OpenClaw's built-in compaction and memory files. It does not
> replace them, never edits `MEMORY.md`, never deletes original transcripts, and
> requires no cloud service, database server, or paid API.

## The problem

OpenClaw keeps a conversation going and compacts it into checkpoints when it
grows. Compaction keeps the model inside its context limit, but a checkpoint is
a summary: specific decisions, constraints, open tasks, references, and the
user's corrections are easy to lose. In the month before this project,
`r/openclaw` had two recurring threads:

- a main session with **55,165 transcript events** after one month, where the
  answers were manual habits (new session per task, archive, one chat per
  project);
- a long-term user asking for an agent that **accumulates judgement and does
  not repeat its mistakes**, not just a bigger note store.

Molt addresses both with receipts: every line in `HANDOFF.md` points back to
the source event, and every rule points back to the exact user correction.

## What Molt does

| Module | What it gives you |
| --- | --- |
| **Audit** | Discovers OpenClaw sessions (JSONL transcripts and the current SQLite store), counts events/tokens/tools, extracts tasks, decisions, constraints, issues, references and corrections. |
| **Molt** | Archives the original transcript (copy-first, SHA-256 verified), writes `HANDOFF.md`, `decisions.md`, `tasks.md`, and stores detected corrections as *candidates*. |
| **Scars** | A ledger of behavioural rules with ID, category, scope, source session/event, confidence, status, violations. Approval is always explicit. |
| **Recall** | Local keyword search across handoffs, scars and archived transcripts. Exact project memory ranks above unrelated global memory. |
| **OpenClaw skill + optional hook** | A valid `SKILL.md` exposing `/molt audit`, `/molt molt`, `/molt recall`, `/molt scars`, `/molt status`; plus a documented internal hook (`agent:bootstrap`) that injects the project handoff and approved scars when a new session starts. |

## Quickstart

Requires Python 3.11+ (standard library only).

```bash
# from the repository root
python -m pip install -e .
molt status

# 1. See what is in your OpenClaw sessions
molt audit --all
molt audit --session project-gamehub

# 2. Preserve a session and write its handoff
molt molt --session project-gamehub
#   -> ~/.molt/archive/gamehub/HANDOFF.md
#   -> ~/.molt/archive/gamehub/transcripts/<archive-id>.jsonl (byte-exact copy)

# 3. Review the corrections Molt detected (they are NOT active yet)
molt scars review
molt scars approve SCAR-001

# 4. Recall the handoff + active rules for a new session
molt recall --project gamehub

# 5. Run the reproducible demo and benchmarks (5,000 seeded events)
molt benchmark --out benchmarks/results
```

Without installing the package, use `python -m molt.cli ...` with `PYTHONPATH=src`.

### Install as an OpenClaw skill

```bash
molt install-skill --with-hook
# copies a self-contained skill to <openclaw>/workspace/skills/molt/
# and the optional hook to <openclaw>/hooks/molt-memory/

openclaw skills list                 # the "molt" skill should appear
# `openclaw hooks enable` is offline-only: stop the Gateway first, then:
openclaw hooks enable molt-memory
openclaw hooks info molt-memory      # Ready, events: agent:bootstrap, command:new, command:reset
openclaw gateway start               # or: openclaw gateway run
```

### Verified live against OpenClaw

Tested on Windows with **OpenClaw 2026.12.16** (npm) and a local Ollama
`llama3.2:3b` model:

- `openclaw skills list` showed `molt` ready from the workspace skill.
- After stopping the Gateway and running `openclaw hooks enable molt-memory`,
  the Gateway logged `internal-hooks=loaded` and `loaded 1 internal hook handler`.
- Molt discovered a real live session from
  `~/.openclaw/agents/main/agent/openclaw-agent.sqlite` (including a
  zstd-compressed `event_zstd` row), archived it byte-for-byte, wrote
  `~/.molt/archive/demo/HANDOFF.md`, and detected the user's correction
  "No, don't use SQL Server. I want PostgreSQL support too." as `SCAR-001`.
- After approving `SCAR-001`, the next message in session `agent:main:demo`
  ("Which database should we use for the new table?") triggered the
  `agent:bootstrap` hook, which refreshed `~/.molt/recall/demo.boot.md` with the
  handoff and `[SCAR-001]`. With a hosted OpenAI-compatible model configured in
  OpenClaw (a DeepSeek V4.1 Flash free route via TokenRouter), the agent replied
  in 56s: **"PostgreSQL — no SQL Server."** - following the approved scar.
- Provider-reported token usage from that run (10,255) was read from the SQLite
  transcript and reported separately from the character-based estimate.
- Caveat: the earlier local CPU-only Ollama `llama3.2:3b` attempt had a ~15K
  token OpenClaw prompt that was too slow for an interactive reply and hit the
  built-in compaction threshold; the seeded demo/benchmark does not depend on
  model speed.

In an OpenClaw chat, invoke `/molt audit`, `/molt molt`, `/molt recall`,
`/molt scars`, or `/molt status`. The bundled launcher
`{baseDir}/scripts/molt.py` runs without `pip install` because the Python
package is copied into the skill's `lib/` folder.

A `SKILL.md` alone does not run anything at session start. Automatic loading of
handoffs and scars is done by the optional `molt-memory` hook using the
documented internal-hook `agent:bootstrap` event and its mutable
`context.bootstrapFiles` array. Without the hook, run `molt recall --project
<name>` manually at the start of work. See [INSTALLATION.md](INSTALLATION.md).

## CLI reference

```
molt audit [--session ID | --all | --project NAME] [--json] [--no-save]
molt molt  [--session ID | --project NAME] [--json] [--llm | --no-llm] [--print-handoff]
molt archive list|verify [--json]
molt archive restore <archive-id> [--to PATH] [--force]
molt scars [list] [--status STATUS] [--json]
molt scars add "<rule>" [--scope global|project:<name>] [--category C] [--project P]
molt scars review [--approve ID]... [--reject ID]...
molt scars approve <id> [--supersedes OLD [--scope-only] | --keep-both]
molt scars reject <id> [--reason "..."] | deactivate <id> | activate <id>
molt scars update <id> [--rule TEXT] [--scope global|project:<name>] [--category C] [--kind K] [--json]
molt scars show <id> [--json]
molt scars violations [--json]
molt scars violation <id> [--evidence "..."] [--json]
molt recall [--project P] [--query "..."] [--max-chars N] [--save] [--json]
molt status [--json]
molt benchmark [--out DIR] [--events 5000] [--seed 42] [--provider synthetic|ollama|openai]
               [--model NAME] [--ollama-url URL] [--base-url URL] [--api-key-env VAR]
molt install-skill [--with-hook] [--force]
```

Global flags on every command: `--home DIR` (default `~/.molt` or `MOLT_HOME`)
and `--openclaw-dir DIR` (default `~/.openclaw`, `MOLT_OPENCLAW_DIR`, or
`OPENCLAW_STATE_DIR`).

## Example output

```
MOLT AUDIT

Session: project-gamehub
Project: gamehub
Source: ~/.openclaw/agents/main/sessions/project-gamehub.jsonl
Events: 2,600
Estimated Tokens: 29.8K (estimated)
Age: 28 days
Last Activity: Today
Estimated Disk Size: 591,939 bytes

User Messages: 444
Assistant Messages: 1,511
Tool Calls: 643
Tool Results: 642
Compaction Events: 3

Open Tasks: 5
Completed Tasks: 3
Important Decisions: 5
Constraints: 10
Known Issues: 0
Corrections Detected: 8

Recommendation: MOLT THIS SESSION
```

A generated handoff (see `benchmarks/results/demo-molt-home/archive/gamehub/HANDOFF.md`
after running the benchmark) follows this fixed structure:

`Project Overview`, `Current State`, `Completed Work`, `Pending Tasks`,
`Important Decisions`, `Technical Architecture`, `Constraints`, `Known Issues`,
`Lessons Learned`, `Important References`, `Original Session References`,
`Last Updated`.

Every extracted item carries a source reference such as
`[src: project-gamehub#e01108]`; the archive section carries the archive id and
SHA-256; secrets are replaced with `[REDACTED]`.

## OpenClaw integration facts used

Molt implements the formats documented by OpenClaw as of December 2026:

- Session rows and active transcripts: `~/.openclaw/agents/<agentId>/agent/openclaw-agent.sqlite`
  (table `transcript_events(session_id, seq, event_json, created_at)`), opened
  **read-only**.
- Legacy transcripts and archives: `~/.openclaw/agents/<agentId>/sessions/*.jsonl`,
  including `*.jsonl.reset.*` and `*.jsonl.deleted.*` siblings, plus legacy
  `sessions.json` hints.
- Skills: AgentSkills `SKILL.md` with `name`, `description` frontmatter, loaded
  from `<workspace>/skills/<name>/SKILL.md`; `{baseDir}` refers to the skill
  directory.
- Optional hook: internal hooks (`HOOK.md` + `handler.js`) under
  `~/.openclaw/hooks/<name>/`, enabled with `openclaw hooks enable <name>`,
  subscribing to `agent:bootstrap`, `command:new`, `command:reset`.

No undocumented API or hook is used. See [ARCHITECTURE.md](ARCHITECTURE.md) for
the module design and [docs/](ARCHITECTURE.md#openclaw-integration-surfaces) in the commit history.

## Reproducible demo and benchmarks

`molt benchmark` builds a deterministic 5,000-event, three-project OpenClaw
state directory and runs three scenarios:

- **A. Audit**: counts, estimated tokens, tasks, decisions, corrections.
- **B. Molt**: transcript bytes vs handoff bytes, estimated token reduction,
  planted facts preserved, original source unchanged, archive checksum verified,
  secret redaction.
- **C. Scar ledger**: correction candidates -> zero auto-activation -> explicit
  approval -> recall -> repeat-mistake rate with and without Molt, using a
  synthetic rule-following harness by default, a local Ollama model
  (`--provider ollama --model llama3.2:3b`), or any hosted OpenAI-compatible
  endpoint (`--provider openai --base-url <url> --model <id> --api-key-env <VAR>`;
  the key is read from the environment variable and never written to results).

# Run the benchmark against any OpenAI-compatible endpoint (key stays in env)
export TOKENROUTER_API_KEY="your-key"
molt benchmark --out benchmarks/results-tokenrouter --events 5000 \
  --provider openai --base-url https://api.tokenrouter.com/v1 \
  --model deepseek/deepseek-v4.1-flash-1214-free --api-key-env TOKENROUTER_API_KEY
```

Results and honest limitations are written to `benchmarks/results/benchmark-results.json`
and `BENCHMARK_REPORT.md`. Measured numbers from this repository's runs are in
[BENCHMARKS.md](BENCHMARKS.md).

## Storage layout

```
~/.molt/
  config.json
  archive/
    gamehub/
      HANDOFF.md
      decisions.md
      tasks.md
      metadata.json
      transcripts/
        project-gamehub-<sha12>.jsonl
  scars/
    ledger.json
    history.jsonl
  index/
    sessions.json
  reports/
    audit/
  recall/            # optional generated recall context
  restore/           # default archive restore target
```

## Limitations

- Extraction is deterministic and heuristic (regex over sentences) by default.
  It deliberately favours precision over recall; an optional LLM can refine the
  handoff or suggest corrections, and falls back silently to the extractive
  result on any failure.
- Token counts are **estimates** (`~4 characters per token` over conversation
  content only) unless a transcript carries provider usage, which is reported
  separately as provider-reported tokens.
- Recall is token-overlap search, not semantic embeddings. This is intentional
  for a zero-dependency local tool.
- The seeded benchmark's `synthetic` provider is not a language model; it
  measures retrieval and plumbing. Real-model results depend on the model and
  are only reported from an actual run (see `benchmarks/results-ollama/`).
- The `agent:bootstrap` hook is optional and only works where internal hooks
  are enabled. Skill instructions and `molt recall` work without it.
- Molt never writes to OpenClaw's transcripts; it cannot make OpenClaw itself
  start a fresh session or shrink its context window. It prepares the handoff
  you (or the hook) load into the next session.

## Roadmap

- Optional embeddings behind an explicit opt-in flag.
- More extractors (per-language conventions, richer decision categories).
- Claude/Codex/other harness transcript importers.
- A small read-only local web view of handoffs and scars.
- Publish to ClawHub.

## License

MIT. See [LICENSE](LICENSE).

Other docs: [ARCHITECTURE.md](ARCHITECTURE.md) ·
[INSTALLATION.md](INSTALLATION.md) · [CONFIGURATION.md](CONFIGURATION.md) ·
[BENCHMARKS.md](BENCHMARKS.md) · [SECURITY.md](SECURITY.md) ·
[CONTRIBUTING.md](CONTRIBUTING.md)
