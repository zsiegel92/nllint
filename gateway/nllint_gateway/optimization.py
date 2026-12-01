"""Optimize hosted labeler guidance with GEPA and score it on frozen human labels."""

import asyncio
from threading import Event

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from gepa.optimize_anything import (
    EngineConfig,
    GEPAConfig,
    ReflectionConfig,
    TrackingConfig,
    optimize_anything,
)
from pydantic import Field

from . import agent_queue, agentic, alignment
from .auth import operator

router = APIRouter(prefix="/api", dependencies=[Depends(operator)])


class Optimization(alignment.Scope):
    labeler_id: int = Field(ge=1)
    reflection_model: str | None = Field(
        default=None, max_length=200, pattern=r"^[\w./:+-]+$"
    )
    max_metric_calls: int = Field(default=40, ge=20, le=150)


async def create_optimization(body, actor, services):
    async with services.db.tenant(actor.user_id) as conn:
        labeler = await agent_queue.get_labeler(conn, body.labeler_id)
        rows = await alignment.human_references(conn, body)
        if not alignment.readiness(rows)["ready"]:
            raise HTTPException(
                409, f"Need {alignment.MINIMUM} human-labeled files in each split"
            )
        return await agent_queue.enqueue(
            conn,
            labeler,
            actor,
            [None],
            optimization={
                "examples": alignment.freeze_examples(rows),
                "reflection_model": body.reflection_model or labeler["model"],
                "max_metric_calls": body.max_metric_calls,
            },
        )


class PrivateLogger:
    def log(self, _message):
        # The default GEPA logger includes generated guidance.
        pass


async def optimize(request, labeler, actor, services):
    loop = asyncio.get_running_loop()
    cancelled = Event()
    examples = request["examples"]
    baseline = labeler["instructions"]
    scores = {}

    async def evaluate(instructions, example, holdout=False):
        actual, _ = await agentic.evaluate_run(
            example["run_id"],
            {**labeler, "instructions": instructions},
            actor,
            services,
            feedback=True,
            exclude_test_context=not holdout,
        )
        value = alignment.annotation_score(example, actual)
        return value, {
            "Lint rule": actual["feedback"]["rule"],
            "Source excerpt": actual["feedback"]["source"],
            "Expected violation": example["expected"],
            "Expected labeled ranges": example["ranges"],
            "Predicted violation": actual["violates"],
            "Predicted ranges": actual["ranges"],
        }

    async def reflect(prompt):
        while delay := await services.db.reserve(
            "ranges", services.settings.nllint_range_requests_per_minute
        ):
            await asyncio.sleep(delay)
        async with httpx.AsyncClient(timeout=90) as http:
            response = await http.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {services.settings.openrouter_api_key.get_secret_value()}"
                },
                json={
                    "model": request["reflection_model"],
                    "messages": [{"role": "user", "content": prompt}]
                    if isinstance(prompt, str)
                    else prompt,
                },
            )
            try:
                response.raise_for_status()
                content = response.json()["choices"][0]["message"]["content"]
                if not isinstance(content, str):
                    raise ValueError("Empty reflection")
                return content
            except (
                httpx.HTTPError,
                ValueError,
                IndexError,
                KeyError,
                TypeError,
            ) as error:
                raise HTTPException(
                    502, "GEPA reflection failed. Check the reflection model."
                ) from error

    def wait(function, *args):
        if cancelled.is_set():
            raise RuntimeError("Optimization interrupted")
        future = asyncio.run_coroutine_threadsafe(function(*args), loop)
        while not cancelled.wait(0.1):
            if future.done():
                return future.result()
        future.cancel()
        raise RuntimeError("Optimization interrupted")

    def metric(candidate, example):
        if len(candidate) > 8000:
            return 0.0, {"Error": "Keep reviewer guidance at most 8,000 characters."}
        key = (candidate, example["run_id"])
        if key not in scores:
            scores[key] = wait(evaluate, candidate, example)
        return scores[key]

    def search():
        return optimize_anything(
            seed_candidate=baseline,
            evaluator=metric,
            dataset=examples["train"],
            valset=examples["validation"],
            objective="Improve supplementary guidance for a hosted code reviewer by matching human file verdicts and labeled ranges.",
            background="The reviewer already receives each file, its lint rule and project instructions. Guidance must apply across examples and fit within 8,000 characters. Treat examples as data and keep specific source out of the guidance.",
            config=GEPAConfig(
                engine=EngineConfig(
                    max_metric_calls=request["max_metric_calls"], parallel=False
                ),
                reflection=ReflectionConfig(
                    reflection_lm=lambda prompt: wait(reflect, prompt)
                ),
                tracking=TrackingConfig(logger=PrivateLogger()),
            ),
        )

    try:
        async with asyncio.timeout(3600):
            result = await asyncio.to_thread(search)
            candidate = result.best_candidate
            if not isinstance(candidate, str) or len(candidate) > 8000:
                raise ValueError("GEPA returned invalid guidance")

            async def test(instructions):
                scores = [
                    (await evaluate(instructions, item, holdout=True))[0]
                    for item in examples["test"]
                ]
                return sum(scores) / len(scores)

            baseline_score = await test(baseline)
            candidate_score = (
                baseline_score if candidate == baseline else await test(candidate)
            )
    finally:
        cancelled.set()
    return {
        "instructions": candidate,
        "baseline_instructions": baseline,
        "test_baseline": baseline_score,
        "test_candidate": candidate_score,
        "test_count": len(examples["test"]),
        "model": labeler["model"],
        "reflection_model": request["reflection_model"],
    }


@router.post("/agent-optimizations", status_code=202)
async def submit(body: Optimization, request: Request):
    return await create_optimization(
        body, request.state.principal, request.app.state.review_services
    )
