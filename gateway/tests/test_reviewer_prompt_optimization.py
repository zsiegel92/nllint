import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from nllint_gateway.auth import Principal
from nllint_gateway.reviewer_prompt_optimization import optimize_reviewer_prompt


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
            revised = labeler["instructions"] == "improved"
            evaluated.append((run_id, revised))
            improved = revised and (run_id != 1 or improves_validation)
            return {
                "violates": improved,
                "ranges": [{"start": 1, "end": 1}] if improved else [],
                **(
                    {
                        "feedback": {
                            "rule": "Example rule",
                            "source": f"exercise-{run_id}",
                        }
                    }
                    if feedback
                    else {}
                ),
            }, None

        reflection_calls = []

        def reflect(request):
            prompt = json.loads(request.content)["messages"][1]["content"]
            reflection_calls.append(json.loads(prompt))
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
        services = SimpleNamespace(
            db=SimpleNamespace(reserve=AsyncMock(return_value=0)),
            settings=SimpleNamespace(
                nllint_range_requests_per_minute=60,
                openrouter_api_key=SimpleNamespace(get_secret_value=lambda: "mock"),
            ),
        )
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
                {
                    "examples": examples,
                    "reflection_model": "mock",
                    "evaluation_budget": 40,
                },
                {"instructions": "", "model": "mock"},
                Principal(0, "cli"),
                services,
            )
        self.assertEqual(result["test_baseline"], 0)
        self.assertEqual(result["test_candidate"], int(improves_validation))
        self.assertEqual(
            result["instructions"], "improved" if improves_validation else ""
        )
        expected = [(1, False), (0, False), (1, True), (2, False)]
        if improves_validation:
            expected.append((2, True))
        self.assertEqual(evaluated, expected)
        self.assertEqual(len(reflection_calls), 1)
        self.assertEqual(
            [sample["source"] for sample in reflection_calls[0]["training_feedback"]],
            ["exercise-0"],
        )
