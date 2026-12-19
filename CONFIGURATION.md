# Configuration

Molt works with zero configuration. This page lists every knob.

## Config file

Location: `~/.molt/config.json` (inside the Molt home; override the home with
`--home` or `MOLT_HOME`). Missing keys fall back to defaults. A malformed file
is ignored and defaults are used.

```json
{
  "openclaw_dir": null,
  "session_dirs": [],
  "projects": {},
  "handoff": { "max_items_per_section": 12, "max_item_length": 240 },
  "redact": { "enabled": true },
  "llm": {
    "enabled": false,
    "provider": "openai-compatible",
    "base_url": "",
    "model": "",
    "api_key_env": "MOLT_LLM_API_KEY",
    "timeout_seconds": 90
  }
}
```

### Keys

| Key | Default | Meaning |
| --- | --- | --- |
| `openclaw_dir` | `~/.openclaw` | OpenClaw state directory. Precedence: `--openclaw-dir` > `MOLT_OPENCLAW_DIR` > `OPENCLAW_STATE_DIR` > this key > `~/.openclaw`. |
| `session_dirs` | `[]` | Extra directories to scan for OpenClaw-style `*.jsonl` transcripts. |
| `projects` | `{}` | Explicit project mapping: `{"gamehub": ["agent:main:gamehub", "project-gamehub", "abc123"]}`. Matching session id, id prefix, or sessionKey maps to that project. |
| `handoff.max_items_per_section` | `12` | Maximum items shown per HANDOFF.md section. |
| `handoff.max_item_length` | `240` | Reserved (item truncation also limited to 240 chars). |
| `redact.enabled` | `true` | Redact secret-like strings in generated memory files. Transcripts are never modified. |
| `llm.enabled` | `false` | Master switch for optional LLM refinement / extra correction suggestions. |
| `llm.provider` | `openai-compatible` | `openai-compatible` (`POST {base_url}/chat/completions`) or `ollama` (`POST {base_url}/api/chat`). |
| `llm.base_url` | `""` | Endpoint root. For Ollama, defaults to `http://127.0.0.1:11434`. |
| `llm.model` | `""` | Model name (required for LLM use). |
| `llm.api_key_env` | `MOLT_LLM_API_KEY` | Name of the environment variable holding the API key. The key value is never stored in config, logs, or handoffs. |
| `llm.timeout_seconds` | `90` | Per-request HTTP timeout. |

## Environment variables

| Variable | Effect |
| --- | --- |
| `MOLT_HOME` | Molt storage directory (same as `--home`). |
| `MOLT_OPENCLAW_DIR` | OpenClaw state directory (same as `--openclaw-dir`). |
| `OPENCLAW_STATE_DIR` | OpenClaw's own state-dir override; honored if `MOLT_OPENCLAW_DIR` is unset. |
| `MOLT_LLM_ENABLED` | `1`/`true` forces LLM on for the process. |
| `MOLT_LLM_PROVIDER`, `MOLT_LLM_BASE_URL`, `MOLT_LLM_MODEL`, `MOLT_LLM_API_KEY_ENV` | Override the matching `llm.*` keys. |
| `MOLT_RECALL_MAX_CHARS` | Context budget for the `molt-memory` hook (default `6000`). |

Precedence for model config: environment overrides on top of `config.json`
defaults. For boolean `llm.enabled`, a CLI `--llm`/`--no-llm` on `molt molt`
wins for that run.

## Optional LLM configurations

### Local Ollama (no paid API)

```json
{
  "llm": { "enabled": true, "provider": "ollama", "base_url": "http://127.0.0.1:11434", "model": "llama3.2:3b" }
}
```

```bash
molt molt --session project-gamehub --llm --print-handoff
```

If the endpoint fails, times out, drops a required heading, or loses source
references, Molt keeps the deterministic extractive handoff (never a broken one).

### OpenAI-compatible endpoint

```json
{
  "llm": {
    "enabled": true,
    "provider": "openai-compatible",
    "base_url": "https://api.example.com/v1",
    "model": "your-model",
    "api_key_env": "MOLT_LLM_API_KEY"
  }
}
```

```bash
# PowerShell
$env:MOLT_LLM_API_KEY = "..."   # not written anywhere by Molt
# bash
export MOLT_LLM_API_KEY="..."
```

When enabled, the LLM may receive redacted transcript excerpts for handoff
refinement and correction suggestions. Use `--no-llm` (or leave `enabled`
false) to guarantee no transcript content leaves the machine.

## Project mapping examples

Auto-detection order is: explicit `projects` mapping -> session `label` /
`displayName` / `subject` -> sessionKey tail (`agent:main:gamehub` -> `gamehub`)
-> `project-<name>` session id -> transcript header `cwd` basename -> fallback
`session-<first 12 chars>`.

If your sessions are named `agent:main:main` for several unrelated projects, map
them explicitly (ids or prefixes):

```json
{ "projects": { "gamehub": ["project-gamehub", "agent:main:gamehub"], "invoicely": ["project-invoicely"] } }
```

At `molt molt` time you can always override with `--project <name>`.

## Storage and retention controls

All derived data is under the Molt home:

- `archive/` - handoffs, metadata, archived transcript copies
- `scars/` - `ledger.json` and append-only `history.jsonl`
- `index/sessions.json` - latest molt summary per session
- `reports/audit/` - per-session audit JSON/Markdown written by `molt audit`
- `recall/` - optional generated recall context (used by the hook)

To forget derived data: remove the project folder under `archive/`, or delete
the whole `~/.molt` directory. OpenClaw transcripts are never modified or
deleted by Molt. Archived copies can be re-created with `molt molt` while the
original session still exists.
