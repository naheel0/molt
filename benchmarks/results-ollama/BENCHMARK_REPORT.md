# Molt Benchmark Report

Generated: 2026-12-18T18:16:46Z by Molt 0.1.0 (Python 3.14.8, win32)

## Dataset

- Seed: 42
- Total events: 5,000
- Project `gamehub`: 2,600 events (session `project-gamehub`)
- Project `invoicely`: 1,400 events (session `project-invoicely`)
- Project `portfolio`: 1,000 events (session `project-portfolio`)

## Scenario A - Audit

- Session: `project-gamehub`
- Total events: 2,600
- Estimated tokens: 29.8K (estimated)
- Session age: 28 days; last activity: 2026-12-18T16:14:17Z
- User / assistant messages: 444 / 1,511
- Tool calls / tool results: 643 / 642
- Compaction events: 3
- Pending tasks: 5 | Completed: 3 | Decisions: 5 | Constraints: 10 | Known issues: 0 | Corrections detected: 8
- Recommendation: MOLT THIS SESSION

## Scenario B - Molt

- Original transcript: 591,939 bytes (29.8K estimated tokens)
- HANDOFF.md: 4,540 bytes (1.1K estimated tokens)
- Archive copy: 591,939 bytes (byte-for-byte copy kept on disk)
- Disk size ratio (transcript / handoff): 130.38x
- Model-context token reduction ratio: 26.25x (96.19% fewer estimated tokens)
- Planted facts preserved in HANDOFF.md: 8 / 8
- Original transcript unchanged (sha256 before == after): True
- Archive checksum verified: True (archive id `project-gamehub-a35d6d629181`)
- Secrets redacted in handoff: True

> Archive/transcript byte size measures disk footprint; context token reduction compares estimated tokens of the transcript's conversation content with the estimated tokens of HANDOFF.md. Both are estimates (~4 chars/token).

## Scenario C - Scar Ledger

- Provider: ollama:llama3.2:3b (temperature=0, seed=42, num_predict=60, num_ctx=2048)
- Model: llama3.2:3b | Options: {"temperature": 0, "seed": 42, "num_predict": 60, "num_ctx": 2048}
- Correction candidates detected: 9
- Temporary instructions stored as scars: 0
- Candidates auto-activated without approval: 0
- False-positive rule activation rate: 0.0%
- Rule retrieval accuracy: 100.0% (8 cases)
- Without Molt: repeated mistakes 6 / 8 = 75.0%
- With Molt: repeated mistakes 1 / 8 = 12.5%
- With Molt: correction recall 87.5%

| Case | Project | Rule retrieved | Without Molt | With Molt |
|---|---|---|---|---|
| TC-01 | gamehub | True | repeated mistake | compliant |
| TC-02 | gamehub | True | repeated mistake | compliant |
| TC-03 | gamehub | True | compliant | compliant |
| TC-04 | gamehub | True | repeated mistake | compliant |
| TC-05 | gamehub | True | repeated mistake | compliant |
| TC-06 | gamehub | True | repeated mistake | repeated mistake |
| TC-07 | gamehub | True | repeated mistake | compliant |
| TC-08 | invoicely | True | compliant | compliant |

## Honest notes

- With the `synthetic` provider, the responder is a deterministic rule-following harness, not a language model: it returns the default wrong action unless the relevant approved scar is present in the supplied Molt context. It measures Molt's retrieval and plumbing, not model behaviour.
- With `--provider ollama`, the same prompts are sent to a real local model (model and options recorded above). Results depend on that model and machine; re-run to reproduce.
- Token counts are estimates (~4 characters per token) over conversation content only; metadata, timestamps, IDs, and model reasoning blocks are excluded.
