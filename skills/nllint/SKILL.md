---
name: nllint
description: Lint a local project, investigate and annotate NLLint findings, sample cases for human review, or configure and tune lint rules.
---

# Use NLLint

## Check the current workspace

Use the local CLI to see what the checkout actually reports. Gateway traces record individual file submissions. The CLI applies the checkout's file selection, thresholds, ignores, and current annotations.

- Run `nllint --json --file src/parser.py` for a targeted check. Paths are project-relative. Repeat `--file` or omit it for the whole project. Use `--dry-run` to check file selection and omit `--json` for readable diagnostics. Exit 1 means lint errors or a failed precondition. Inspect `precondition_failure` before interpreting an empty report. Exit 2 means the check failed.
- Use `nllint --stream` to see findings as a one-shot check completes files. Use `nllint watch --stream` for live JSON Lines with progress, individual file results, and a final snapshot after each pass. Add `--output <path>` to read the latest completed snapshot from a file. Use `--no-stdout --output <path>` for snapshot-only mode.
- If the user points to an editor diagnostic, use its file, range, and rule to narrow the check. If more than one finding still fits, show the plausible matches and ask which one they mean.

## Investigate and decide

1. Inspect the flagged lines and rule. Human-readable output prints a copyable issue such as `42:8-10`. Run `nllint review issue 42:8-10` to read the saved excerpt, rule, and decisions. For JSON, take the diagnostic's `pair_id`, optional `run_id`, and region. Use the region's `annotation_range` when present, otherwise use `start_line` and `end_line`. Call MCP `read_issue` with `{"pair_id":42,"span":{"start":8,"end":10},"run_id":123}` or run `nllint review issue 42:8-10 --run 123 --json`. Use `read_run` or `nllint review run 123` for the full saved source or on a gateway that predates `read_issue`.
2. Follow the local definitions, callers, tests, or schema that determine whether the rule applies. Check that this evidence applies to the saved source and rule versions. When reviewing an older finding, use `git log -p -- <file>` or `git show` to recover the relevant code and callers. Without a checkout, use saved related traces. Leave unresolved cases for human review.
3. **Fix a clear issue when the change improves the code.** For implementation work, keep moving. Capture the issue references and run IDs you already have before editing. If labeling would interrupt a larger change, finish and verify the implementation, then offer a separate review pass. For that pass, inspect the captured runs or use project, path, and rule filters in `search_traces` and open its `matching_run_ids`. Current lint output only describes the edited checkout.
4. **Annotate when asked or when the label will help review.** Good examples include a recurring false positive, an easily verified missed issue, or a representative case for tuning a rule. Use MCP `annotate_range` with `pair_id`, inclusive one-based `start` and `end`, `decision: true` to confirm or `false` to reject, and the decisive evidence in `identity.reason`. Use `require_unannotated: true` for a first label. The shell equivalent is `nllint review annotate 42:8-10 reject --require-unannotated --reason 'The caller validates the input in parse_request.'` A conflict means refresh the evidence and leave protected human or unattributed labels in place.
5. Re-read the saved issue to verify the label. Recheck the file when you need to verify what the checkout now reports. An annotation applies to the saved file, rule, and prompt. A confirmed warning can still appear in the output.

For a missed violation, find the saved run with `search_traces` or `nllint review search --query '<JSON>'`. Use `annotate_file` with its `run_id` if the file decision missed the issue, and annotate the smallest justified positive span. Reject a whole file only after reviewing the whole file for that rule. VS Code's **Quick Fix** saves a human range decision on a saved diagnostic.

### Several findings on one pair

When the gateway offers `read_issues`, group up to 20 distinct spans from the same pair and run. Pass `{"pair_id":42,"run_id":123,"spans":[{"start":8,"end":10},{"start":25,"end":25}]}`. The excerpts follow input order. Match the shared `ranges` by **both** bounds, since they also include overlapping candidates. Check the full source for truncated excerpts.

Use `annotate_ranges` for first reviews. Send the same `pair_id` and `run_id` with `verdicts` containing `start`, `end`, `decision` and a specific `reason` per span. Omit unresolved cases. A conflict saves nothing. Refresh the group, remove already labeled spans, then retry. Verify with one grouped read. Use `annotate_range` for individual edits.

## Sample cases for accelerated review

Use this workflow when the task calls for calibration or a review queue. Keep it off the critical path of ordinary implementation.

1. Call `sample_annotation_candidates` with `{"sample":{"project":"demo"}}` or run `nllint review sample` from the project checkout. The default queues up to eight completed, low-confidence runs for the built-in hosted reviewer. Scope by path, rule, key, or labeler as needed. Reuse the same `idempotency_key` UUID if retrying a submission.
2. Poll `annotation_batch` with the returned `request_id` and, for example, `wait_seconds: 15`. The CLI equivalent is `nllint review batch 123 --wait-seconds 15`. Check `done`, completed and failed counts, and the candidate preview. A finished batch can yield zero disputes.
3. If asked to provide an independent review, get the unannotated disputes with `accelerated_annotation_candidates` and `{"query":{"request_id":123}}` or `nllint review candidates 123`. Read the saved evidence for each selected range using its pair and run IDs. Investigate and label as above. Treat the pipeline and hosted verdicts as leads. When the hosted verdict hinges on another file, use `read_agent_trajectory` with the candidate’s `hosted_trajectory_id` (or `nllint review trajectory <id>`) to see the search results and file excerpts the reviewer actually saw. If writing labels while reviewing a page, fetch again before advancing an offset because the queue shrinks.
4. Give the user the batch's `human_review_url`. The queue prioritizes disputes where both the explicit agent and hosted reviewer disagree with the pipeline. Report any failed runs and what you actually reviewed. Use `agent_annotation_request` or `nllint review agent-request 123` for per-run results and errors.

## Configure automatic hosted reviews

Read `list_agent_triggers` for the current plan and revision. Use `list_labelers` for hosted agent IDs and `search_trigger_rules` for exact rule paths. Edit the requested entries and send the complete plan to `configure_agent_triggers`. Omitting an entry removes it. On a revision conflict, read the latest plan and reapply the requested changes. The gateway sorts the saved entries and selects the lowest matching threshold for each file/rule run. The corresponding shell commands are `nllint review agent-triggers` and `nllint review configure-agent-triggers` (JSON on stdin).

## Set up clients and tune rules

- Install the CLI with `./install-to-path.sh`. Create a key in the gateway's **API keys** page. Set `NLLINT_GATEWAY_BASE_URL` and `NLLINT_GATEWAY_API_KEY` or use `~/.config/nllint/config.json` with `gateway_base_url` and `gateway_api_key`. The VS Code extension uses the same CLI configuration. Keep secrets out of source control.
- Register hosted MCP with the same gateway and bearer key. Export the key before starting Codex. Use `list_projects` if the gateway project name is unclear. Include the project and, when needed, the linting key ID when searching history.
- Run `nllint config init` for starter settings and a Markdown rule. Put the diagnostic before the first `---` and detection criteria, exceptions, and examples below it. Scope a new rule to relevant paths and start around 0.8 as a warning. Test known positives and near misses. For rule tuning, compare saved pipeline decisions to reviewed examples and keep a held-out set for evaluation. Use `nllint review --help`, the gateway's `/docs`, or the checkout's `docs/api.md` for advanced review and evaluation.

```sh
codex mcp add nllint --url "${NLLINT_GATEWAY_BASE_URL%/}/mcp" \
  --bearer-token-env-var NLLINT_GATEWAY_API_KEY
```
