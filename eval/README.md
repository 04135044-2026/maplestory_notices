# Frozen HTTP evaluation

## Reward classes gold (ticket 49)

`eval/reward-classes-gold.jsonl` contains the maintainer-reviewed reward
classifications: 119 rows, with 40 `dev` rows and 79 `test` rows. It is a
byte-for-byte copy of the approved LF version of
`.scratch/python-rewrite/49-stage2/gold-v2.jsonl`. SHA-256:
`9ff0a9685fde1ec6ff8588820ba9ff9532ed044b3100407d9b590de361cfef93`.
`eval/.gitattributes` disables text conversion for this file to preserve its bytes.

The original 11 annotation principles are preserved verbatim in
`eval/reward-classes-principles-v2.md` from the reviewed
`.scratch/python-rewrite/49-stage2/gold-v2.md`. Its SHA-256 remains
`1097eca309b035d499d9157a5ad652e6182a0fb63e3d1b7d87a6beef16a876d2`.
`eval/reward-classes-principles.md` is the current maintenance version consumed
by the classification prompt.

Only rows with `split == "dev"` may be used to adjust the prompt. Run the `test`
split once, after freezing the prompt. Do not edit the frozen gold file; any
correction requires a new file and SHA-256. All 119 rows have `not_item == false`:
evaluate false exclusions of real items, but do not calculate not-item recall.

Stage 3 review found that the reviewed annotation principles already included
11 test names as examples: g005, g009, g015, g040, g049, g053, g060, g099,
g100, g101 and g121. The original 79-row scores therefore include example
leakage. Excluding these 11 rows from the existing results gives 67/68 correct
big classes (98.53%) and 62/68 correct fine classes (91.18%); all six errors
remain and the preregistered thresholds still pass. This is an offline
recalculation, not another model run. Future annotation principles and prompt
examples must not use test names. Do not rerun this frozen test split.

### Reward classification workflow

The fixed taxonomy lives in `app/reward_classes.py`. Effective classes resolve
name corrections first, then category terms, model labels and the legacy rules.
Name corrections are append-only versions; clearing or restoring a correction
adds another version. Source imports cannot write either classification table.

`eval/reward-classes-prompts.json` records each prompt version, its SHA-256 and
the approved principles SHA-256. Version 2 adds only five reviewed dev examples;
the principles are unchanged. Do not tune the frozen prompt using test results.

Version 3 (`reward-class-v3-27961282fc64`) adds the maintainer-approved principle
10 clarification: minigame-only skills and equipment that do not affect the
player character are not items, while awarded points remain activity currency
under principle 4. No test-name examples were added. The current principles
SHA-256 is `4b957b53e90c1ae902d69f29d8947503772adeda3bf522df2253c5038b8ce567`;
the prompt SHA-256 is `27961282fc647ef0b5e4b461eb92da4280927395d4b5c7d08d0fec230cb05b5d`.
It is frozen for future generation, not evaluated: no paid runs were repeated.
The existing 622 labels and 33 historical calls retain v2; the completed rollout
remains explicitly bound to its archived v2 principles and prompt identity.
Use a new CLI output directory for v3. Old run manifests and test locks remain
unchanged and cannot silently resume using a different prompt.

Use an isolated, migrated `maple_test` schema for development. The maintenance
CLI defaults to planning; without `--input`, it reads unclassified current names
from the selected database in a read-only transaction. A candidate JSON file can
instead be supplied with `--input`. For example:

```powershell
uv run --no-sync python -m app.reward_class_cli --schema py_test_<uuid> --output eval/results/reward-classes/all
uv run --no-sync python -m app.reward_class_cli generate --input <candidates.json> --schema py_test_<uuid> --output eval/results/reward-classes/all
uv run --no-sync python -m app.reward_class_cli apply --apply --input <candidates.json> --schema py_test_<uuid> --output eval/results/reward-classes/all
```

The plan prints name and estimated batch counts without calling a model.
Generation uses the website Gemini model and fallbacks, strict structured
output, one atomic checkpoint per batch, and per-attempt `model_calls` records
with purpose `獎勵分類`. Call records contain input hashes and sanitized attempt
metadata, never prompt text or credentials. Invalid labels remain uncertain
and fall back to legacy rules until reviewed. Resume with the same command:
completed batches are skipped and input/prompt changes are rejected. If call
recording fails, repair the missing records before resuming or applying.
An interrupted batch without a result checkpoint requires checking its saved
call records before continuing; it is not silently submitted a second time.
Only documented 429/503/504 failures without received output may be retried
with `--retry-service`; classification mistakes are never retried as service errors.
Applying classifications requires `--apply` and database revision
`0023_reward_classes` or `0024_reward_class_jobs`. The private classification
page and its durable background jobs require `0024_reward_class_jobs`.
Production application belongs to ticket 49 stage 5.

For evaluation, use `generate --split dev` and `score --split dev` in a dev
output directory. Freeze with `freeze --output <evaluation-root>`, then use
`generate --split test --output <evaluation-root>/test` and `score --split test`.
The root stores a single test-run identity, and the test directory keeps its
batch checkpoints. Keep that root for resumability and to prevent a second test
run. If the preregistered thresholds fail, stop and report the errors to the
maintainer. Do not start the full classification run or apply its results.

## Hybrid threshold evaluation

The separate 16-question search-trap supplement is
`eval/questions-traps-supplement.jsonl`, copied byte-for-byte from its approved
final version. SHA-256:
`46acee60da72bb3dad8f1ebb5acebe59280ec8b38dffd75ccdcc758b1a4ce4cd`.
The original 63-question file and its hash remain unchanged. Answer-layer traps
are not included in this evaluation.

```powershell
uv run --extra retrieval python -m app.hybrid_eval --state eval/results/python-vector-28-final/state.json --output eval/results/python-hybrid-29
uv run --project eval python eval/hybrid_report.py --root eval/results/python-hybrid-29
```

The command reuses the pinned e5 model and retained issue 28 vector schema.
It validates the exact method/block document identities, uses read-only
`maple_test` transactions, and never rebuilds vectors, imports data or runs a
migration. The model is loaded once for both compositions and phases. Use a new
output directory for every complete evaluation.

First it observes both unthresholded vector and hybrid modes on the 38 original
search questions and 16 supplemental traps. Only after both compositions finish
does it calculate `curves.json` offline. Each observed top-one distance is an exact
candidate cut, with an additional null/no-threshold candidate. Recall admissibility
uses rational arithmetic: no more than 1/20 absolute recall loss from the
unthresholded hybrid baseline. Among admissible cuts it maximizes correct trap
rejections, then chooses the largest cut (null is the widest). No rounded distances
or fixed grid steps affect selection.

The selected values are then passed into fresh HTTP adapters for independent formal
runs, each checked against its frozen curve point. `/eval/info` records the static
threshold. The adapter never reads questions or gold IDs: it calls name search with
the full question, prepends unique name-hit methods to vector methods and caps the
result at 12 different methods. Activity-only name hits preserve their null method
ID at the front and do not consume method ranks. Any name hit bypasses rejection;
otherwise only a vector top-one distance strictly greater than the threshold
rejects the whole result. Equality is accepted, and there is no per-row threshold
filter on the returned vector tail.

`comparison.json`/`comparison.md` list scores, original/supplemental trap splits,
false not-found IDs, name-hit/order/rejection effects and nearby curve points.
All curves and raw results stay under ignored `eval/results/`. The same 18 traps
select and score the thresholds; there is no independent validation set, so trap
scores are optimistic. No threshold is deployed to the website by this tool.

## Python vector evaluation

Install local embedding integrations with `uv sync --locked --extra retrieval`.
The Python adapter uses the unchanged `run.evaluate()` and `scoring.py` through
the HTTP v1 contract; programmatic mode names support each model/composition
without changing the frozen runner's existing Node CLI choices.

```powershell
uv run --extra retrieval python -m app.vector_eval init --state eval/results/python-vector-28-final/state.json
uv run --extra retrieval python -m app.vector_eval run --state eval/results/python-vector-28-final/state.json --model e5-small --composition method --keyword --output eval/results/python-vector-28-final/e5-method
uv run --extra retrieval python -m app.vector_eval run --state eval/results/python-vector-28-final/state.json --model e5-small --composition block --output eval/results/python-vector-28-final/e5-block
uv run --extra retrieval python -m app.vector_eval run --state eval/results/python-vector-28-final/state.json --model bge-small --composition method --output eval/results/python-vector-28-final/bge-method
uv run --extra retrieval python -m app.vector_eval run --state eval/results/python-vector-28-final/state.json --model bge-small --composition block --output eval/results/python-vector-28-final/bge-block
uv run --extra retrieval python -m app.vector_eval run --state eval/results/python-vector-28-final/state.json --model embeddinggemma --composition method --output eval/results/python-vector-28-final/gemma-method
uv run --extra retrieval python -m app.vector_eval run --state eval/results/python-vector-28-final/state.json --model embeddinggemma --composition block --output eval/results/python-vector-28-final/gemma-block
```

`init` only accepts the configured `maple_test` database, creates a random
`py_test_<uuid>` schema, migrates it through an externally supplied test connection,
and loads the hash-verified frozen backup with the Python importer. Do not run
`alembic upgrade head` against `maple_py` for this evaluation. No website route
is changed. All requests are local, search-only, and contain no expected IDs.
Answer and organization endpoints reject requests as unsupported.

Each run loads just one model on CPU (or uses the installed Ollama embeddinggemma).
Model settings record immutable HF revision/Ollama digest, query/document prefixes,
and token limit; `--revision` can pin the recorded revision on a repeat run.
E5 follows its [model card](https://huggingface.co/intfloat/multilingual-e5-small)
(`query: ` / `passage: `); BGE uses the Chinese query instruction from its
[model card](https://huggingface.co/BAAI/bge-small-zh-v1.5), without a passage prefix.
Embeddinggemma uses the Node model's unchanged digest and no explicit prefix;
Ollama truncates to the recorded context limit, unlike Node's `truncate: false`.

Only current methods are indexed, including ended and agent methods; activity-only
results are not invented. Documents contain activity/method titles plus own source
text, never shared blocks. Agent methods without official own text may use their
existing saved source text, explicitly marked as non-original in both document
and result. Methods with no usable text still participate using titles only;
their IDs are listed in `candidate_pools.title_only_methods`.
Block documents with real source text reference `original_blocks`; synthetic
fallback/title-only documents have a null block FK, never a fabricated original ID.

The owned `retrieval_vectors` table stores variable-dimension pgvector vectors,
method/version and optional block foreign keys, settings identity and document
text hashes. No LangChain-managed tables or indexes are created. Exact cosine
ranking takes the minimum block distance per method, breaks ties by catalog/source
order, and returns at most 12 distinct methods with no rejection threshold.
All method distances remain in the private trace for later threshold analysis.
Methods from superseded activity versions are excluded.

`report.json` and `details.jsonl` are produced by the existing scorer;
`distances.json` records top-one and first-correct distances/ranks across the whole
candidate ranking, including whether the correct method is outside the top 12.
`performance.json` records model loading and index-build time, mean HTTP query
latency, 100-ms sampled peak working set (Python plus all Ollama processes), and
agent/non-agent question strata. These are sampled process RSS values, not a
claim about total system memory or an exact kernel peak. Gold IDs are read only
by the scorer and post-evaluation reporting, never the adapter/indexer.

Repeat runs reuse the same state/schema and model settings; unchanged document
hashes do not call embeddings again. Every group verifies a second index build
embeds zero documents. Use a new output directory for every scored run.
State, model files, official source text and raw results remain private and ignored.
When the retained evaluation cache is no longer needed, remove only its recorded
private schema with:

```powershell
uv run python -m app.vector_eval cleanup --state eval/results/python-vector-28-final/state.json
```

## Issue 09: all-activity vector diagnostic

The `vector-all` mode removes both status and reward-claim-availability filters from the candidate documents. It keeps the original text fields, 900-character method context, document keys, embedding model, PostgreSQL cosine-distance threshold (0.45), and result cap (12). This is an eval-only diagnostic, not the website's current behavior. Other factors such as representation and the distance threshold still affect the score.

```powershell
node --env-file-if-exists=.env eval/node_adapter.mjs --search-only --run-label eval09
uv run --project eval --no-python-downloads python eval/run.py --base-url http://127.0.0.1:PORT --level search --modes vector-all --organization skip --questions-sha256 2882dfcc754ed3d7875f715cf26a988808f7b9026c1840b9dd3aebc4863fb84d --snapshot-sha256 85dbe16acdea772f6847f5dd3116069497d8a0673474923162afe78c0b0c38ad --fixed-now 2026-10-22T04:00:00.000Z --output eval/results/node-vector-all-NEW-RUN
uv run --project eval --no-python-downloads python eval/compare.py --diagnostic eval/results/node-vector-all-NEW-RUN
```

`--level search` selects the 38 search questions while hashing the entire unchanged 63-question file. The adapter's `--search-only` flag disables answer/organization endpoints and does not initialize a Codex generator. The run uses a fresh `maple_test` namespace. `/eval/info` records both candidate pools' complete activity/method ID sets. `compare.py` writes only into the new diagnostic directory; it reads the issue 06 baseline without modifying it and distinguishes fully excluded, partially excluded, and after-top-five activity rescues. Stop the adapter afterward with `DELETE /eval/session` as described below.

This Python 3.12 tool scores a system through HTTP JSON. It has no third-party Python dependencies; `uv.lock` pins the environment. Run commands from the repository root. Install the Node adapter dependencies with `npm ci --prefix legacy`; its original application modules and dependencies live in `legacy/`. The question file is frozen: do not edit it to improve scores.

```powershell
uv run --project eval --no-python-downloads python -m unittest discover -s eval/tests -v
node --test eval/tests/*.test.mjs
```

## Node baseline

Start Ollama manually with `embeddinggemma` available. Set `MAPLE_TEST_DATABASE_URL` in your local `.env` to the dedicated `127.0.0.1:5433/maple_test` database. Never point it at `maple_native` or `maple_py`.

```powershell
node --env-file-if-exists=.env eval/node_adapter.mjs --provider codex --model gpt-6.1-sol
```

The startup JSON prints `base_url`. The adapter restores the frozen backup into a new private directory and a random PostgreSQL namespace, then verifies that its catalog IDs equal the original website's activity list. Existing Node application files are imported, never edited. This is a transport adapter, not a replacement retrieval or generation implementation.

```powershell
uv run --project eval --no-python-downloads python eval/run.py --base-url http://127.0.0.1:PORT --questions-sha256 2882dfcc754ed3d7875f715cf26a988808f7b9026c1840b9dd3aebc4863fb84d --snapshot-sha256 85dbe16acdea772f6847f5dd3116069497d8a0673474923162afe78c0b0c38ad --fixed-now 2026-10-22T04:00:00.000Z --output eval/results/node-baseline --organization reuse
```

The runner uses `urllib` HTTP requests only; it does not read the private backup, call Node functions, or send expected answer IDs to the application. For answer questions, the expected activity selects the single-activity context supplied to the system. Expected methods and sources stay in the scorer.

`--resume` continues an interrupted run with the same frozen question hash, implementation/scorer hashes, system identity, model, clock, and scoring modes. The Node implementation hash covers the adapter and original `legacy/src/*.mjs` and legacy dependency manifests; the scorer hash covers the Python runner, scoring module and uv lockfile. Completed requests, including errors and wrong answers, are retained rather than selectively retried. Use another output directory for a new run. Exit code 0 means all requests finished without transport/application errors, 1 means requests included errors, and 2 means a configuration problem or an Ollama outage stopped the run. Quality failures alone do not change the exit code; read the scores.

Stop the Node adapter with Ctrl+C, or `DELETE /eval/session`. This removes only its exact random namespace's saved files and vectors in `maple_test`, closes the pool, and writes `closed.json` in its retained private directory. It never drops shared tables. The question file and both frozen backups remain untouched.

`eval/results/`, the restored corpus, raw responses, facts, and logs are private and Git-ignored. Do not publish these artifacts: they can contain official source text. `report.json` records question/snapshot hashes, model/provider, embedding model, clock, source counts, and aggregate scores; `details.jsonl` preserves every response, ranking, citation, error, latency, and model attempt. `configuration.json` guards resumability. The adapter also keeps `requests.jsonl` with original error stacks.

The frozen `node-baseline-2026-11-23-final` result also retains an `implementation/` source archive matching its recorded implementation/scorer hashes. A subsequent change isolates raw organization-generation framing from player-question framing; it affects only the optional organization rerun path, which the baseline did not execute. The recorded baseline hashes identify the code actually used, not an unexecuted revision.

## Issue 30: player answers and complete pipeline (evaluation only)

**Recovery policy revised before the November 27 runs (qa-recovery-v1):**
For Python player QA only, `GENERATION_FAILED` requests with no model output
are retried for HTTP 429/503/504, timeouts, or connection failures, based solely
on sanitized attempt traces. Each question gets at most two additional rounds,
persisted across resumes. A malformed model reply, invalid citation, refusal,
or incomplete answer remains scored and is never retried. The original Codex
transport's 180-second 502 timeout is recognized from its recorded trace;
new transport failures retain the sanitized connection error code. Other 502s
are not assumed to be service failures. No question text or gold is inspected.
Replaced failures remain in `recovery-history.jsonl` with the original result
and round number. Successful responses and terminal errors are in `details.jsonl`.

Decision 5 (2026-11-27): 評估端造成的傳輸逾時或連線錯誤（系統沒有收到任何回應，也沒有生成 trace），視同沒有產出，可以補跑。
This exception depends only on error type and absence of any response, never on
the question or its score. Evaluator `TimeoutError` / `URLError` gets exactly one
additional question attempt. Its original row remains in recovery-history;
the one-replay limit persists even if the replay fails with a different error.
Any received response, including malformed output, is excluded from this rule.

**Paid-run recovery revision (qa-recovery-v2, fixed before the fresh run):**
Three consecutive output-free service failures whose last attempted model has
only 429 attempts stop the entire provider run, including across dataset
boundaries. Earlier models may have 503, 504 or other eligible service failures;
primary 503 plus fallback 429 therefore counts. Any model output, including a
malformed response, prevents quota classification. These attempts go to
`quota-stops.jsonl` with UTC time, group, question IDs and attempt traces; they
are absent from scored details and consume no recovery round. Up to two pending
429 results are checkpointed in `quota-pending.jsonl` so an interrupted process
can continue the stop decision. An isolated 429 consumes a round normally.
`quota-tail.jsonl` also preserves a streak at a completed dataset boundary;
restarting the process does not reset that streak. Pending responses take
precedence over their older failed result when deciding which questions to skip.
Resume after the provider's quota resets; do not rotate keys, change the model
chain, or alter qa-v1. A stop leaves `integrity.json` marked incomplete.

The old Gemini run (five output-free failures, no fallback) is archived in full
as `gemini-aborted-<UTC timestamp>`; the new Gemini run starts afresh using
`gemini-3.8-flash` with `gemini-3.6-flash` as fallback, both configured by the
maintainer in `.env`. The interval is recorded in each manifest. If fallback
answers dominate, results primarily describe 3.6-flash.

After paid API access was enabled, the entire interrupted free-tier run (24
fallback answers, no primary answers) is archived as
`gemini-free-tier-<UTC timestamp>`. None of those answers enters the fresh paid
83-question run. The model chain, qa-v1 prompt, fixed corpus and clock stay the
same; the limiter reads the current interval from `.env`. All code and tests,
including reporting, are frozen before the paid run begins; no mid-run upgrades.

The existing Codex run is backed up in full before the recovery-policy upgrade.
A private `recovery-upgrade.json` records the before/after implementation and
runner hashes. Only the approved recovery runner, resume normalization, and
sanitized trace fields change; prompt, evidence, retrieval, scoring rules,
model, clock, frozen inputs and all existing details remain unchanged. Previous
implementation archives and configurations remain in the backup. Subsequent
`--resume` requires the exact upgraded identity again; there is no general
override for changed configurations. New detail rows record their implementation
hash explicitly. The original Node baseline and other evaluation modes retain
their original no-retry policy.

The pipeline uses name-first e5-small block retrieval without a distance cutoff.
Only the first five distinct methods supply context: their current official own
and shared blocks, in source order, activity/method names and the fixed clock.
Activity-only hits do not become methods. Agent fallback text cannot be cited.
Single-activity answers receive all current official activity blocks instead.
The adapter validates model block IDs against the supplied canonical blocks and
maps valid IDs to their stored source IDs; invalid IDs remain explicitly invalid,
never guessed. No website endpoint or database migration is added.

Frozen QA traps: `questions-traps-qa.jsonl` is a byte-identical copy of the approved
four-question draft, SHA-256
`2f496fbbbeaad8a1dcc20c1644d7e314b7260981e41f06780eba688e8e0f5c30`.
The original 63-question and supplemental 16-question hashes remain unchanged.

**Scoring rules fixed before model evaluation (qa-v1):** `--level answer` keeps
the existing 25-question source-pair precision, incomplete ratio and rejection
rules unchanged. New `--level pipeline` selects the 38 original search questions,
the 16 supplemental search traps, or h001–h004 from their separate frozen files;
only the question is sent to `POST /eval/pipeline`. Missing expected ID arrays in
QA traps become empty scorer-side arrays; question file bytes are not rewritten.
All 36 answerable pipeline questions contribute to macro citation precision,
including zero for no citations. Micro sums correct/total distinct canonical
`(activity_id, block_id)` citations over those questions. A citation is correct if
its block belongs to an expected method or its canonical activity/source pair is
expected. Repeated blocks cannot inflate precision; different method associations
of the same shared block are grouped and any expected association suffices.
Invalid block IDs count as incorrect citations. Precision measures provenance,
not factual entailment. False rejection means incomplete, explicit refusal or
empty facts on an answerable question. The same signals earn trap rejection only
on successful requests. Errors never earn rejection credit. Trap counts split
q054/q055, s*, h*. A wrong answer for diagnostics is an error, false rejection,
zero correct citations or citation precision below one; record whether any
expected method was in the retrieved five. This does not grade answer completeness.

**Citation correction registered before the paid rerun:** the Python system now
returns only citations of facts it actually supplies; refusals have none, and
discarded facts contribute no public citations. The unchanged model citations,
including invalid IDs, are retained in `trace.model_citations` for audit.
`qa_report.py` reports two citation columns using the unchanged answer/pipeline
scorers: pre-registered (the old full model citation list) and corrected (only
blocks of supplied facts, empty on refusal). Codex's saved responses are corrected
offline without rerunning generation or editing details. New Gemini responses
already follow the corrected policy; their pre-registered column is reconstructed
from the trace. Node's frozen baseline is displayed unchanged, with corrected
shown as not applicable. This fixes the tested system, not the scoring rules,
and changes no model output. Both micro and macro appear in each citation column.

The existing false-rejection total is also split, on answerable pipeline questions
with successful requests, into full refusal (explicit refusal or no supplied
facts) and partial answer with incomplete=true (supplied facts, no refusal).
Errors remain separate; both categories list their IDs. Their union is exactly
the original false-rejection set. These categories do not grade factual entailment.

Providers explicitly opt in via `python -m app.qa_eval --provider gemini|codex`.
Install with `uv sync --locked --extra retrieval --extra qa`. Gemini reads only
local `.env`: `GEMINI_API_KEY`, `GEMINI_MODEL`; optional comma-separated
`GEMINI_FALLBACK_MODELS` and `QA_REQUEST_INTERVAL` (default 15 seconds between
attempt starts). Never put credentials in command arguments or result files.
Only actual model names/versions are recorded. Each 429/503/504 receives two retries
before LangChain `with_fallbacks` tries configured models
in order. Nontransient failures do not silently switch providers. Every attempt
records sanitized status, duration, model and usage. Failed completed questions
are retained by `--resume`, not selectively rerun. Codex is disabled unless
explicitly selected; it uses the original Node ChatGPT-login transport and
`gpt-6.1-sol`, wrapped as a custom LangChain ChatModel.

The fresh paid run uses 30- and 60-second backoffs (previously 1 and 2 seconds).
Numeric `retry_after` / `retry_delay` hints or numeric `Retry-After` headers can
increase this delay, up to 120 seconds; malformed, negative or nonfinite hints
fall back to the exponential delay. HTTP-date hints are not interpreted.
Only the chosen numeric delay enters the trace, never headers or exception text.
The QA runner's per-request HTTP timeout is 1800 seconds to accommodate retries
through both models. The limiter independently preserves the `.env` interval.

```powershell
uv run --extra retrieval --extra qa python -m app.qa_eval --provider gemini --state eval/results/python-vector-28-final/state.json --output eval/results/python-qa-30/gemini
uv run --extra retrieval --extra qa python -m app.qa_eval --provider codex --state eval/results/python-vector-28-final/state.json --output eval/results/python-qa-30/codex
```

Add `--resume` only to resume the same implementation, frozen files and provider
configuration. Both commands reuse only the retained private maple_test cache,
with read-only transactions, no rebuilding, generation tuning or gold in the
server. `/eval/info` records the configuration; `/eval/answer` retains its v1
question/activity contract; `/eval/pipeline` rejects activity/gold IDs. Structured
facts contain text and block IDs, incomplete/refused flags and a reason. Private
trace also records the provided blocks, retrieved five, top-one distance,
prompt version, actual answering model and all attempts. Raw results stay ignored.

## HTTP contract, version 1

Implement this contract on the future Python system to reuse the scorer:

| Request | Required response |
| --- | --- |
| `GET /eval/info` | `schema_version: 1`, `system`, `snapshot_sha256`, `fixed_now`, `provider`, `model`, `embedding_model`, `ollama_available`, `organization_baseline`, `organization_sources` |
| `POST /eval/search` with `question`, `mode` | Ordered `results` containing `activity_id`, nullable `method_id`; `not_found`; `retrieval_path`; `trace` |
| `POST /eval/answer` with `question`, `activity_id` | `facts`, `citations` with `activity_id` and canonical `source_id`, boolean `incomplete`, `refused`, `metadata`, `trace` |
| `POST /eval/organize` with `source_id` | `source_id`, `state` (`complete`, `partial`, `failed`), `timed_out`, and output/error plus `trace` |

Errors use non-2xx HTTP status and `error.code`; `OLLAMA_UNAVAILABLE` stops the runner. Errors cannot earn correct-rejection credit. Each trace lists embedding calls and each generation attempt's provider, actual model, duration, usage, success, and HTTP statuses. Only actual Gemini HTTP 503 triggers the Codex fallback. The frozen Node baseline uses the snapshot's Codex provider, explicitly selecting `gpt-6.1-sol`; it does not require Gemini credentials.

## What is scored

- `keyword` calls the original `searchCatalog` with the full unmodified question, matching the homepage name search. It includes ended activities according to the existing default filters.
- `vector` forces the original `rankByEmbedding`, using real PostgreSQL/pgvector and Ollama `embeddinggemma`, including the original distance threshold and 12-result cap.
- `semantic` calls the original `semanticSearch`: keyword/alias match first, vector fallback otherwise. The chosen path is recorded per question.
- Vector/semantic candidates use the original `semanticDocuments` current/claimable filtering. It is intentional that the keyword and semantic candidate policies differ: this is existing Node behavior. No query extraction, re-ranking, or availability fix is added by the adapter. The generative `/assist/search` route is a different feature and is not substituted for the retrieval baseline.

Methods are the ranking unit: duplicate reward rows with the same method ID collapse in first-occurrence order before taking the first five methods. Activity-only rows do not become invented methods. Activity metrics independently deduplicate activity IDs. For answerable questions, Recall@5 is the number of distinct expected IDs in the first five divided by `min(number of distinct expected IDs, 5)`; MRR uses the first matching rank across all returned unique IDs. Aggregates are macro means over answerable questions; errors score zero. Unanswerable questions use a separate rejection accuracy.

Source ID precision uses distinct `(activity_id, source_id)` pairs within each answer. Micro precision sums correct and total citations over all answer questions. Macro precision averages per-question precision, assigning zero to answers without citations. Repeated citations cannot inflate precision. An evaluation-only Symbol carries the original block ID through the original evidence-selection and Q1/Q2 renaming code; it is excluded from JSON and model input. Evidence selection runs only once. Sliced table rows retain their original block ID. Mapping errors fail the request rather than guess. The adapter tags model-written sources; it does not reclassify them as official blocks. Frozen answer questions intentionally avoid `agent-` activities.

An unanswerable answer question earns rejection credit only for `incomplete: true`, an explicit refusal, or empty facts. A successful search response earns rejection credit for no results or explicit `not_found: true`. Request failures never count as refusals. The incomplete ratio uses all answer questions as its denominator, with errors separately counted. Citation scores measure source IDs, not whether every generated statement is factually correct; raw responses support later review.

## Organization evaluation

### Issue 32: org-v1 (registered before the formal run)

**Mid-run policy amendment, approved by the maintainer after the HTTP 402 stop
(org-402-v1):** This was added during execution, not pre-registered before the
original calls. Only a failed HTTP 402 attempt with absolutely no model output
is a payment/quota pause. Any output, including malformed output, keeps the
original scoring/recovery rules. On the first output-free 402, do not retry or
switch to a fallback; immediately stop the entire run. Generator already treats
402 as nontransient, and the organization-only recovery layer archives it as a
pause instead of a scored failure. Resume only after the maintainer confirms
the service balance is fixed (confirmation received for this interruption).

The original four 402 rows are preserved verbatim as row objects in four
append-only quota-stops.jsonl events and count as four quota stops. They return
to pending without consuming a recovery round. Future output-free 402 events
are appended and fsynced; prior quota records are never overwritten. The 115
successful methods and one received-but-unparseable output remain unchanged and
are never rerun. Models, org-v1, org-input-v2, sources and sampling seed 32 stay
unchanged. All original attempts also remain in attempts.jsonl.

There is no general changed-code resume override. A one-time upgrade validates
the exact interrupted identity
`c6e49fb88b368f869c38d4097fd892d51856a0a5d3c11104156d471fc1700049`,
all non-implementation settings, and changes only organization_eval.py,
organization_recovery.py and this README. The concrete before/after file hashes,
source diff, original state/HTTP configuration/details, new implementation
archive and retained-result hashes are recorded under recovery-402-upgrade/.
Only the implementation identity field in the HTTP resume configuration changes;
normal --resume still rejects every other configuration mismatch. This amendment
does not change the QA runner's existing recovery policy or any quality score.

**Input correction, registered before the replacement run (org-input-v2):**
A code audit during the first run found that review blocks store images as an
images array, while their database kind can still be text. Merely forwarding kind
therefore omitted explicit image locations on 178 source blocks. The first run
is retained as python-organization-32-input-v1-missing-image-markers and excluded
in full from the formal comparison. The replacement run adds image_positions
(one-based positions within the cited parent block) for every supplied block,
and labels image-only blocks as image. It sends no image URLs or image content.
No prompt or scoring rule changes: org-v1 remains byte-identical. This correction
comes from inspecting input construction and source metadata, not model quality.
All 17 notices are run afresh; no successful outputs from the old input are reused.

Run from the repository root:

```powershell
uv run --extra qa python -m app.organization_eval --output eval/results/python-organization-32
# Continue only the identical implementation, prompt, models and interval:
uv run --extra qa python -m app.organization_eval --output eval/results/python-organization-32 --resume
```

This command verifies the original question and expanded snapshot hashes above,
the issue08 manifest (`89b0a952f2be752440f9e95e1ebd4e7d65b97848222b7422ad616d3c045bc965`)
and calls (`e266c03603f9da184241e7e91a98359808cdd29d3a4a92b885649084ad03622e`).
It selects exactly the manifest's 17 version imports, retaining each source ID,
snapshot filename and HTML SHA-256 in `state.json`. No frozen file is rewritten.
It creates a random private schema in maple_test using existing migrations,
re-splits these sources with initial rule `v1` (ignoring saved agent structure),
and persists source/split rows only there. Generation never writes summaries to
maple_py or serves the website. The schema is retained for reproducibility.
Personal corrections and watches are counted using read-only maple_py transactions;
no migrations run against maple_py. Active latest corrections are counted per
activity/method/field, and saved watches per identity, for agent activities in
these same 17 notices. They would lose their old identities under rule splitting.

`app.organization.PROMPT` is org-v1, written from the issue/spec only and frozen
before formal calls; no prompt tuning uses the evaluation notices. There were no
earlier prompt versions or development model calls on these 17 notices.
The manifest pins prompt and implementation hashes, model chain and interval.
Each request contains one method's own/shared current official blocks in source
order, following qa_evidence, plus notice/activity/method names. Textual tables
are included and citeable; images provide their block position only. Compared
with Node, input splitting, method granularity and table inclusion all differ.
Therefore differences cannot be attributed solely to the model. Only 17 notices
are evaluated, and Gemini aliases may change their underlying model versions.

Structured output uses the existing fact-kind set (16 actual keys in
note_fields.py, including uncertain), plus model complete and a player-facing
missing_information explanation. Reward names alone belong in reward; quantity,
chance and conditions remain separate facts. Any fact citing even one block ID
outside the supplied set is rejected as a whole, with raw output, bad IDs and
rejected facts retained. No citation guessing is performed. All date facts retain
their parse result, including failures, using periods.date_range. Method timelines
use the existing agent-style period labels and periods.timeline/activity_state
at `2026-10-22T04:00:00.000Z`, without inventing years or precision.

**Frozen scoring definitions:** A method succeeds when structured output parses;
its accepted facts may still be partial. A method is complete only when the model
self-reports complete, no facts were rejected, no accepted fact is uncertain, and
no labelled period block was omitted. Labelled periods match Node's participation,
claim and opening prefixes and require a slash date, Chinese month/day, or 永久;
the matching kind must cite that exact block. Only blocks supplied to the method
are checked. A notice is complete only if splitting yielded methods and every
method succeeded and is complete; failed if no methods succeeded (including split
failure); partial otherwise. timed_out is a separate boolean flag if any final
method failure has a timeout attempt (504 or a timeout exception), never a fourth
state. Successful recovery removes the final timeout flag but retains history.

The report shows notice complete/partial/failed, split failures separately and
timeout counts, alongside Node 0/14/3 and 2 timeouts. Method metrics include
success ratio, model-self-complete ratio, uncertain-method count, date-citation
ratio, time-uncertain count/ratio, invalid IDs per method and rejected-fact ratio.
Date citation means an accepted period fact cites a supplied block containing a
date (or 永久). Ratios of methods use all split methods, including failures;
output-free failures count as time uncertain. Rejected-fact ratio divides rejected
facts by all structured facts returned by successful methods. A date citation is
provenance evidence, not an entailment score. Node methods are reconstructed from
published organization of exactly these 17 sources, including records not imported
because their original model metadata was missing; never use the full-corpus 119.
Its method success and model-self-complete rates and rejected-fact rate cannot be
reconstructed for unpublished outputs and must be read as unavailable, not quality
comparisons. Raw Node methods support the same period and citation calculations.

The existing Generator handles Gemini primary/fallback, retry/backoff and sanitized
attempt usage/duration. The unchanged qa-recovery-v2 policy is applied per method:
only output-free service errors can receive two additional rounds; received
malformed output or citation rejections never trigger a rerun. Three consecutive
terminal-model 429 failures stop the run. Pending quota rows, stops, original
replaced failures and recovery rounds persist under methods/, across resumes.
Resume never selectively reruns successful or malformed outputs. Quota stops
leave integrity incomplete and require resuming after quota resets. No Codex
control is run. Credentials come only from .env and never enter trace/config.

The HTTP v1 endpoint POST /eval/organize accepts only source_id and returns the
notice state, timeout flag, per-method raw/accepted/rejected output and trace.
eval/run.py --level organization --organization rerun performs just this separate
evaluation, leaving search/answer/pipeline scoring unchanged. Each method is
checkpointed immediately; source responses are reassembled from those checkpoints
on resume. Organization HTTP calls have a long timeout for serial method batches;
individual Gemini calls retain their configured 120-second timeout.

**Frozen quality sampling:** sort notices by source ID and methods by method ID;
use Python random.Random(32) to choose one method per nonempty notice, then sample
remaining methods without replacement until 20 total. Include failed methods;
do not select by scores or reward names. A split-failed notice has no method and
is listed separately. review-sample.json and review-sample.md retain each selected
method's complete supplied text blocks and output side by side for Claude. Claude
checks reward/cost confusion, period kinds, readable missing-data explanations,
official aliases and whether citations support facts. Record findings in issue32
Comments; do not convert them into a score. Implementation cannot mark that
independent review complete. comparison.json also tracks source presence and
accepted reward facts for 江湖‧曉之陣方塊椅桌面擺飾 and 樂豆點.

`--organization reuse` reads the 17-source organization baseline and its provenance hashes from `/eval/info`: complete 0, partial 14, failed 3, including 2 timeouts. It performs no new notice analysis. For a future system, `--organization rerun` calls `/eval/organize` once for each of the 17 frozen sources and counts the returned states/timeouts. This option is supported but is not used for the frozen Node baseline. `skip` omits this separate evaluation line.
