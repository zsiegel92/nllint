Give internal records a type with named fields.
---
Flag a loose mapping or database row only when application logic depends on specific keys. Cite the reads and report the record’s source once. Follow callers to distinguish internal use from serialization.

Skip dynamic lookups, opaque metadata, validation inputs and response builders returned directly to HTTP or MCP. A broad return annotation alone is insufficient.
