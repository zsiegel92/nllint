Use a validated type with named fields for application data whose shape is known or inferable.
---
Flag dictionaries and broad object types used as records with a stable set of fields. Look for fixed-key reads and writes, repeated record literals, and functions that accept or return those records. Pay particular attention to Python parameters annotated as `: dict`, `dict[str, Any]`, or `Mapping[str, object]` and TypeScript parameters typed as `Record<string, any>`, `Record<string, unknown>`, or an open string index signature. An annotation is a clue. Check what keys the code actually uses.

Use named fields for each known shape, including nested records inside an otherwise dynamic map. Validate untrusted values when they enter the application, then pass the validated type through internal functions. A Pydantic model or a runtime-validated TypeScript schema can do both. For trusted values constructed internally, use a typed constructor or explicit field checks where the data is assembled.

- Flag `def decisions(route: dict): return route["model"]` when the route has fixed fields such as a model, base URL, and API key.
- Flag `send(order: Record<string, unknown>)` when callers and the implementation depend on fixed order fields, even when those fields are optional.
- Accept `dict[str, Question]` for a batch keyed by arbitrary question IDs, with each question represented by a validated record.
- Accept caches, lookup tables, counters, arbitrary metadata, and opaque JSON forwarded without interpreting it. Accept temporary dictionaries used for decoding and validation or serialization at an integration boundary. A response object produced immediately before serialization is also acceptable, including when an endpoint delegates its construction to a helper and returns it directly. Flag loose records passed to code that relies on their fields before serialization.

Report the parameter, return type, or construction site that introduces the loose record. Name the fixed fields or variants that justify a type. Prefer one finding at the source over repeated findings on its field reads.
