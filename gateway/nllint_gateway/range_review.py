"""Bounded evidence and first-pass decisions for a single saved file and rule."""

from collections.abc import Sequence
from typing import Annotated, TypedDict

from fastapi import HTTPException
from pydantic import Field, StringConstraints

from .contracts import BotIdentity, LineRange, RangeAnnotation, source_lines
from .db import Connection
from .sql_annotation_singleton import sql


class RangeVerdict(LineRange):
    decision: bool = Field(
        strict=True, description="True confirms a violation. False rejects it."
    )
    reason: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
    ]

    def annotation(self, identity: BotIdentity | None) -> RangeAnnotation:
        author = (identity or BotIdentity()).model_copy(update={"reason": self.reason})
        return RangeAnnotation(
            start=self.start,
            end=self.end,
            decision=self.decision,
            labeler_type="BOT",
            labeler_identity=author,
            require_unannotated=True,
        )


class SourceExcerpt(TypedDict):
    start: int
    end: int
    lines: list[str]
    line_count: int


class IssueExcerpt(TypedDict):
    annotation_range: dict[str, int]
    source_excerpt: SourceExcerpt


def excerpts(source: str, spans: Sequence[LineRange]):
    lines = source_lines(source)
    results: list[IssueExcerpt] = []
    for span in spans:
        if span.end > len(lines):
            raise HTTPException(
                422, f"Range {span.start}-{span.end} is outside the file"
            )
        start = max(1, span.start - 4)
        end = min(len(lines), span.end + 4, start + 79)
        results.append(
            {
                "annotation_range": span.model_dump(),
                "source_excerpt": {
                    "start": start,
                    "end": end,
                    "lines": [
                        line if len(line) <= 500 else f"{line[:500]}…"
                        for line in lines[start - 1 : end]
                    ],
                    "line_count": len(lines),
                },
            }
        )
    return results


async def insert_first_reviews(
    conn: Connection, pair_id: int, reviews: Sequence[tuple[int, int, bool, str]]
) -> None:
    # The caller holds the stream lock. Any conflict rolls back both tables.
    insert_reviews: sql = """
        WITH inserted AS (
            INSERT INTO range_annotations(pair_id,start_line,end_line,decision,labeler_identity)
            SELECT $1,lo,hi,verdict,author
            FROM unnest($2::int[], $3::int[], $4::bool[], $5::jsonb[]) AS v(lo,hi,verdict,author)
            ON CONFLICT (pair_id,start_line,end_line) DO NOTHING
            RETURNING pair_id,start_line,end_line,decision,labeler_identity
        )
        INSERT INTO annotation_history(pair_id,start_line,end_line,decision,labeler_identity)
        SELECT pair_id,start_line,end_line,decision,labeler_identity FROM inserted
        RETURNING start_line,end_line
    """
    saved = await conn.fetch(insert_reviews, pair_id, *zip(*reviews, strict=True))
    inserted = {(row["start_line"], row["end_line"]) for row in saved}
    conflicts = [f"{lo}-{hi}" for lo, hi, _, _ in reviews if (lo, hi) not in inserted]
    if conflicts:
        raise HTTPException(
            409,
            f"Already annotated: {', '.join(conflicts)}. No changes saved. Refresh the review queue.",
        )
