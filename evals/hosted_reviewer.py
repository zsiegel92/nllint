"""Baseline agreement of the checked-out hosted reviewer on frozen traces."""

import argparse
import asyncio
from hashlib import sha256
from pathlib import Path

from nllint_gateway.agentic import LabelerSnapshot
from nllint_gateway.providers import Providers
from nllint_gateway.settings import Settings

from evals.offline.evaluation import Case, evaluate
from evals.offline.fixtures import Judgment, load_judgments, load_traces
from evals.offline.replay import (
    HostedReviewer,
    Prediction,
    ReviewInput,
    replay_database,
)

FIXTURE = Path(__file__).parent / "fixtures" / "hosted-reviewer"
LABELER = LabelerSnapshot(
    id=2,
    name="gpt-sol-6.2-low",
    model="openai/gpt-6.2-sol",
    max_tool_calls=4,
    reasoning_effort="low",
    instructions="Thoroughly adjudicate this potential code smell. Use as few lookups as possible but be sure to understand the context!",
)


def file_agreement(prediction: Prediction, target: Judgment) -> float:
    return float(bool(prediction.ranges) == target.violates)


def exact_ranges(prediction: Prediction, target: Judgment) -> float:
    if not target.complete_ranges:
        raise ValueError("Exact-range scoring requires complete judgments")
    return float(set(prediction.ranges) == set(target.ranges))


def known_spans(prediction: Prediction, target: Judgment) -> float:
    return float(
        all(
            any(a <= end and b >= start for a, b in prediction.ranges)
            for start, end in target.ranges
        )
    )


async def run(split: str, output: Path, concurrency: int, name: str) -> int:
    traces = load_traces(FIXTURE)
    by_run = {trace.run_id: trace for trace in reversed(traces)}
    judgments = [
        item
        for item in load_judgments(FIXTURE / "judgments.json")
        if item.split == split
    ]
    settings = Settings.from_env()
    providers = Providers(settings)
    try:
        async with replay_database(traces) as database:
            report = await evaluate(
                name=f"hosted-reviewer-{split}",
                data=[
                    Case(
                        id=by_run[item.run_id].file_path,
                        data=ReviewInput(
                            trace_id=by_run[item.run_id].trace_id,
                            run_id=item.run_id,
                            labeler=LABELER,
                        ),
                        target=item,
                    )
                    for item in judgments
                ],
                executor=HostedReviewer(database, settings, providers),
                evaluators={
                    "file_agreement": file_agreement,
                    "known_span_coverage"
                    if split == "human"
                    else "exact_ranges": known_spans
                    if split == "human"
                    else exact_ranges,
                },
                langfuse=providers.langfuse,
                trace_enabled=settings.langfuse_tracing_enabled,
                langfuse_base_url=settings.langfuse_base_url,
                langfuse_project_id=settings.langfuse_project_id,
                concurrency=concurrency,
                output=output,
                metadata={
                    "experiment": name,
                    "fixture": FIXTURE.name,
                    "context_hash": sha256(
                        b"".join(
                            path.read_bytes()
                            for path in sorted(FIXTURE.glob("*.jsonl"))
                        )
                    ).hexdigest(),
                },
            )
    finally:
        await providers.close()
    for result in report.results:
        print(result.id, result.scores, result.error or "")
    print(report.means, f"({len(report.results)} cases) · {report.session_id}")
    return int(any(result.error is not None for result in report.results))


def main() -> None:
    parser = argparse.ArgumentParser()
    _ = parser.add_argument(
        "--split", choices=["development", "holdout", "human"], required=True
    )
    _ = parser.add_argument(
        "--name", required=True, help="Experiment name for Langfuse"
    )
    _ = parser.add_argument("--output", type=Path, required=True)
    _ = parser.add_argument("--concurrency", type=int, default=2)
    args = parser.parse_args()
    raise SystemExit(
        asyncio.run(run(args.split, args.output, args.concurrency, args.name))
    )


if __name__ == "__main__":
    main()
