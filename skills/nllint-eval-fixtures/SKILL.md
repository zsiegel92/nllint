---
name: nllint-eval-fixtures
description: Curate and freeze NLLint lint traces for developer-only offline reviewer evaluations.
---

# Curate an offline NLLint fixture

1. Create a side branch or worktree from the reviewer revision under test. Give its .nllintrc.jsonc a distinct project_id. Make small realistic changes with clear positive and negative cases, including a few where the answer depends on a related file. Commit the source, rules, and project config before linting. Lint supporting files first so those traces predate the scored examples and are available to the hosted reviewer's historical lookup.
2. Judge the saved source and rule independently of the lint pipeline or hosted reviewer. Follow definitions and callers in the source worktree. Annotate each clear file outcome with annotate_file and the precise spans with annotate_range. Keep human and agent provenance distinct. A human positive span can establish a file positive, while unreviewed spans stay unknown. Leave ambiguous cases out of the scored set.
3. From the eval worktree, use the same gateway and credentials as the lint run. Keep all context traces for the isolated project. To add public or explicitly approved historical examples from a larger project, select specific run IDs.

```sh
PYTHONPATH="$PWD" uv run --project gateway --locked -m evals.offline.fixtures \
  <project-id> evals/fixtures/<dataset>/traces.jsonl
```

Use `--key-id` to distinguish streams and repeat `--run` to filter to scored or supporting run IDs. Inspect the exported code and annotations before committing them. Export only source suitable for the repo. The exporter writes a new file so a frozen fixture cannot be silently overwritten.

4. Record each run's verdict, agreed ranges, reason, and annotation source in judgments.json. Set complete_ranges only if the full file was reviewed for that rule. Freeze development and holdout splits before changing the harness. Put incomplete human spans in their own slice. Include project and source branch revision in the fixture notes.
5. Replay the same fixture locally for the baseline and each candidate revision with the same model, reviewer configuration, scoring, and code context. Use development results to choose a change and holdout results to check it. Keep measured errors and tool counts in the report. Install the skill with `install -m 644 skills/nllint-eval-fixtures/SKILL.md <skills-dir>/nllint-eval-fixtures/SKILL.md` after creating the destination directory.
