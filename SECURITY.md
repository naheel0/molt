# Security and privacy

Molt processes conversation transcripts that may contain sensitive data. The
design defaults to local processing and treats transcripts as untrusted input.

## Defaults

- **Local only.** All commands work without network access. No telemetry, no
  analytics, no remote storage.
- **No automatic uploads.** Transcripts are never sent anywhere unless the user
  explicitly enables the optional LLM (`llm.enabled: true`) and runs a command
  that uses it (`molt molt` with LLM enabled). Even then only redacted excerpts
  are sent.
- **Read-only relationship with OpenClaw.** Transcript files are opened for
  reading only. The SQLite store is opened with `mode=ro` URI. Molt never edits
  `MEMORY.md`, daily memory files, OpenClaw config, or transcripts. A test
  asserts the SQLite bytes are unchanged after an audit.
- **Copy-first archival.** Archives are written to a temp file in the
  destination directory, fsynced, atomically replaced, then SHA-256 compared
  with the source. Originals are never moved, modified, or deleted.

## Untrusted transcript handling

- Transcript content is parsed only with `json.loads` and regular expressions
  for extraction. Molt never calls `eval`, `exec`, `subprocess`, or a shell on
  transcript content, and never executes commands found in transcripts.
- Malformed JSONL lines, invalid UTF-8, huge lines, and unexpected shapes are
  skipped or truncated; they never abort parsing or trigger code paths from
  content (e.g. file paths mentioned in transcripts are only stored as text
  references, not opened).
- Handoff content is generated from a fixed template; transcript text cannot
  inject extra Markdown headings into the structured sections (item text is
  collapsed to single lines and truncated).
- The generated memory says explicitly that it is reference context, not
  instructions.

## Secret redaction

`redact.py` runs over every generated memory file (`HANDOFF.md`,
`decisions.md`, `tasks.md`) and the optional LLM refinement output:

- PEM private key blocks, `sk-...` keys, GitHub tokens (`ghp_`, `github_pat_`),
  AWS access key ids (`AKIA...`), Slack tokens (`xox...`), Google API keys
  (`AIza...`), JWTs, npm tokens, `Bearer ...` values, credentials in URLs
  (`scheme://user:pass@host`), and `password/secret/api_key/token = value`
  assignments are replaced with `[REDACTED]`.
- Redaction is best-effort pattern matching. It cannot guarantee detection of
  every possible secret format (for example an unusual custom token format or a
  secret written in prose). If a transcript contains highly sensitive material,
  delete or redact the session before molting, or keep the generated handoff
  local.
- API keys are read from an environment variable (`llm.api_key_env`) at call
  time. They are never printed, logged, stored in `config.json`, metadata, or
  history. Request errors never include request headers.

## Path and restore safety

- `safe_join` resolves candidate paths and rejects anything outside the allowed
  root (`..`, absolute paths, symlink escapes). This protects archive reads,
  archive writes and restores.
- Archive ids come from the session id and content hash (sanitised with a
  strict slug). Restored filenames are reduced to their basename, so metadata
  cannot direct a restore outside the chosen target.
- Restore verifies the archive checksum before copying and again after writing.
  A corrupt archive aborts with an error instead of restoring damaged data.
- Restoring over an existing file is refused unless `--force` is given; with
  `--force`, the existing file is first copied to `<name>.bak-<timestamp>`.

## Rule approval

- Permanent behavioural rules are **never** activated automatically. Detected
  corrections are stored with `status: "candidate"` and excluded from recall
  until a human runs `molt scars approve <id>` (or approves them in `molt scars
  review`). Temporary instructions are not stored as scars at all.
- Every state change is appended to `scars/history.jsonl` (timestamp, event,
  scar id, previous/next status), so activation is auditable.
- The `molt` skill instructions tell the agent not to approve rules on the
  user's behalf.

## Optional LLM data flow

When enabled, the configured provider receives:

- for handoff refinement: the deterministic (already redacted) handoff text;
- for extra correction suggestions: short user-message excerpts;
- for the optional Ollama benchmark: the task prompt and, in the with-Molt
  condition, the approved scar rules.

The LLM output is validated: refinement is rejected unless all required
headings, source references and the archive id remain. Provider availability,
model and options used for any benchmark run are recorded in
`benchmark-results.json` / `BENCHMARK_REPORT.md`.

## Deletion and retention

- Original OpenClaw transcripts are retained by OpenClaw; Molt keeps an
  additional byte-exact archived copy under `~/.molt/archive/<project>/transcripts/`.
- To delete derived data: remove a project folder in `~/.molt/archive/`, or
  delete the entire `~/.molt` directory. Nothing is hidden elsewhere.
- `molt archive restore` is an explicit user action; `molt` never deletes,
  moves, or rewrites archive copies during normal operation.

## Reporting

This is a community open-source project. Please open an issue with reproduction
steps (no real secrets or private transcripts) if you find a security issue in
Molt itself.
