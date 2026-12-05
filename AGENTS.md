# NLLint

- Install the repo's NLLint skill with `./install-skill.sh`. Pass a skills directory as the first argument to override the default Codex location.
- The skill lives at [skills/nllint/SKILL.md](skills/nllint/SKILL.md).
- Apply lint fixes only when they improve the code. Annotate false positives and refine rules that would otherwise encourage worse code.
- Keep one current implementation of each feature. Compare implementations by running their Git revisions. Store version metadata for attribution and stale-work checks without keeping retired behavior runnable.
- After editing the Rust configuration types, regenerate the schemas as described in [README.md](README.md).
