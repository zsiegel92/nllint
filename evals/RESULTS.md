# Hosted reviewer benchmark

All runs used the same frozen trace context, four-tool limit, low reasoning effort, and OpenRouter model `openai/gpt-6.2-sol`. The synthetic score is exact range agreement with the MCP-curated gold, including exact negatives. The historical human score is overlap with the confirmed span in each file. Both human files have a positive judgment and other spans are unjudged.

| Harness | Development exact | Holdout exact | Human spans hit, first / repeat |
| --- | ---: | ---: | ---: |
| Baseline | 6/6 | 6/6 | 1/2, 0/2 |
| Require an external context lookup | 6/6 | | |
| Follow imported definitions more narrowly | 6/6 | | |
| Review the complete file and each direction covered by the rule | 6/6 | 6/6 | 2/2, 2/2 |

Every completed synthetic run in the table used nine context calls and 15 model requests for its six cases. Each run on the two human cases used three context calls and five model requests. File agreement was 100% in every completed run. Initial overlapping trials hit OpenRouter's in-flight budget and were retried at lower concurrency. The table uses the complete runs.

The full-file prompt is the selected variant. It recovered the confirmed `training_records` return-type span in both repetitions. The human examples informed variant design, so their results are exploratory. The synthetic holdout showed no regression, and a fresh human holdout is still needed to estimate generalization or false positives on real files.

| Run | Revision | Langfuse session |
| --- | --- | --- |
| Baseline development | `e96c70b` | `offline-eval-b0d3d4214ad54d5dac2d2c4bc2572494` |
| Baseline holdout | `e96c70b` | `offline-eval-a2004561bcf641dda825622982afcd9c` |
| Baseline human | `e96c70b` | `offline-eval-352d373eacce40c89a4f5cb58cea5109` |
| Baseline human repeat | `9c52ddc` | `offline-eval-a9ea29e3ea6b4326ad8c981284c6c4ed` |
| Evidence-first development | `3b1179b` | `offline-eval-2add31528ddf4c648ae2e0847028d9ea` |
| Follow-delegation development | `ff6e721` | `offline-eval-2ae715e28a4a48dba76155c3cfde97a8` |
| Full-file development | `54be867` | `offline-eval-b146cf7840194ca5a0aacbefe32cde01` |
| Full-file holdout | `54be867` | `offline-eval-fd93342d03554fe3a2c54ff12d7b81a5` |
| Full-file human | `54be867` | `offline-eval-117bd83d2c4b4c018e8d22945d63d7b4` |
| Full-file human repeat | `54be867` | `offline-eval-48dda6e0706d424bbf16ba905b9fae92` |

The baseline's strict-typing follow-up left the reviewer and fixture hashes unchanged. The selected prompt is identical to the measured revision. Its landing commit bumps the harness version for new production annotations.
