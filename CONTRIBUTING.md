# Contributing

Thanks for considering a contribution to Molt.

## Ground rules

1. **Never touch original transcripts.** Any change to archival or restore must
   keep the copy-first + SHA-256 guarantee and the tests that cover it.
2. **No new runtime dependencies** without strong justification. Molt is
   deliberately standard library only and local-first.
3. **Corrections are candidates, not commands.** Never auto-activate detected
   rules; keep approval explicit and audited in `history.jsonl`.
4. **Do not invent OpenClaw APIs.** If you integrate with a documented OpenClaw
   surface, link the documentation page in the PR. Internal hook events used
   today: `agent:bootstrap`, `command:new`, `command:reset` with `HOOK.md` +
   `handler.js` under `~/.openclaw/hooks/<name>/`.
5. **Evidence everywhere.** New extracted fields in `HANDOFF.md` must carry a
   `[src: session#event]` reference; new archive metadata must keep the source
   path and checksum.
6. **Benchmarks are computed, never invented.** If you change extraction or
   scoring, re-run `molt benchmark` and update `BENCHMARKS.md` with the new
   measured output (and say what changed).

## Development setup

```bash
git clone <your fork>
cd molt
python -m pip install -e .
python -m unittest discover -s tests -v
```

Run the reproducible demo:

```bash
molt benchmark --out benchmarks/results
molt benchmark --out benchmarks/results-ollama --provider ollama --model llama3.2:3b   # optional
```

## Project layout

```
src/molt/            Python package (stdlib only)
skills/molt/         OpenClaw skill (SKILL.md + launcher)
hooks/molt-memory/   Optional OpenClaw internal hook
tests/               unittest suite (stdlib unittest, realistic fixtures)
benchmarks/results/            measured synthetic-harness benchmark output
benchmarks/results-ollama/     measured local-LLM benchmark output (if run)
```

## Tests

- Framework: `unittest` (no pytest requirement).
- Run everything: `python -m unittest discover -s tests -v`.
- Tests must not touch the network, real `~/.openclaw`, or real `~/.molt`; use
  `tempfile.TemporaryDirectory()` and pass `--home` / `--openclaw-dir`.
- New behaviour needs a test that fails before the change: parsing edge cases,
  archive integrity/restore, scar lifecycle and duplicate detection, recall
  scoping, CLI exit codes, and benchmark invariants are all covered today.
- Keep tests deterministic; anything timestamp-dependent should pass an explicit
  `now` or compare ranges.

## Coding style

- Python 3.11+, type hints, `from __future__ import annotations`.
- Small modules with one responsibility (see `ARCHITECTURE.md`).
- User-facing errors: raise `MoltError` with an actionable message; the CLI
  turns it into `molt: error: ...` and exit code 1.
- No prints from library code; output belongs to `cli.py` / render helpers.
- Files written by Molt are UTF-8 with `\n` newlines and use the atomic helpers
  in `storage.py`.
- Cross-platform: no `fcntl`, `resource`, `fork`, or POSIX-only commands.

## Pull requests

1. Keep the change focused and describe the problem it solves.
2. Update the relevant docs (`README.md`, `ARCHITECTURE.md`,
   `CONFIGURATION.md`, `SECURITY.md`, `BENCHMARKS.md`).
3. Include the test output you ran.
4. If you used an AI assistant, disclose it in the PR description.
5. For new OpenClaw integration points, include the documentation URL and, if
   possible, the real `openclaw skills list` / `openclaw hooks info` output.

## Ideas that would help most

- More correction patterns paired with false-positive tests.
- Importers for other agent transcript formats.
- Better recall ranking while staying dependency-free.
- A read-only local viewer for handoffs and scars.
- Publishing and maintaining the skill on ClawHub.
