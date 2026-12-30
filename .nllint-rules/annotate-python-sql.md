Move this SQL into a named variable annotated with `sql`.
---
Use the `sql` alias from `nllint_gateway.sql_annotation_singleton`.
Write the query as `query: sql = """..."""` so VS Code highlights it.
Pass the variable and any bound parameters to the database call.
This applies to SQL written in Python. SQL read from a file is already highlighted.
