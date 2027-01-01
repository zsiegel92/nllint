# pyright: standard
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from pydantic import SecretStr, TypeAdapter

from nllint_gateway.agentic import (
    AgentEvaluation,
    AgentFeedback,
    AgentIdentity,
    LabelerSnapshot,
)
from nllint_gateway.alignment import FrozenExamples, ReviewerPromptJob
from nllint_gateway.auth import Principal
from nllint_gateway.contracts import LineRange
from nllint_gateway.reviewer_prompt_optimization import (
    TrainingFeedback,
    optimize_reviewer_prompt,
)
from nllint_gateway.services import ReviewServices


class ReviewerPromptOptimizationTest(unittest.IsolatedAsyncioTestCase):
    async def test_validation_selects_the_prompt_before_scoring_the_test_split(self):
        for improves_validation in (True, False):
            with self.subTest(improves_validation=improves_validation):
                await self.check_prompt_selection(improves_validation)

    async def check_prompt_selection(self, improves_validation):
        evaluated = []

        async def predict(run_id, labeler, *_args, feedback, exclude_test_context):
            self.assertEqual(feedback, run_id == 0)
            self.assertEqual(exclude_test_context, run_id != 2)
            revised = labeler.instructions == "improved"
            evaluated.append((run_id, revised))
            improved = revised and (run_id != 1 or improves_validation)
            return AgentEvaluation(
                labeler_id=labeler.id,
                ranges=[LineRange(start=1, end=1)] if improved else [],
                labeler_identity=AgentIdentity(type="BOT"),
                feedback=AgentFeedback(rule="Example rule", source=f"exercise-{run_id}")
                if feedback
                else None,
            ), None

        reflection_calls: list[list[TrainingFeedback]] = []

        def reflect(request):
            prompt = json.loads(request.content)["messages"][1]["content"]
            reflection_calls.append(
                TypeAdapter(list[TrainingFeedback]).validate_python(
                    json.loads(prompt)["training_feedback"]
                )
            )
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "improved"}}]}
            )

        examples = {
            split: [
                {
                    "run_id": number,
                    "expected": True,
                    "ranges": [{"start": 1, "end": 1, "decision": True}],
                }
            ]
            for number, split in enumerate(("train", "validation", "test"))
        }
        services = Mock(spec=ReviewServices)
        services.wait_for_agent_capacity = AsyncMock()
        services.settings = Mock(openrouter_api_key=SecretStr("mock"))
        real_client = httpx.AsyncClient
        with (
            patch("nllint_gateway.agentic.evaluate_run", side_effect=predict),
            patch(
                "nllint_gateway.reviewer_prompt_optimization.httpx.AsyncClient",
                side_effect=lambda **kwargs: real_client(
                    transport=httpx.MockTransport(reflect), **kwargs
                ),
            ),
        ):
            result = await optimize_reviewer_prompt(
                ReviewerPromptJob(
                    examples=FrozenExamples.model_validate(examples),
                    reflection_model="mock",
                    evaluation_budget=40,
                ),
                LabelerSnapshot(id=1, name="Reviewer", model="mock"),
                Principal(0, "cli"),
                services,
            )
        self.assertEqual(result.test_baseline, 0)
        self.assertEqual(result.test_candidate, int(improves_validation))
        self.assertEqual(result.instructions, "improved" if improves_validation else "")
        expected = [(1, False), (0, False), (1, True), (2, False)]
        if improves_validation:
            expected.append((2, True))
        self.assertEqual(evaluated, expected)
        self.assertEqual(len(reflection_calls), 1)
        self.assertEqual(
            [sample.source for sample in reflection_calls[0]],
            ["exercise-0"],
        )
