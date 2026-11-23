# Frozen HTTP evaluation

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

`--organization reuse` reads the 17-source organization baseline and its provenance hashes from `/eval/info`: complete 0, partial 14, failed 3, including 2 timeouts. It performs no new notice analysis. For a future system, `--organization rerun` calls `/eval/organize` once for each of the 17 frozen sources and counts the returned states/timeouts. This option is supported but is not used for the frozen Node baseline. `skip` omits this separate evaluation line.
