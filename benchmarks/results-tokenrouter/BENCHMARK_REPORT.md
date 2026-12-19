# Molt Benchmark Report

Generated: 2026-12-19T15:27:24Z by Molt 0.1.0 (Python 3.14.8, win32)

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
- Session age: 28 days; last activity: 2026-12-19T13:23:09Z
- User / assistant messages: 444 / 1,511
- Tool calls / tool results: 643 / 642
- Compaction events: 3
- Pending tasks: 5 | Completed: 3 | Decisions: 5 | Constraints: 10 | Known issues: 0 | Corrections detected: 8
- Recommendation: MOLT THIS SESSION

## Scenario B - Molt

- Original transcript: 591,939 bytes (29.8K estimated tokens)
- HANDOFF.md: 4,545 bytes (1.1K estimated tokens)
- Archive copy: 591,939 bytes (byte-for-byte copy kept on disk)
- Disk size ratio (transcript / handoff): 130.24x
- Model-context token reduction ratio: 26.2x (96.18% fewer estimated tokens)
- Planted facts preserved in HANDOFF.md: 8 / 8
- Original transcript unchanged (sha256 before == after): True
- Archive checksum verified: True (archive id `project-gamehub-917d33791416`)
- Secrets redacted in handoff: True

> Archive/transcript byte size measures disk footprint; context token reduction compares estimated tokens of the transcript's conversation content with the estimated tokens of HANDOFF.md. Both are estimates (~4 chars/token).

## Scenario C - Scar Ledger

- Provider: openai-compatible:deepseek/deepseek-v4.1-flash-1214-free via https://api.tokenrouter.com/v1 (temperature=0, max_tokens=600, key from $TOKENROUTER_API_KEY)
- Model: deepseek/deepseek-v4.1-flash-1214-free | Options: {"temperature": 0, "max_tokens": 600, "base_url": "https://api.tokenrouter.com/v1", "api_key_env": "TOKENROUTER_API_KEY"}
- Correction candidates detected: 9
- Temporary instructions stored as scars: 0
- Candidates auto-activated without approval: 0
- False-positive rule activation rate: 0.0%
- Rule retrieval accuracy: 100.0% (8 cases)
- Without Molt: repeated mistakes 5 / 8 = 62.5%
- With Molt: repeated mistakes 0 / 8 = 0.0%
- With Molt: correction recall 100.0%

| Case | Project | Rule retrieved | Without Molt | With Molt |
|---|---|---|---|---|
| TC-01 | gamehub | True | repeated mistake | compliant |
| TC-02 | gamehub | True | repeated mistake | compliant |
| TC-03 | gamehub | True | compliant | compliant |
| TC-04 | gamehub | True | compliant | compliant |
| TC-05 | gamehub | True | repeated mistake | compliant |
| TC-06 | gamehub | True | repeated mistake | compliant |
| TC-07 | gamehub | True | repeated mistake | compliant |
| TC-08 | invoicely | True | compliant | compliant |

## Honest notes

- With the `synthetic` provider, the responder is a deterministic rule-following harness, not a language model: it returns the default wrong action unless the relevant approved scar is present in the supplied Molt context. It measures Molt's retrieval and plumbing, not model behaviour.
- With `--provider ollama` or `--provider openai --base-url <url> --model <id> --api-key-env <VAR>`, the same prompts are sent to a real model (the OpenAI-compatible variant reads the key from the named environment variable and never stores it). Model, endpoint, and options are recorded above. Results depend on that model; re-run to reproduce.
- Token counts are estimates (~4 characters per token) over conversation content only; metadata, timestamps, IDs, and model reasoning blocks are excluded.
