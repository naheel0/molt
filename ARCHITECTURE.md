# Architecture

Molt is a single Python package (`src/molt`) with a CLI, a bundled OpenClaw
skill, and an optional OpenClaw internal hook. It uses only the Python standard
library and stores everything under a local directory (`~/.molt` by default).

## Design principles

1. **Local-first, zero mandatory services.** No database server, no mandatory
   cloud API, no vector database. State is Markdown + JSON + JSONL.
2. **Never touch the originals.** OpenClaw transcripts are read-only inputs.
   Archival is copy-first with SHA-256 verification on both directions.
3. **Evidence over summary.** Every extracted item carries
   `[src: <session-id>#<event-id>]`; every scar carries its source session and
   event; every archive carries its source path and checksum.
4. **Explicit learning.** Detected corrections become `candidate` scars and do
   not influence recall until a human approves them.
5. **Transcripts are untrusted data.** Content is parsed with `json.loads` only;
   nothing is executed, evaluated, or passed to a shell. Generated files are
   written atomically and only under the Molt home directory (or an explicit
   restore destination).

## Module map

| Module | Responsibility |
| --- | --- |
| `config.py` | Resolves `~/.molt` (or `--home`/`MOLT_HOME`), config defaults, OpenClaw state dir, slugs. |
| `storage.py` | Atomic writes (`tmp` + `os.replace`), portable lock file (`O_CREAT\|O_EXCL`), SHA-256, safe path joins (`safe_join`), time helpers. |
| `transcript.py` | Discover sessions in JSONL dirs and SQLite stores; normalise transcript records into `Entry` objects; never execute content. |
| `audit.py` | Counts events/messages/tool calls/compactions; estimates tokens over conversation content only; extracts open/completed tasks, decisions, constraints, issues, references and corrections. |
| `scars.py` | Correction pattern detection, classification (temporary / project / preference / permanent), rule normalisation, duplicate detection, ledger lifecycle, history. |
| `archive.py` | Copy-first archival, idempotent archive ids, project metadata, checksum verification, safe restore with backup-before-overwrite. |
| `handoff.py` | Deterministic `HANDOFF.md`, `decisions.md`, `tasks.md` builder; optional LLM refinement; redaction. |
| `llm.py` | Optional OpenAI-compatible or Ollama chat client using `urllib`; key read from env var only; never logged. |
| `redact.py` | Secret redaction for generated memory files. |
| `recall.py` | Local search and context assembly: handoff sections, applicable active scars, archived transcript matches; truncates to a context budget. |
| `core.py` | High-level operations: discover, select session, `perform_molt`, status. |
| `benchmark.py` | Seeded 5,000-event dataset generator and scenarios A/B/C (synthetic harness, local Ollama, or any OpenAI-compatible endpoint); JSON + Markdown reports. |
| `cli.py` | `argparse` CLI. |

## Data flow

```
OpenClaw state dir
  agents/<agent>/sessions/*.jsonl          (legacy, reset, deleted archives)
  agents/<agent>/sessions/sessions.json    (legacy hints)
  agents/<agent>/agent/openclaw-agent.sqlite (transcript_events, read-only)
        |
        v
  transcript.discover_sessions() -> SessionRef
        |
        +--> load_session() -> Entry[] (normalised, metadata excluded from token estimate)
                    |
                    +--> audit.analyse_session() -> AuditResult
                    |        counts, estimated tokens, tasks, decisions, constraints, issues,
                    |        references, corrections
                    |
                    +--> archive.archive_session()   (copy-first, SHA-256, idempotent)
                    |
                    +--> scars.Ledger.add_candidates()  (status = candidate, temporary skipped)
                    |
                    +--> handoff.write_handoff() -> HANDOFF.md / decisions.md / tasks.md
                    |        + archive/<project>/metadata.json + index/sessions.json
                    |
                    +--> recall.build_recall_context() -> handoff + active scars (+ transcript hits)
```

## Transcript formats

**JSONL** (legacy files and archives): first line is a `type: "session"` header
(`id`, `cwd`, `timestamp`); following lines are tree-structured entries with
`id`, `parentId`, `type`. Normalised kinds: `user_message`, `assistant_message`,
`tool_result`, `compaction`, `reset`, `branch_summary`, `custom_message`,
`custom`, `tool_call`, `unknown`. Content blocks of type `text` are conversation
content; `toolCall`/`tool_use` blocks count as tool calls; `thinking`/`reasoning`
blocks are excluded; `custom` and the header are metadata and never counted as
conversation content. Malformed UTF-8, invalid JSON, and non-object lines are
counted (`malformed_lines`) and skipped without crashing.

**SQLite** (current OpenClaw store): `agents/<agentId>/agent/openclaw-agent.sqlite`
with table `transcript_events(session_id, seq, event_json, created_at)`. Molt
opens it with `file:...?mode=ro` and reads rows ordered by `seq`. OpenClaw
2026.12.x may store some rows with `event_json` NULL and a zstd-compressed
`event_zstd` blob instead; Molt decodes those with Python 3.14's stdlib
`compression.zstd` (or the optional `zstandard` package on older Pythons) and
falls back to skipping them if no decoder exists. The `session` header row is
skipped. Session display hints are read best-effort from tables having a JSON
`entry_json`/`value_json`-like column (for example `session_nodes`). The
database is never modified (covered by a test).

**Token estimate**: `ceil(chars / 4)` where `chars` is the length of
user/assistant/tool content only (`custom_message` included; metadata, IDs,
timestamps, reasoning and headers excluded). When a message carries provider
usage (`input_tokens`, `output_tokens`, `totalTokens`, etc.), the sum is reported
separately and labelled as provider-reported tokens.

## Extraction heuristics (`audit.py`)

Deterministic sentence scanning over user and assistant messages; the first
matching priority wins (`completed task` -> `open task` -> `done phrase` ->
`decision` -> `constraint` -> `issue`):

- Open task markers: `TODO`, `Next step:`, `Pending:`, `Remember to`, `We
  should`, `Need to`, `Follow-up`, unchecked `- [ ]` boxes.
- Completed markers: `[x]`, `DONE:`, `Completed:`, `Shipped:`, `Fixed:`,
  `Merged:`, `Resolved:`, plus phrases like "has been fixed".
- Decisions: `decided`, `we will use`, `let's use`, `chose`, `going with`,
  `migrated to`, `must use`, `Architecture:`, `Decision:`, `Requirement:`.
- Constraints: modal/negative language (`must`, `never`, `always`, `only`,
  `required`, `don't`, `cannot`, `shouldn't`) from either side of the dialogue.
- Issues: `bug`, `broken`, `fails`, `error`, `crash`, `problem`, `blocked`,
  `flaky`, `timeout`, `exception` (plus the first matching tool-result line).
- References: URLs, paths with separators, known file extensions.
- Limits: up to 40 items collected per category, 12 per section in the handoff
  (configurable in `config.json`), 240 chars per item.

## Scar ledger

State machine (stored in `scars/ledger.json`, every transition appended to
`scars/history.jsonl`):

```
detected -> candidate --approve--> active --deactivate--> deactivated --activate--> active
                  |  \--reject--> rejected
                  |  \--approve --supersedes OLD--> active (OLD -> superseded)
                  \--approve blocked on same-category active conflict until resolved
manual add ------------------------> active
```

- **Detection** uses explicit correction patterns (`no, don't`, `do not`,
  `never <verb>`, `I already told you`, `same mistake`, `stop <verb>ing`,
  `instead of X use Y`, `remember, always`, `why did you`, `I said ...`). If the
  sentence after a correction states the desired behaviour ("I want PostgreSQL
  support too."), it is kept as part of the rule.
- **Classification** returns one of `temporary_instruction`,
  `project_constraint`, `user_preference`, `permanent_rule`. Temporary
  instructions ("for now", "this time only") are never stored as scars.
- **Scope** is `global` or `project:<slug>`; project-scoped rules only apply to
  that project and are never loaded into another project's recall.
- **Duplicates** (normalised equality or token Jaccard >= 0.85) return the
  existing scar and never overwrite it. Rejected rules may be proposed again as
  new candidates; the new candidate records `previously_rejected_as` (id, date,
  reason) and history keeps the earlier rejection event.
- **Conflicts**: `approve` blocks when an active scar shares the candidate's
  category and an overlapping scope (same scope, or either side is global). The
  error lists both rules and the choices: `--supersedes OLD` (OLD becomes
  `superseded` with `superseded_by`/`superseded_at`), `--supersedes OLD
  --scope-only` (a `project:<name>` rule overrides a global rule only there;
  OLD stays active elsewhere), or `--keep-both`.
- **Superseded in recall**: `superseded` and project-overridden scars are not
  active rules; recall and the hook list them in a demoted
  `## Superseded Scars (history, do not follow)` block with a `-> superseded by`
  / `-> overridden here by` marker instead of dropping them silently.
- **Reject reason**: `reject <id> --reason "..."` stores `rejected_reason` and
  `rejected_at` on the scar and the reason in `scars/history.jsonl`.
- **No silent activation**: `add_candidates` always writes `status: candidate`.

## Archive guarantees

- Archive id: `<slug(session-id)>-<sha256[:12]>`, so identical bytes are
  idempotent and changed transcripts produce a new snapshot, never an overwrite.
- Write path: temp file in the destination directory -> fsync -> `os.replace`;
  SHA-256 of the archive compared to the source before recording metadata.
- Metadata per project (`metadata.json`): archive records, session->handoff
  index, restore history.
- Restore: locate archive -> verify stored checksum -> verify once more after
  copy; refuses to overwrite unless `--force` (which first writes a `.bak-*`
  copy); `safe_join` rejects `..` and absolute paths escaping the archive root.

## Recall and ranking

`recall.py` tokenises queries (lowercase alphanumerics, small stop-word list)
and scores token overlap:

1. Handoff chosen by exact project, or best-scoring project when only a query is
   given. Exact project memory always beats unrelated global memory; another
   project's handoff is never included.
2. Active scars = `global` + `project:<chosen>`. With a query, only overlapping
   scars are kept; without one, project-scoped rules are listed first.
3. Archived transcripts are scanned line-by-line for all query tokens; matching
   JSONL lines are normalised and shown as excerpts.
4. The result is truncated to a character budget (default 8000, hook default
   6000) at a line boundary with an explicit truncation marker.

## OpenClaw integration surfaces

| Surface | Documented mechanism | Where Molt uses it |
| --- | --- | --- |
| Skill | `SKILL.md` + YAML frontmatter (`name`, `description`, `user-invocable`), `{baseDir}` in body, loaded from `<workspace>/skills/molt/` | `skills/molt/SKILL.md`, launcher `skills/molt/scripts/molt.py`, bundled package under `lib/molt/` after `molt install-skill` |
| Hook | Internal hooks: `HOOK.md` with `metadata.openclaw.events` + `handler.js` default export under `~/.openclaw/hooks/<name>/`; enabled via `openclaw hooks enable` | `hooks/molt-memory/` subscribes to `agent:bootstrap`, `command:new`, `command:reset` |
| Bootstrap injection | `agent:bootstrap` context has mutable `bootstrapFiles` records `{name, path, missing, content?}` | Hook appends `MOLT_RECALL.md` (project handoff + active scars) for the session's project |
| Session data | JSONL transcript files and `transcript_events` SQLite table | Read-only discovery and parsing |

The hook never runs a model, modifies OpenClaw memory files, or deletes
anything. It reads `~/.molt/archive/<project>/HANDOFF.md` and
`~/.molt/scars/ledger.json`, resolves the project from the tail of
`context.sessionKey` (`agent:main:gamehub` -> `gamehub`) or the basename of
`context.workspaceDir`, and writes one file under `~/.molt/recall/`.

## Concurrency, failure, and portability

- Writes to shared JSON files happen under `file_lock` (exclusive-create lock
  file with stale-lock recovery after 120 s and a 10 s acquisition timeout).
- All structured writes are atomic; a crash leaves the old file intact.
- No process-global state; every command is idempotent (archive, molt, scar
  approvals return the existing state or a clear error).
- Paths use `pathlib` and resolve case/symlinks safely; tested on Windows and
  written with no POSIX-only dependencies (no `fcntl`, `resource`, or `fork`).
