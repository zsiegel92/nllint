# Hosted reviewer fixture

The synthetic project is `offline-reviewer-fixtures-2026-12`. Its source and rules are in commit `e7b2f0d` on `eval/fixture-source`. Twelve handlers cover valid bounds, unbounded input, and one-sided checks through one or two helper files. Supporting files were submitted before the handlers. The frozen file and range verdicts come from manual code review and MCP annotations. The six development and six holdout handlers are each balanced across positive and negative cases.

The separate human slice contains the oldest captured trace for runs 41 and 1572 from project `nllint`. It uses the saved IDE-confirmed spans. Those reviews do not establish complete file coverage, so the slice scores file agreement and overlap with the confirmed spans.

Render judgments and provenance from `judgments.json` and the two trace exports. The replay excludes all labels from the database given to the hosted reviewer.
