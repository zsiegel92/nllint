import asyncio
import json
import math
import subprocess
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from langfuse import Langfuse, propagate_attributes
from pydantic import BaseModel


@dataclass(frozen=True, slots=True)
class Case[Input: BaseModel, Target: BaseModel]:
    id: str
    data: Input
    target: Target


class CaseResult[Output: BaseModel](BaseModel):
    id: str
    output: Output | None = None
    scores: dict[str, float]
    error: str | None = None
    trace_id: str | None = None


class Report[Output: BaseModel](BaseModel):
    name: str
    session_id: str
    session_url: str | None = None
    revision: str
    dataset_hash: str
    metadata: dict[str, str]
    started_at: datetime
    results: list[CaseResult[Output]]
    means: dict[str, float]


async def evaluate[Input: BaseModel, Target: BaseModel, Output: BaseModel](
    *,
    name: str,
    data: Sequence[Case[Input, Target]],
    executor: Callable[[Input], Awaitable[Output]],
    evaluators: Mapping[str, Callable[[Output, Target], float]],
    langfuse: Langfuse | None,
    trace_enabled: bool = True,
    langfuse_base_url: str = "https://cloud.langfuse.com",
    langfuse_project_id: str = "",
    concurrency: int = 3,
    output: Path | None = None,
    metadata: Mapping[str, str] | None = None,
) -> Report[Output]:
    """Execute each input, then score its typed output against the separate target."""
    if (
        not data
        or not evaluators
        or concurrency < 1
        or len({c.id for c in data}) != len(data)
    ):
        raise ValueError(
            "Expected unique cases, at least one evaluator, and positive concurrency"
        )
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    dataset_hash = sha256(
        json.dumps(
            [
                (
                    case.id,
                    case.data.model_dump(mode="json"),
                    case.target.model_dump(mode="json"),
                )
                for case in data
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    session_id = f"offline-eval-{uuid4().hex}"
    started_at = datetime.now(UTC)
    trace = langfuse if trace_enabled else None
    session_url = None
    if trace is not None:
        base_url = langfuse_base_url.rstrip("/")
        if langfuse_project_id:
            project = quote(langfuse_project_id, safe="")
            session_url = f"{base_url}/project/{project}/sessions/{session_id}"
            print(
                f"Langfuse session: {session_url} "
                "(available after Langfuse indexes the first case)",
                flush=True,
            )
        else:
            print(
                f"Langfuse session ID: {session_id}. Search for it under Sessions at "
                f"{base_url}, or set LANGFUSE_PROJECT_ID to get a direct link.",
                flush=True,
            )
    slots = asyncio.Semaphore(concurrency)

    async def run(case: Case[Input, Target]) -> CaseResult[Output]:
        async with slots:
            observation = (
                trace.start_as_current_observation(
                    name="offline-eval-case", input={"case": case.id}
                )
                if trace
                else nullcontext()
            )
            with (
                observation as span,
                (
                    propagate_attributes(
                        session_id=session_id,
                        tags=["offline-eval", name],
                        metadata={
                            **(metadata or {}),
                            "revision": revision,
                            "dataset_hash": dataset_hash,
                        },
                    )
                    if trace
                    else nullcontext()
                ),
            ):
                try:
                    value = await executor(case.data)
                    scores = {
                        key: score(value, case.target)
                        for key, score in evaluators.items()
                    }
                    if not all(
                        math.isfinite(score) and 0 <= score <= 1
                        for score in scores.values()
                    ):
                        raise ValueError(
                            "Evaluator scores must be finite and between 0 and 1"
                        )
                except Exception as error:
                    if span:
                        _ = span.update(
                            level="ERROR", status_message=type(error).__name__
                        )
                    return CaseResult(
                        id=case.id,
                        scores={},
                        error=f"{type(error).__name__}: {error}",
                        trace_id=span.trace_id if span else None,
                    )
                if span:
                    _ = span.update(
                        output={
                            "prediction": value.model_dump(mode="json"),
                            "scores": scores,
                        }
                    )
                    for key, score in scores.items():
                        span.score_trace(name=key, value=score)
                return CaseResult(
                    id=case.id,
                    output=value,
                    scores=scores,
                    trace_id=span.trace_id if span else None,
                )

    results = await asyncio.gather(*(run(case) for case in data))
    report = Report(
        name=name,
        session_id=session_id,
        session_url=session_url,
        revision=revision,
        dataset_hash=dataset_hash,
        metadata=dict(metadata or {}),
        started_at=started_at,
        results=results,
        means={
            key: sum(case.scores.get(key, 0) for case in results) / len(data)
            for key in evaluators
        },
    )
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        _ = output.write_text(report.model_dump_json(indent=2) + "\n")
    return report
