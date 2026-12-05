Keep one current implementation of each feature and use Git history to recover earlier behavior.
---
Flag executable code that keeps a superseded implementation or accepts a superseded contract for the same feature. This repository has one supported implementation at a time. Compare revisions by checking out and running each Git revision separately.

Look for both a current path and a compatibility path. Examples include dispatching between old and current implementations based on a version or feature flag, retaining handlers or decoders for retired routes or payload formats, and keeping aliases or redirects solely to accept an obsolete command, API field, URL, or configuration format. A wrapper can violate this rule even if it delegates to the current implementation. Report the compatibility entry point or branch, and name both contracts when the source identifies them.

- Flag a reviewer that takes `harness_version` to choose between `search_files` and `search_code` for the same task. Keep the chosen reviewer in the current checkout and compare it with a prior Git revision.
- Flag an endpoint that accepts both the old `max_metric_calls` and the current `evaluation_budget` for one setting. Accept the current field and delete the compatibility alias.
- Flag `if cached.supports_pair_ids { restore(current_cache) } else { restore(old_cache) }` when the alternate path exists to interpret a retired gateway or cache format. Invalidate stale caches and read the current format.
- Accept recording a Git revision, rule revision, build ID, or opaque historical evaluation outcome. Accept comparing that metadata to the current version to reject stale work, invalidate a cache, or prevent mixed-version execution. Displaying a completed historical result does not resurrect its implementation.
- Accept intentional current variants for different user needs, external providers, platforms, or operational modes. Accept one current API exposed through multiple intentional transports, optional fields in the current contract, ordinary error recovery, and an explicit unsupported-version error. A version-like name or the word `legacy` alone is insufficient evidence.
- Accept one-way migration that transforms persisted data to the current schema without retaining an old runtime path. Accept tests that assert retired input is rejected and fixtures that use example version identifiers as data.

Be conservative when a file does not establish that a path is obsolete. Do not invent an older implementation based on a name or a comment alone. Report the smallest range that identifies the compatibility behavior.
