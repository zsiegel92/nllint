# Offline reviewer evaluation

The gateway is used to curate traces. Evaluation runs use frozen JSONL and a disposable local Postgres instance. They call the checkout's hosted reviewer and its ordinary context queries, use the configured model API, and never write reviewer results to the gateway. Install PostgreSQL with `initdb` and `pg_ctl` on PATH. Set the provider and Langfuse settings with the same environment used to run the gateway. Lint-source and gold labels remain distinct inputs.

Run commands from the repository root. Where the source worktree's environment file lives elsewhere, pass its absolute path to `uv run --env-file`. The gateway's Python lockfile also pins the eval dependencies.

```sh
PYTHONPATH="$PWD/gateway:$PWD" uv run --project gateway --locked --env-file "$PWD/.env" \
  -m evals.offline.fixtures my-project evals/fixtures/my-set/traces.jsonl
```

Use [the fixture curation skill](../skills/nllint-eval-fixtures/SKILL.md) for source branches, annotation, and dataset splits. [The typed evaluator](offline/evaluation.py) takes cases with separate input and target, an async executor, and named typed scorers. Each case has a Langfuse trace with the `offline-eval` tag. All cases in an invocation share a session and carry the Git revision and dataset hash. Set `LANGFUSE_PROJECT_ID` alongside `LANGFUSE_BASE_URL` to get a direct session link at the start of the run. Langfuse creates the session view after it indexes the first case, so the startup link can briefly show “Session not found.” With tracing enabled, the evaluator prints the session ID if the project ID is missing. Local reports include the session link when available, individual outputs, scores, failures, and trace IDs.

## Hosted reviewer baseline

```sh
make offline-eval
make offline-eval OFFLINE_EVAL_SPLIT=holdout OFFLINE_EVAL_NAME=baseline
make offline-eval OFFLINE_EVAL_SPLIT=human ENV_FILE=/path/to/.env ARGS=--concurrency=1
```

The default runs the development split and writes `evals/results/local-development.json`. Set `OFFLINE_EVAL_OUTPUT` to choose a report path. Run each split in the baseline and candidate worktrees. Use `holdout` to confirm a development winner and `human` to check overlap with existing human-confirmed spans. The built-in production labeler settings are pinned in the eval entry point. The report records the resolved model, exact output, and model and tool call counts.
