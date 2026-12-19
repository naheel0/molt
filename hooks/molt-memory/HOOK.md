---
name: molt-memory
description: "Load the current project's Molt handoff and approved scars into new OpenClaw sessions at bootstrap."
metadata:
  { "openclaw": { "emoji": "🦞", "events": ["agent:bootstrap", "command:new", "command:reset"] } }
---

# Molt Memory Hook

Optional companion to the `molt` skill.

On `agent:bootstrap`, this hook reads `~/.molt/archive/<project>/HANDOFF.md`
and the approved scars in `~/.molt/scars/ledger.json` for the session's
project, writes them to a single bootstrap file (`MOLT_RECALL.md`), and adds it
to the mutable `context.bootstrapFiles` array documented by OpenClaw internal
hooks. On `/new` and `/reset` it posts a one-line note about what was loaded.

- Project resolution: the tail of `context.sessionKey` (`agent:main:gamehub`
  maps to `gamehub`), otherwise the basename of `context.workspaceDir`.
- Exact project handoffs are preferred. Global scars apply everywhere; other
  projects' handoffs are never loaded.
- Nothing is loaded if `~/.molt` has no matching handoff or scar.
- The hook only reads local files and never modifies OpenClaw memory files.

## Install

```bash
molt install-skill --with-hook
openclaw hooks info molt-memory
openclaw hooks enable molt-memory
```

Restart the Gateway if your reload mode is `off`, or start a new chat (`/new`).
Disable with `openclaw hooks disable molt-memory`.

Environment overrides: `MOLT_HOME` (default `~/.molt`), `MOLT_RECALL_MAX_CHARS`
(default `6000`).
