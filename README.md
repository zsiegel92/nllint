# NLLint

NLLint applies Markdown lint rules to a project's source code. The Rust CLI and VS Code extension share project settings and a file–rule cache. The gateway HTTP server runs the lint pipeline and serves a web app for review.

## Start the gateway

Prepare Postgres and configure provider credentials and sign-in using the [self-hosting guide](docs/self-hosting.md). It includes setup for Modal and a standalone gateway deployment. For loopback development, copy `.env.example` to `.env` in the repo root and fill in the values. The guide shows how to use a local token.

```sh
cargo run --locked -p nllint -- gateway start
# After installing the CLI
nllint gateway start
nllint gateway start -d
nllint gateway stop
```

Open `http://localhost:8080`. The detached command waits for readiness and prints the launcher PID and log path. Run `nllint gateway stop` to shut down a gateway started with `nllint gateway start -d`. The launcher passes the repo-root `.env` to `uv run --env-file`. Set `NLLINT_ENV_FILE` to use a different file. `NLLINT_HOST` and `NLLINT_PORT` configure the launcher. Set `NLLINT_GATEWAY_DIR` if the installed binary's source checkout has moved.

## Configure a client

Install the binary with `./install-to-path.sh`, or build locally with `cargo build --locked`. In the gateway, go to **API keys**, create a key, and copy its secret. Set `NLLINT_GATEWAY_BASE_URL` and `NLLINT_GATEWAY_API_KEY` in the client environment. You can also save them in `~/.config/nllint/config.json`:

```json
{
  "$schema": "file:///absolute/path/to/nl-lint/schema/credentials.schema.json",
  "gateway_base_url": "http://localhost:8080",
  "gateway_api_key": "nllint_..."
}
```

Use `nllint config init` inside a repo. It creates `.nllintrc.jsonc` and a starter Markdown rule. Edit the rule and its `rule_sets` globs and severity. Thresholds apply to adjudicated range confidence. An explicitly confirmed range has confidence 1. Prefix a source-line comment with `nllint-ignore` to suppress diagnostics on that line.

To keep settings outside a repo, place this in `~/.config/nllint/projects/my-app/settings.jsonc` and put `my-rule.md` under `rules/` beside it:

```jsonc
{
  "$schema": "file:///absolute/path/to/nl-lint/schema/nllint.schema.json",
  "project_root": "/absolute/path/to/my-app",
  "project_id": "my-app",
  "rules_dir": "rules",
  "rule_sets": [{ "match": ["src/**/*.ts"], "warn": { "my-rule": 0.8 } }]
}
```

The CLI and IDE prefer in-repo settings. External settings are selected by an exact canonical project root match. If no project settings match, NLLint skips the project. Set the same `project_id` on worktrees or machines that should share gateway history for a project. The default identifies a local checkout. Config lookup respects `XDG_CONFIG_HOME`.

```sh
nllint --dry-run
nllint check
nllint --json
nllint --json --file src/parser.py --file src/validator.py
nllint watch --stream --output .nllint/diagnostics.json
nllint --include-git-ignored
```

Bare `nllint` runs the same lint check as `nllint check`. Both accept the same options.

Repeat `--file` to check selected project-relative files. Project selectors and ignore rules still apply.

Run `nllint precondition` or `nllint precondition check` to print and run the project's configured precondition on its own. Use `nllint precondition print` to show the command and its arguments as a JSON array.

`include_git_ignored` enables ignored files for a particular project. Configured glob exclusions still apply. `--force-fresh` bypasses the local cache for that invocation. The gateway can still return work from its own cache.

The local cache is `cache.redb` in the configured cache directory. The first run after upgrading from SQLite repopulates it from the gateway.

Use `nllint cache path` to locate the cache and `nllint cache clear` to clear local lint results and sync metadata. A running watcher can continue using the database and may repopulate it as checks finish. Gateway results and annotations remain available.

The lint summary counts rule–file pairs served by the client cache, newly evaluated by the gateway, or reused by the gateway. A file submission can contain multiple pairs.

Build and install the [VS Code extension](ide-extension/README.md) with `make ide-install`. Install the [NLLint skill](skills/nllint/SKILL.md) with `./install-skill.sh`.

## Review results and tune rules

Apply a lint fix only when it improves the code. Annotate false positives and refine rules that would otherwise encourage changes that reduce correctness, clarity, or maintainability.

Open **Traces** to review recorded lint requests. Each row is a file snapshot, and each rule cell is a run. The pipeline first checks the file, then suggests candidate ranges and checks each candidate. Use **Find** to look for missed ranges, rejected candidates, or disagreements.

- Open **File decisions** to mark whether the file violates the rule. If the pipeline missed a violation, **Find and annotate ranges** starts range processing immediately. Otherwise it starts after the configured delay.
- Open **Ranges** to review a span in the file. Use **Add range** and drag in the gutter to annotate lines the pipeline missed. VS Code hides a rejected finding while it saves the annotation and refreshes the file. Browser and remote agent changes reach VS Code on its next gateway sync and the CLI on its next check.
- In **Agentic Labeling**, **Queue sample** starts with the current page. Use **Max runs** to fill remaining slots from off-page filter matches or **Any on page** to stay on the current page. Individual run cells also have a queue action. Turn on **Agent results only** to see the request’s verdicts, ranges, and pipeline disagreements as they arrive. **Review priority** puts human disagreements first, followed by explicit bot disagreements, hosted agent disagreements, and uncertain pipeline checks.
- Open **Build dataset** in Traces to save selected trace and rule runs. On **Datasets**, choose annotations to include and click **Download JSONL**. To compare rule revisions, rerun lint on the same files and score a dataset from one baseline rule revision against current annotations or frozen answers.

Open **Agent triggers** (`/agent-triggers`) to automatically request a hosted review when the file model or candidate adjudicator reports low confidence. Add any number of file or instance triggers per agent. The lowest matching threshold wins. Each trigger has its own confidence threshold and rule scope. Remove a trigger to stop using it. At most one agent runs per file/rule run. [Automatic agent triggers](docs/api.md#automatic-agent-triggers)

Open **Accelerated annotation** (`/accelerated-annotation`) to review ranges disputed by explicit agent annotations or hosted verdicts. CLI, MCP, and API bot annotations all contribute. The default order prioritizes agreement between the explicit agent and hosted reviewer, followed by explicit-agent-only and hosted-only disputes. Each candidate opens on the highlighted lines with the rule and range verdicts visible. Use **Show full file** for more context and **Open in Traces** for the full review. Choose **No violation**, **Violates**, or **Skip** to advance. With the annotation controls focused, the left and right arrow keys save the corresponding verdict. On touch screens you can swipe across the verdicts.

Open **Datasets → Human alignment** to compare stored verdicts. Source content assigns each file to train, validation, or test (60%, 20%, 20%). The comparison and reviewer prompt optimization controls unlock at ten distinct files with human file decisions in each split. Prompt optimization uses training mistakes to propose reviewer instructions, selects revisions on validation, and reports both scores on the held-out test split.

Run `nllint review --help` for the CLI equivalents. JSON inputs follow the same contracts as REST and MCP.

```sh
nllint --file src/parser.py
nllint review issue 42:8-10
nllint review annotate 42:8-10 reject --reason 'The caller validates this input.'
nllint review sample --path src/parser.py
nllint review batch 123 --wait-seconds 15
nllint review candidates 123
```

Copy the issue reference printed by the check. JSON diagnostics include the pair ID, run ID when supplied by the gateway, and one-based line bounds. If an inline ignore clips a finding, use its `annotation_range` for review. The watcher uses the same diagnostic fields.

Use **Projects** to configure the models that process future lint requests or to include rule history from another project. See the [REST and MCP guide](docs/api.md) for integrations and the [gateway design](docs/gateway.md) for pipeline and cache behavior.

## Development

Run `make help` for the complete command list. The most common configurations are:

| Configuration | Command |
| --- | --- |
| Vite and local gateway, both with reload | `make dev` |
| Vite and local gateway in separate terminals | `make api-dev` and `make web-dev` |
| Built frontend and local gateway | `make serve` |
| Built frontend and a temporary Modal server | `make modal-serve` |
| Vite and a temporary Modal backend | `make modal-serve`, then `make web-dev BACKEND_URL=https://…` with its printed URL |
| Vite and an already deployed backend | `make web-dev BACKEND_URL=https://…` |
| Deploy to Modal | `make deploy` |
| Local detached gateway | `make daemon-start`, `make daemon-stop`, and `make daemon-restart` |

Vite defaults to [localhost:5175](http://localhost:5175) and the gateway defaults to port 8080. Use `ENV_FILE`, `API_PORT`, and `WEB_PORT` to override those settings. If you change the local backend port, update `NLLINT_APP_URL` and the GitHub callback to match. For Vite against a hosted gateway, set `NLLINT_REMOTE_DEV_ORIGIN=http://localhost:5175` on the gateway to enable sign-in from that origin. Keep the GitHub callback registered at the gateway's HTTPS URL.

- Postgres stores jobs and results in both environments. Local workers wake on database notifications. Set `NLLINT_AGENT_WORKER_SLOTS` for local hosted-review concurrency. On Modal, the gateway submits committed job IDs to a separate worker function with `spawn_map`.
- Set `DATABASE_MIGRATION_URL` in your local env file to the database owner's connection string. The gateway applies the schema on startup when this is set, including with `make dev`. You can also apply it explicitly with `make db-migrate`. `make db-check` verifies the separate runtime connection from `DATABASE_URL`.
- `make cli-build` and `make cli-release` compile the Rust CLI. `make cli-install` installs it. Use `make cli-run ARGS="--dry-run"` or `make cli-watch ARGS="--stream"` to pass flags through.
- `make lint-python` runs Ruff and Pyright on the gateway, its tests, and the development tools. `make lint-typescript` type-checks the web app and VS Code extension and runs Biome on the extension.
- `make lint` runs both language targets. `make nllint` runs the repo's natural-language rules after the configured `make lint` precondition passes. Use `make nllint ARGS="--json"` for structured output.
- `make check` runs `make lint` plus Rust formatting and Clippy checks. `make test` runs Rust, gateway, and extension tests. Set `NLLINT_TEST_DATABASE_URL` in your shell to include Postgres integration tests against a disposable database with the gateway schema.

Python tests use `test_<subject>.py`. Find gateway integration tests under `gateway/tests/integration_tests/`.

Regenerate config schemas after changing the Rust settings types:

```sh
cargo run -q -p nllint -- config schema --output schema/nllint.schema.json
cargo run -q -p nllint -- config schema --credentials --output schema/credentials.schema.json
```
