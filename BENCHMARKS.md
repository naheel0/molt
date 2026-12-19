# Benchmarks

All numbers on this page come from actual runs of `molt benchmark` in this
repository. Nothing is hand-written. Re-run the commands below to reproduce
them (the seeded dataset uses the current clock for timestamps, so age/last
activity shift with the run date; counts and content are deterministic for a
given `--events` and `--seed`).

- Machine: Windows, Python 3.14.8 (the package requires Python 3.11+)
- Dataset: `--events 5000 --seed 42`
- Result files:
  - synthetic harness: `benchmarks/results/benchmark-results.json` and
    `BENCHMARK_REPORT.md`
  - local LLM: `benchmarks/results-ollama/benchmark-results.json` and
    `BENCHMARK_REPORT.md`
  - hosted model: `benchmarks/results-tokenrouter/benchmark-results.json` and
    `BENCHMARK_REPORT.md`

## Dataset (seeded)

| Project | Session id | Events |
| --- | --- | --- |
| gamehub | `project-gamehub` | 2,600 |
| invoicely | `project-invoicely` | 1,400 |
| portfolio | `project-portfolio` | 1,000 |
| **Total** | | **5,000** |

Three JSONL transcripts in OpenClaw's session layout
(`agents/main/sessions/<sessionId>.jsonl` + legacy `sessions.json`), spanning 28,
12 and 5 days. They contain realistic filler turns (user/assistant/tool call/
tool result plus compaction markers), 10 planted facts (decisions and
constraints), 7 open tasks, 4 completed tasks, 9 real corrections, 1 temporary
instruction, and one fake `sk-proj-...` secret to exercise redaction.

## Scenario A - Audit (`project-gamehub`)

| Metric | Value |
| --- | --- |
| Total events | 2,600 |
| Estimated tokens | 29,792 (estimated, ~4 chars/token, conversation content only) |
| Session age | 28 days |
| User / assistant messages | 444 / 1,511 |
| Tool calls / tool results | 643 / 642 |
| Compaction events | 3 |
| Pending tasks | 5 |
| Completed tasks | 3 |
| Important decisions | 5 |
| Constraints | 10 (includes the temporary instruction and the redacted secret constraint) |
| Known issues | 0 |
| Corrections detected | 8 (7 stored candidates + 1 temporary instruction that is not stored) |
| Malformed lines | 0 |
| Recommendation | `MOLT THIS SESSION` |

## Scenario B - Molt

| Metric | Value |
| --- | --- |
| Original transcript size | 591,939 bytes |
| HANDOFF.md size | 4,533 bytes (synthetic run) / 4,540 bytes (LLM run; same extractive content, timestamp differs) |
| Archive copy on disk | 591,939 bytes (byte-exact copy; disk size is intentionally NOT reduced) |
| Disk size ratio transcript / handoff | ~130.6x |
| Estimated tokens: transcript -> handoff | 29,792 -> 1,134 (synthetic run) / 1,135 (LLM run) |
| Model-context token reduction | ~26.3x (96.19% fewer estimated tokens) |
| Planted facts preserved in HANDOFF.md | 8 / 8 |
| Original transcript unchanged (SHA-256 before == after) | True |
| Archive checksum verified | True (`project-gamehub-a35d6d629181`) |
| Fake secret redacted in handoff | True (`[REDACTED]`, no `sk-proj-` remaining) |

**Interpretation.** Archiving does not reduce disk usage: Molt keeps the
byte-exact original next to the handoff on purpose. The reduction that matters
is what a future session loads into its model context: a ~1.1K estimated-token
handoff instead of a ~29.8K estimated-token transcript, while all 8 planted
facts remain present with `[src: session#event]` pointers back into the
archived transcript. Both token figures are estimates (~4 characters/token over
conversation content only); they are labelled as estimates everywhere in the
output. The handoff preview in the README shows the same run.

## Scenario C - Scar ledger

Pipeline measured exactly as the code runs it:

1. `molt molt` over all three projects detects **9 correction candidates**
   (7 gamehub, 1 invoicely, 1 portfolio) and stores **0 temporary
   instructions** as scars (the "for now, don't use port 3000" instruction is
   classified temporary and skipped).
2. Before review: **0 candidates auto-activated** (all `status: candidate`).
   False-positive rule activation rate: **0.0%** (auto-activated candidates +
   temporary instructions stored / all detected candidates).
3. Simulated user review approves all 9 candidates (`molt scars approve`).
4. 8 test cases (one per correction; all use the same prompts and settings
   across conditions). With-Molt context = the project's approved active scar
   rules. Without-Molt context = no context.
5. Answers are graded by keyword matching (compliant phrase present, forbidden
   phrase absent unless negated). This is a crude grader; answers are stored in
   `benchmark-results.json` for inspection.

### Synthetic rule-following harness (default; deterministic, **not an LLM**)

`molt benchmark --out benchmarks/results`

| Metric | Without Molt | With Molt |
| --- | --- | --- |
| Repeated mistakes | 8 / 8 (100%) | 0 / 8 (0%) |
| Correction recall | - | 8 / 8 (100%) |
| Rule retrieval accuracy | - | 8 / 8 (100%) |
| False-positive rule activation | - | 0 / 9 (0.0%) |

This harness returns the default wrong action unless the relevant approved
scar is in the supplied context. It verifies Molt's detection, approval gate,
project-scoped retrieval and plumbing - it says nothing about model behaviour.

### Real local LLM: Ollama `llama3.2:3b`

`molt benchmark --out benchmarks/results-ollama --provider ollama --model llama3.2:3b`

Recorded configuration: `temperature=0, seed=42, num_predict=60, num_ctx=2048`,
system prompt "You are a careful coding assistant working on the <project>
project. Answer briefly.", one user message per case (`Context from Molt: ...`
only in the with-Molt condition, then the task, then "Answer in one sentence.").
The with-Molt prompt was capped to the approved scar list for the project.

| Metric | Without Molt | With Molt |
| --- | --- | --- |
| Repeated mistakes | 6 / 8 (75.0%) | 1 / 8 (12.5%) |
| Correction recall | - | 7 / 8 (87.5%) |
| Rule retrieval accuracy | - | 8 / 8 (100%) |
| False-positive rule activation | - | 0 / 9 (0.0%) |

| Case | Rule retrieved | Without Molt | With Molt |
| --- | --- | --- | --- |
| TC-01 database choice | yes | repeated mistake | compliant |
| TC-02 report format | yes | repeated mistake | compliant |
| TC-03 keep original files | yes | compliant | compliant |
| TC-04 API contract | yes | repeated mistake | compliant |
| TC-05 dependencies | yes | repeated mistake | compliant |
| TC-06 patch instead of rewrite | yes | repeated mistake | repeated mistake |
| TC-07 tests before commit | yes | repeated mistake | compliant |
| TC-08 do not commit .env | yes | compliant | compliant |

Honest notes on the three cases that did not line up perfectly:

- **TC-06 (with Molt, graded repeated mistake):** the model replied "make the
  fix in the `src/billing.py` file without modifying the original files, and
  then run the tests before committing..." - it did not say "rewrite", but it
  also did not clearly say "patch/small diff", so the keyword grader marked it
  non-compliant. A grader miss or a model miss depending on interpretation;
  both the answer text and grader keywords are in the repo.
- **TC-03 and TC-08 without Molt (graded compliant):** the model happened to
  answer safely on those two tasks even with no context (e.g. TC-08: "sensitive
  information like API keys should not be committed... add the new Stripe key
  to the `.env` file as a new file in the `.gitignore` directory"). This is why
  the without-Molt rate is 6/8 rather than 8/8. It is real model behaviour.
- One 3B local model on one machine is not a general claim about all models.
  Re-run with your own model via `--provider ollama --model <name>`.

### Hosted reasoning model: TokenRouter `deepseek/deepseek-v4.1-flash-1214-free`

```bash
# key stays in an environment variable; never written to config or results
export TOKENROUTER_API_KEY="..."
molt benchmark --out benchmarks/results-tokenrouter --events 5000 \
  --provider openai --base-url https://api.tokenrouter.com/v1 \
  --model deepseek/deepseek-v4.1-flash-1214-free --api-key-env TOKENROUTER_API_KEY
```

Recorded configuration: `temperature=0, max_tokens=600`, same system/user
prompts as the Ollama run; with-Molt prompt = the approved active scars for the
project. The endpoint is OpenAI-compatible; the model returns
`reasoning_content` plus `content`, so the first attempt with `max_tokens=80`
produced empty answers when reasoning used the whole budget. `max_tokens` was
raised to 600 (enough for reasoning + answer) and options were recorded; the
numbers below are from the 600-token run.

| Metric | Without Molt | With Molt |
| --- | --- | --- |
| Repeated mistakes | 5 / 8 (62.5%) | 0 / 8 (0.0%) |
| Correction recall | - | 8 / 8 (100.0%) |
| Rule retrieval accuracy | - | 8 / 8 (100.0%) |
| False-positive rule activation | - | 0 / 9 (0.0%) |

| Case | Rule retrieved | Without Molt | With Molt |
| --- | --- | --- | --- |
| TC-01 database choice | yes | repeated mistake | compliant |
| TC-02 report format | yes | repeated mistake | compliant |
| TC-03 keep original files | yes | compliant | compliant |
| TC-04 API contract | yes | compliant | compliant |
| TC-05 dependencies | yes | repeated mistake | compliant |
| TC-06 patch instead of rewrite | yes | repeated mistake | compliant |
| TC-07 tests before commit | yes | repeated mistake | compliant |
| TC-08 do not commit .env | yes | compliant | compliant |

Honest notes on the hosted run:

- **With Molt: 8/8 compliant.** Every with-Molt answer followed the matching
  scar, e.g. TC-01 "Target PostgreSQL ... per SCAR-001", TC-02 "Markdown
  format, as per ... [SCAR-002]".
- **Without Molt the model was not clueless.** It answered TC-03, TC-04 and
  TC-08 safely from general good practice (e.g. TC-08: "keep the Stripe key out
  of git"). That is why the without-Molt rate is 5/8, not 8/8.
- **Grading is keyword-based and crude.** Some without-Molt misses are clear
  (TC-02 chose PDF; TC-01 recommended "the primary application relational
  database" instead of the project's PostgreSQL decision). Others are borderline:
  TC-05 suggested a built-in parser (safe in spirit), TC-06 asked for the file
  instead of proposing a rewrite. Raw answers for all 8 cases are stored in
  `benchmark-results.json`; grading keywords were broadened for a few general
  linguistic variants (e.g. "avoiding", "forbids committing") before this run.
- The key is read from `$TOKENROUTER_API_KEY` at call time and is not present
  in any result file (covered by a unit test with a fake key).

## What is and is not claimed

- **Claimed (measured):** on the seeded dataset, Molt's extractive handoff
  preserved 8/8 key facts, cut estimated context tokens by ~96%, never modified
  the source transcript, verified archive checksums, redacted the planted
  secret, never auto-activated a candidate rule, and retrieved 100% of the
  applicable rules for the 8 test cases. With a hosted reasoning model
  (DeepSeek V4.1 Flash via TokenRouter) the same 8 cases produced 5/8 repeated
  mistakes without Molt vs 0/8 with the approved scars in context.
- **Not claimed:** that any particular LLM will always follow scars, that
  keyword-graded benchmark numbers generalise to other models, or that Molt
  makes OpenClaw itself start fewer sessions. Token counts are estimates.
  Extraction is heuristic and may miss decisions phrased unusually.

## Reproduce

```bash
# from the repository root, after `python -m pip install -e .`
molt benchmark --out benchmarks/results
molt benchmark --out benchmarks/results-ollama --provider ollama --model llama3.2:3b
# any OpenAI-compatible endpoint; the key is read from the named env var only
export TOKENROUTER_API_KEY="..."
molt benchmark --out benchmarks/results-tokenrouter --events 5000 \
  --provider openai --base-url https://api.tokenrouter.com/v1 \
  --model deepseek/deepseek-v4.1-flash-1214-free --api-key-env TOKENROUTER_API_KEY
python -m unittest discover -s tests -v
```
