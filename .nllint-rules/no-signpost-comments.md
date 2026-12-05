Remove the comment or explain a reason, invariant, or constraint that the code does not show.
---
Flag an ordinary source comment that merely names or paraphrases an immediately adjacent action or section already clear from the code. Report only the comment lines.

Keep comments that convey meaningful context such as a reason, an ordering requirement, a compatibility issue, or a non-obvious invariant. Skip public API documentation, actionable TODOs, tool directives, legal notices, and test phase markers that help distinguish setup, action, and assertions. Read consecutive comment lines together so that a short heading attached to a substantive explanation is not reported on its own.

- Flag `// Validate incoming data` immediately before `const input = InputSchema.parse(body)`.
- Flag `# Save the result` immediately before `save_result(result)`.
- Keep `// Validate before opening the transaction so malformed input cannot hold a write lock.`
- Keep `# The provider sends this field as a string in older event versions.`
