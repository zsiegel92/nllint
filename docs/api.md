# Gateway API and MCP

Create a key under **API keys** in the gateway. Send it as `Authorization: Bearer <key>` on REST requests or configure it as the bearer token for the MCP Streamable HTTP endpoint at `/mcp`. The lint and editor endpoints are scoped to the calling key. Review endpoints can access traces owned by the key's account across projects and keys. Use `project` and, when needed, `key_id` to narrow searches.

The gateway serves an interactive REST reference at `/docs` and its OpenAPI document at `/openapi.json`. Use the `/v1` routes in integrations. The signed-in web app uses `/api`.

## Identifiers

| Field | What it identifies |
| --- | --- |
| `trace_id` | A recorded lint request for one file. The trace contains a cell for each submitted rule. |
| `run_id` | One rule's pipeline result for that file. Cached results can appear in more than one trace. |
| `pair_id` | The annotation target for an exact file, rule, and prompt in its project and API-key context. Read it from CLI or watcher diagnostics, or from a saved run. |
| `rule_version` | The submitted revision of a rule, identified by the project, rule ID, path, and Markdown content. |

## Submit and poll lint work

Submit each file and its rules to `POST /v1/lint`. The response includes the trace ID and returns HTTP 202 for pending work. Send pending IDs to `POST /v1/lint/results` in a JSON body such as `{"ids":["0123456789abcdef0123456789abcdef"]}`. Each request takes up to 256 IDs and returns one entry per distinct ID in input order. Entries report `pending`, `failed`, or `ready`. Ready entries include the full rule results. A batch containing an unknown ID or an ID from another key returns HTTP 404. Single-trace reads use `GET /v1/lint/{trace_id}`.

The CLI and watcher default to 16 concurrent submissions per lint pass. In project settings, `concurrency` controls how many file submissions can be in flight. Once the gateway accepts a file, the client can submit another while polling queued trace IDs in bulk.

The submission response lists `new_rule_ids`, the rules for which that submission created a run. Each ready result includes `evaluated`, which indicates that a provider evaluated at least one stage for that run. A submitted pair counts as a gateway evaluation when both apply. Existing runs and results assembled entirely from shared provider answers count as gateway reuse.

## Find and review runs

| Action | REST | MCP |
| --- | --- | --- |
| Find project names | `GET /v1/projects` | `list_projects` |
| Search traces | `POST /v1/traces/search` | `search_traces(query)` |
| Read the saved file | `GET /v1/traces/{trace_id}/source` | `read_source` |
| Inspect a saved diagnostic | `POST /v1/pairs/{pair_id}/issue` | `read_issue` |
| Read one rule run | `GET /v1/runs/{run_id}` | `read_run` |
| Annotate a file or range | `PUT /v1/pairs/{pair_id}/file` or `/range` | `annotate_file` or `annotate_range` |
| Read annotation edits | `GET /v1/pairs/{pair_id}/history` | `annotation_history` |

Send `{"start":8,"end":10}` to the issue endpoint, with `?run_id=123` to inspect the exact pipeline run when available. MCP takes the same bounds as `span` and the run ID as `run_id`. The response includes the saved rule, a source excerpt, and the decisions for that range. Use the returned run ID for the complete source.

### Review multiple ranges over MCP

Group 1–20 spans by `pair_id` and `run_id`. Call `read_issues` with the CLI's inclusive annotation ranges.

```json
{"pair_id":42,"run_id":123,"spans":[{"start":8,"end":10},{"start":25,"end":25}]}
```

The response shares the rule and decisions across the ordered `issues` excerpts. Match `ranges` by exact start and end. Excerpts include up to four surrounding lines per side, at most 80 lines and 500 characters per line. Use `read_run` for complete evidence.

Call `annotate_ranges` with the reviewed run and a reason for each decision.

```json
{
  "pair_id": 42,
  "run_id": 123,
  "verdicts": [
    {"start":8,"end":10,"decision":true,"reason":"The worker branches on the raw stage before validation."},
    {"start":25,"end":25,"decision":false,"reason":"parse_job validates the id before dispatch."}
  ]
}
```

The gateway checks run ownership, bounds and uniqueness. It writes one history entry per verdict and advances the sync cursor once. An existing exact annotation cancels the entire transaction. Refresh the group before retrying. Use `annotate_range` to edit a bot label.

### Search traces

For REST, send the search object directly as JSON. For MCP, pass it as `query`.

```json
{
  "project": "demo",
  "path": "src/parser",
  "issues": ["agent-disagreements"],
  "agent_labeler_id": 5,
  "sort": "confidence-desc",
  "summary_only": true,
  "limit": 10
}
```

This finds agent–pipeline disagreements with the highest pipeline file-check confidence first. Read `matching_run_ids` to identify the matches within each trace. Other cells can appear for context. When `more` is true, advance `offset` by `limit`.

- `path` and `source_text` search for case-insensitive substrings. `rule` matches an exact project-relative Markdown path. `rule_version` takes a list of version IDs.
- `min_confidence` and `max_confidence` apply to the pipeline's file check. `low-confidence` selects file checks at or below 0.65. `match` applies all or any requested issues to a single run.
- Use `agent_labeler_id` to choose a saved labeler for agent comparisons or the `agent-unlabeled` filter. Use `peer_labeler_id` with `agent-agent-disagreements` to choose the second labeler. Use `reviewer_origin` to choose which annotations count in reviewer comparisons.

Set `decision` to `true` for a violation, `false` for no violation, or `null` to clear the annotation. Pass `run_id` when writing a file annotation if you reviewed a specific run. For a range, pass `start` and `end` as inclusive, one-based line numbers. A negative file annotation suppresses findings for that pair. A range annotation applies to its exact bounds. The CLI and IDE pick up edits on their next sync.

MCP writes have bot attribution. REST defaults to bot attribution for bearer-key requests. Bot writes return a conflict if they would replace a human or unattributed annotation, or if a negative file decision would suppress a human or unattributed confirmed range. The gateway records the write channel and signs browser annotations.

Interactive MCP reviewers should follow relevant definitions, callers, tests, and schema in the checkout. Consult Git history when it explains the design or helps find the traced revision. The saved source and rule determine the annotation target. Verify that any evidence from the checkout applies to that revision, and include the evidence behind your judgment in `identity.reason`. Related traces can supply context when a checkout is unavailable.

## Get a second opinion and compare rule revisions

- Create or update a named OpenRouter labeler with `POST /v1/agentic-labelers` or `configure_labeler`. Use `GET /v1/agentic-labelers` or `list_labelers` to find its ID.
- Queue it with `POST /v1/agent-requests` or the MCP tool `request_agent_annotations`. Pass `labeler_id` and either `run_ids` or a `sample` trace query. Sampling selects unique completed runs with file confidence strictly below `below_confidence`, in ascending confidence order. It skips runs with a result or pending request for the selected labeler configuration. Supply an optional UUID `idempotency_key` to safely retry the same request after a timeout. Retrying with the same key and labeler returns the original request ID and run IDs. Changing the payload under the same key and labeler returns a conflict.
- Poll `GET /v1/agent-requests/{id}` or `agent_annotation_request`. Set `disagreements_only=true` for completed items that disagree with the pipeline, ordered by descending file-check confidence. Request counts still cover all items. Submit an explicit annotation to apply a correction to diagnostics.
- Use `POST /v1/evals/alignment` or `annotation_alignment` to compare stored decisions with human labels. `POST /v1/reviewer-prompt-optimizations` and `optimize_reviewer_prompt` queue prompt optimization for the chosen reviewer. Poll the same request endpoint for the candidate and held-out scores.
- Save a dataset with `POST /v1/eval-sets` or `create_eval_set`. Each example includes a `run_id` and can include a `trace_id` to preserve the exact trace. To add runs to a saved dataset, post `{"examples": [{"trace_id": "…", "run_id": 123}]}` to `/v1/eval-sets/{set_id}/examples`. Existing members are skipped. To freeze expected answers for a dataset from one rule revision, set `annotation_source` to `"human"` or `"mcp"`. Each frozen example copies a current file annotation or a matching past file annotation by `annotation_event_id`.
- Run lint on the same source files with the revised rule. Score the stored results with `POST /v1/eval-sets/{set_id}/score` or `score_eval_set`, passing the revised `rule_version` and the range confidence `threshold`. Scores use raw pipeline output. For datasets without frozen answers, `annotation_source` selects the current human (default) or MCP file annotations. Unlabeled examples are counted separately. Exact-range scores use examples with complete expected ranges. Check the missing, failed, and incomplete counts before comparing revisions.

## Automatic agent triggers

Open **Agent triggers** at `/agent-triggers` to set the confidence below which a hosted agent reviews a file or an adjudicated candidate. Each trigger has a rule scope and a threshold from 0 to 1. A score equal to the threshold skips the trigger. A threshold of 0 never matches.

| Action | REST | MCP | CLI |
| --- | --- | --- | --- |
| Find an agent ID | `GET /v1/agentic-labelers` | `list_labelers` | `nllint review labelers` |
| Find rule paths | `GET /v1/agent-triggers/rules?search=parser` | `search_trigger_rules` | `nllint review trigger-rules parser` |
| Read the plan and revision | `GET /v1/agent-triggers` | `list_agent_triggers` | `nllint review agent-triggers` |
| Save the complete plan | `PUT /v1/agent-triggers` | `configure_agent_triggers` | `nllint review configure-agent-triggers` (JSON on stdin or via `--body`) |

To save, edit the returned `triggers` list and send it with the same `revision`. Omit an entry to remove it. A concurrent edit returns HTTP 409. Read the latest plan before reapplying the edit.

```json
{
  "revision": "<revision from the read>",
  "triggers": [
    {"labeler_id": 1, "kind": "file", "threshold": 0.005, "all_except": false, "rules": ["rules/parser.md"]},
    {"labeler_id": 1, "kind": "instance", "threshold": 0.02, "all_except": true, "rules": ["rules/style.md"]}
  ]
}
```

Saving sorts triggers by ascending threshold. Each file/rule run queues at most one automatic review. The lowest matching threshold selects the agent. Different agents can share a threshold for the same trigger kind when their rule scopes are disjoint. For equal thresholds across kinds, the file trigger takes precedence. If the chosen agent has a matching file trigger it reviews the whole file. Otherwise it adjudicates all candidates that match its instance triggers.

Read `automatic_review` on the run for the request ID, status and candidate verdicts. Traces shows them under **Provider requests**. File reviews also appear in the run’s hosted labels. An explicit annotation applies a correction to diagnostics.

## Hosted review trajectories

New hosted verdicts carry `labeler_identity.trajectory_id`. Accelerated candidates include `hosted_trajectory_id` for the exact hosted verdict used in the comparison, including batch results after a rerun. Use `GET /v1/agent-trajectories/{id}`, `nllint review trajectory <id>`, or `read_agent_trajectory({"trajectory_id":"…"})` to inspect ordered context calls, their arguments, and the returned file excerpts. Older verdicts have no trajectory. The browser opens the same record from the trajectory icon.

## Accelerated annotation

From a checkout, use `nllint review sample`, `nllint review batch <id>`, and `nllint review candidates <id>`. The CLI calls the same REST handlers listed below.

1. Call `sample_annotation_candidates` with `{"sample":{"project":"demo"}}`. The REST equivalent is `POST /v1/annotation-batches` with `{"project":"demo"}`. Both queue up to eight completed runs in ascending confidence order, using the built-in labeler by default. Set `limit`, `below_confidence`, `labeler_id`, `path`, `rule`, or `key_id` to adjust the sample. Reuse an optional `idempotency_key` UUID when retrying the same submission.
2. Call `annotation_batch` with `{"request_id":123,"wait_seconds":15}` or `GET /v1/annotation-batches/123?wait_seconds=15`. The response includes batch counts, a candidate preview, and `human_review_url` for this batch. `wait_seconds` defaults to zero and allows up to 20 seconds. Query again with the same ID if `done` is false. Use `agent_annotation_request` for full verdicts and per-run errors.
3. For agent review, call `accelerated_annotation_candidates` with `{"query":{"request_id":123}}`. It returns exact unannotated ranges where the hosted reviewer disagrees with the pipeline. Advance `offset` by `limit` when `more` is true. Call `read_run` for the source and rule, then use `pair_id`, `start_line`, and `end_line` to submit an independent judgment through `annotate_range`. Use `require_unannotated: true` to guard against a concurrent annotation. Include a short explanation in `identity.reason` for the human reviewer.
4. Share the batch's `human_review_url` for handoff. To browse across batches, call `accelerated_annotation_candidates` with `{"query":{"project":"demo","reviewer":"human"}}`.

For REST, send the query object to `POST /v1/accelerated-annotation/search`. It accepts the same project, key, rule, path, source, split, and confidence filters as trace search. Pass `reviewer: "human"` to use the same queue as the browser. Human candidates are exact ranges where at least one agent disagrees with the pipeline. A completed hosted review that omits a pipeline-positive range counts as a negative verdict for that range. An explicit bot annotation from MCP, CLI, or REST supplies `agent_decision`. Filter with `disagreement` using `both`, `agent-only`, or `hosted-only`. The default `leverage` sort uses that order and breaks ties by descending file-check confidence. You can also sort by `confidence-desc`, `confidence-asc`, or `newest`.

## Compare hosted reviewer versions

Freeze selected completed runs with `create_eval_set` or `POST /v1/eval-sets` using `annotation_source: "best"`. The dataset captures active human and MCP file and range judgments. A human whole-file negative takes precedence over contradictory MCP ranges. A positive range can establish a positive file verdict. A collection of rejected ranges alone leaves the file verdict unknown. The frozen JSONL export includes the source, rule, prompt, judgment provenance, and original pipeline ranges.

Queue an experiment with `run_hosted_eval` or `POST /v1/eval-sets/{set_id}/hosted-evaluations`. Each deployment runs the reviewer from its checked-out source. Build and run each Git revision separately against the same frozen dataset and labeler. On Modal, pass `NLLINT_REVIEWER_REVISION=$(git rev-parse HEAD)` when deploying a clean checkout so reports record the tested commit. Finish a batch before switching builds. Pass `split` to evaluate a subset. The worker uses trace snapshots available when the dataset was created and saves results separately from hosted labels.

Poll `hosted_eval_report` or `GET /v1/hosted-evaluations/{request_id}`. Reports include file and exact range scores, overlap with confirmed ranges, unjudged predictions, failures, model requests, tool calls and token usage. Each exact range score applies to judged spans or a file with a complete expected range list. A prediction outside partially judged spans is counted as unjudged. Check the number of known positives and completed cases before drawing conclusions. The pipeline and hosted scores cover the same completed examples. Use a separate held-out dataset or the test split for the final comparison.

## Download JSONL

- Use `GET /v1/export/{kind}` to download by project, API key, rule, or trace. Use `files`, `ranges`, or `adjudication` for labeled examples. Use `all` for full run records or `annotated` for runs with annotations. Add `include_agentic=true` to include saved labeler results.
- Use `POST /v1/export/selection` with `{"selection": [{"trace_id": "…", "run_id": 123}]}` to download specific runs. You can choose which saved labeler results and annotations to include and whether to include annotation history.
- Use `GET /v1/eval-sets/{set_id}/export` to download the saved dataset. The default includes frozen answers when available. Add `reviewer_origin=human` or `reviewer_origin=mcp` to export current file and range annotations from that source.

See the [NLLint skill](../skills/nllint/SKILL.md) for MCP setup and a rule calibration workflow.
