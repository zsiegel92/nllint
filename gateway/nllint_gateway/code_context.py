"""Read-only source context for hosted reviewers, scoped to stored trace files."""

from datetime import datetime
from typing import Annotated, Literal, TypedDict

from pydantic import Field, StringConstraints, model_validator

from .contracts import Strict, source_lines
from .db import Connection
from .sql_annotation_singleton import sql
from .trace_search import SPLIT_SQL

Term = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]


class CodeSearch(Strict):
    terms: list[Term] = Field(
        default_factory=list,
        max_length=5,
        description="Literal identifiers or snippets, case-insensitive. Put the most important term first.",
    )
    path: Term | None = Field(
        default=None,
        description="Case-insensitive path substring, such as /tests/ or db.py.",
    )
    match: Literal["all", "any"] = Field(
        default="all",
        description="Require all terms, or rank files matching any term by coverage.",
    )
    limit: int = Field(default=3, ge=1, le=4)

    @model_validator(mode="after")
    def has_query(self):
        if not self.terms and self.path is None:
            raise ValueError("Provide terms or a path")
        return self


class CodeExcerpt(TypedDict):
    trace_id: str
    path: str
    start_line: int
    end_line: int | None
    source: str
    more: bool


class CodeMatch(CodeExcerpt):
    match_line: int | None


class SourceFile(Strict):
    id: str
    file_path: str
    body: str


class SearchHit(SourceFile):
    first_position: int | None


def excerpt(row: SourceFile, *, start: int, count: int) -> CodeExcerpt:
    lines = source_lines(row.body)
    selected = lines[start - 1 : start - 1 + count]
    source = "\n".join(selected)
    return {
        "trace_id": row.id,
        "path": row.file_path,
        "start_line": start,
        "end_line": start + len(selected) - 1 if selected else None,
        "source": source[:12000],
        "more": start - 1 + len(selected) < len(lines) or len(source) > 12000,
    }


SCOPED_FILES: sql = f"""
    FROM traces t JOIN projects p ON p.id=t.project_id
    JOIN trace_runs tr ON tr.trace_id=t.id JOIN runs r ON r.id=tr.run_id
    JOIN file_rules f ON f.id=r.pair_id
    WHERE t.key_id=$1 AND p.name=$2 AND t.created_at <= $3
      AND (NOT $4::boolean OR ({SPLIT_SQL}) <> 'test')
"""


async def search_code(
    conn: Connection,
    *,
    key_id: int,
    project: str,
    before: datetime,
    query: CodeSearch,
    exclude_test: bool,
):
    terms = list(dict.fromkeys(term.lower() for term in query.terms))
    rows_query: sql = f"""
        WITH files AS (
            SELECT DISTINCT ON (t.file_path) t.id,t.file_path,t.created_at,f.file_hash
            {SCOPED_FILES}
            AND ($5::text IS NULL OR strpos(lower(t.file_path),lower($5))>0)
            ORDER BY t.file_path,t.created_at DESC,t.id DESC,r.id
        )
        SELECT f.id,f.file_path,left(s.body,250000) AS body,scored.first_position
        FROM files f JOIN texts s ON (s.key_id,s.hash)=($1,f.file_hash)
        CROSS JOIN LATERAL (
            WITH normalized AS MATERIALIZED (SELECT lower(left(s.body,250000)) AS content)
            SELECT count(*) FILTER (WHERE pos>0) AS coverage,
                   (array_agg(pos ORDER BY ord) FILTER (WHERE pos>0))[1] AS first_position
            FROM unnest($6::text[]) WITH ORDINALITY AS terms(term,ord)
            CROSS JOIN normalized
            CROSS JOIN LATERAL (SELECT strpos(content,term) AS pos) hit
        ) scored
        WHERE cardinality($6::text[])=0 OR scored.coverage >=
            CASE WHEN $7::boolean THEN cardinality($6::text[]) ELSE 1 END
        ORDER BY scored.coverage DESC,f.created_at DESC,f.file_path LIMIT $8
    """
    rows = await conn.fetch(
        rows_query,
        key_id,
        project,
        before,
        exclude_test,
        query.path,
        terms,
        query.match == "all",
        query.limit,
    )
    results: list[CodeMatch] = []
    for record in rows:
        row = SearchHit.model_validate(dict(record), strict=True)
        pos = row.first_position or 1
        line = row.body.count("\n", 0, pos - 1) + 1
        results.append(
            {
                **excerpt(row, start=max(1, line - 12), count=36),
                "match_line": line if row.first_position else None,
            }
        )
    return results


async def read_code(
    conn: Connection,
    *,
    key_id: int,
    project: str,
    before: datetime,
    trace_id: str,
    start_line: int,
    exclude_test: bool,
):
    row_query: sql = f"""
        SELECT t.id,t.file_path,(SELECT body FROM texts WHERE (key_id,hash)=(f.key_id,f.file_hash)) AS body
        {SCOPED_FILES} AND t.id=$5
        ORDER BY r.id LIMIT 1
    """
    row = await conn.fetchrow(
        row_query,
        key_id,
        project,
        before,
        exclude_test,
        trace_id,
    )
    if row is None:
        return None
    source = SourceFile.model_validate(dict(row), strict=True)
    return excerpt(source, start=start_line, count=80)
