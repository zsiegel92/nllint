# Gateway pipeline

The Rust client sends one file and the rules with local cache misses. It polls pending results with backoff. Each result contains one entry per submitted rule, with 1-based inclusive line ranges and adjudication confidence.

| Route | Purpose |
| --- | --- |
| `POST /v1/lint` | Submit a project-relative file path, UTF-8 source, optional project prompt, and rules with IDs, relative paths, and Markdown text. |
| `POST /v1/lint/results` | Poll up to 256 traces together. The watcher uses this path to recover delayed work. |
| `GET /v1/lint/{id}` | Poll the trace. A pending response uses HTTP 202. A terminal response is ready or failed. |
| `GET /v1/sync?project=…&cursor=…` | Return the processing version and changed file–rule annotation revisions for this API key and project. |
| `GET /api/rules` | Search stored rule versions and their positive counts as a signed-in operator. |
| `GET /api/runs/{id}/provider-requests` | Read the run’s settings snapshot and upstream requests as a signed-in operator. |
| `/docs` | Interactive REST reference. See the [REST and MCP guide](api.md) for review and evaluation. |

## Where to trace a request

| Symptom | Start here | Follow the data |
| --- | --- | --- |
| An editor diagnostic looks stale | [Extension watcher](../ide-extension/src/watcher.ts) and [protocol](../ide-extension/src/protocol.ts) | [Rust watch selection](../crates/nllint/src/watch.rs) → [gateway sync](../crates/nllint/src/gateway.rs) → [cache keys and filtering](../crates/nllint/src/engine.rs) |
| A submission stays pending | [Submission and bulk polling](../gateway/nllint_gateway/lint.py) | Follow the trace ID through `trace_runs` to [worker stages](../gateway/nllint_gateway/jobs.py). Check `available_at`, then [dispatch and reservations](../gateway/nllint_gateway/db.py). |
| Provider calls repeat | [Worker cache lookup](../gateway/nllint_gateway/jobs.py) | Compare `cache_identity` and [provider audit records](../gateway/nllint_gateway/provider_audit.py). A reused answer references an earlier request. |
| A review disagrees with the editor | [MCP tools](../gateway/nllint_gateway/mcp_server.py) | Check the pair and run in [review evidence](../gateway/nllint_gateway/review.py), [range decisions](../gateway/nllint_gateway/range_review.py) and `result_ranges` in [lint.py](../gateway/nllint_gateway/lint.py). |
| A hosted reviewer lacks context | [Agent tools](../gateway/nllint_gateway/agentic.py) | Check [snapshot selection](../gateway/nllint_gateway/code_context.py) and the [saved trajectory](../gateway/nllint_gateway/agent_trajectory.py). |

## Ownership

GitHub user IDs are the owner IDs for application data. Every application transaction supplies the authenticated owner through the database module and assumes a runtime role. RLS and composite foreign keys enforce isolation. Key authentication resolves a secret digest through a narrow lookup function and uses the resulting owner for the entire request.

## Postgres storage

The gateway hashes file, rule, and prompt texts itself. Trace rows record batches, join rows identify their member runs, and question rows record the file decision, range-model invocation, and each adjudication. Range candidates and human range labels have separate rows. A project and relative rule path identify rule history across text revisions. Within one API key, successful model answers are reused across paths and projects when the file, rule, prompt, and processing version match. Paths are kept as trace metadata. Labels target an exact file–rule identity and can survive changes to the gateway's processing version.

Workers batch file questions, persist mined candidate ranges, and adjudicate each candidate against the rule and full file context. Each stage commits before the next. Jobs use row and advisory locks to prevent duplicate work. Postgres notifications wake local workers, and Modal dispatches jobs after commit.

Short Postgres transactions pace request starts across all replicas. An HTTP 429 pauses new requests in the affected provider budget and defers lint jobs without consuming an attempt. The cooldown doubles on repeated 429s up to 60 seconds, honors longer `Retry-After` delays, and resets after a minute without a cooldown. Lint workers release their database locks before waiting to retry. Deferred jobs survive restarts, and the Modal sweep picks up longer deferrals and missed dispatches. Other failures follow the per-job retry policy.

A positive label on a model-negative file makes the range stage eligible after the debounce. Immediate review advances its deadline on the same row. Changing the label during the debounce can cancel the forced range stage. Once generated, model ranges and adjudications are retained for review.

The local Redb cache scopes entries to the gateway URL, API key, project, file and rule paths, their content hashes, the optional project prompt, the pipeline version, and the annotation revision. It stores the whole result including empty findings. The client syncs metadata every 300 seconds by default, configurable as `annotation_poll_seconds`. Changing `NLLINT_CACHE_EPOCH` or a project’s effective provider settings changes the version. A queued run keeps its encrypted provider configuration snapshot. Review edits advance a per-key, per-project revision stream and refresh affected file–rule entries after the next sync.

The gateway retains submitted source and rule text in Postgres for review and exports. Source goes to the project’s configured decision provider and OpenRouter-compatible range endpoint. Langfuse records stage observations with rule identifiers and model outputs.

## Projects and API keys

The client sends a project ID with each lint request. Set `project_id` in project settings to use a stable name across checkouts. Without it, the CLI combines the project folder name with a short hash of its canonical path. The gateway creates the project on the first lint. Create it in **Projects** first if you want to configure models beforehand.

API keys authenticate clients. A key can submit work for multiple projects, and a project can receive work from multiple keys. Creating a key does not create a project. A rule history parent includes revisions of matching relative rule paths in the child's Rule history. Rule selection and model routing still come from the project's own settings.

## Rule search and trace rank

The gateway stores the Markdown content and hash submitted with each rule. The Rules picker groups versions by project, client rule ID, relative path, and content hash. Two pieces of Markdown at the same path appear as separate versions when their hashes differ. The counts reflect positive file decisions, candidate ranges, and positive adjudications in the selected project and API-key scope.

In the default trace view, selecting versions finds positive file checks for any selected version. Confidence and annotation filters can also surface negative checks. The default relevance sort adds one point per positive file decision, two per candidate range, and three per positive adjudication across all rule results on the trace. Newer traces break ties. Find presets and ordering strategies are defined separately in the gateway.

## Provider history and usage

Editing a project changes the routing used for future runs. Existing runs reference encrypted, append-only `provider_versions` snapshots. PostgreSQL rejects updates, deletes, and truncation of snapshots and provider history.

Each outbound decision batch, range request, and adjudication batch gets a `provider_requests` row before the call. The gateway appends its outcome and any provider-reported usage in `provider_request_results`, independently of the job transaction, so retries and failed validation do not erase usage. A request with no outcome has unconfirmed usage. Cache hits refer to the original request rather than generating a second usage event.

The **Provider requests** panel shows the recorded settings and usage. It exposes model and tier information while keeping credentials encrypted. For future billing, count each request ID once and use the provider's cost and usage fields where supplied. Runs created before request logging still have their settings snapshot. Historical provider charges cannot be reconstructed from those settings.

## Editor annotations

On a saved VS Code diagnostic, a Quick Fix writes a range annotation through the editor endpoint. The gateway checks the file contents and submitting API key against the diagnostic's pair ID, then attributes the annotation to the key owner. The watch process refreshes the affected cache entry through the annotation sync stream.
