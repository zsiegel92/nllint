import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from nllint_gateway.auth import Principal
from nllint_gateway.optimization import optimize


class OptimizationTest(unittest.IsolatedAsyncioTestCase):
    async def test_gepa_keeps_test_feedback_out_of_reflection(self):
        async def predict(run_id, labeler, *_args, feedback, exclude_test_context):
            self.assertTrue(feedback)
            self.assertEqual(exclude_test_context, run_id != 2)
            improved = labeler["instructions"] == "improved"
            return {
                "violates": improved,
                "ranges": [{"start": 1, "end": 1}] if improved else [],
                "feedback": {"rule": "Example rule", "source": f"exercise-{run_id}"},
            }, None

        reflection_calls = []

        def reflect(request):
            prompt = json.loads(request.content)["messages"][0]["content"]
            reflection_calls.append(prompt)
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "```\nimproved\n```"}}]}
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
                "nllint_gateway.optimization.httpx.AsyncClient",
                side_effect=lambda **kwargs: real_client(
                    transport=httpx.MockTransport(reflect), **kwargs
                ),
            ),
        ):
            result = await optimize(
                {
                    "examples": examples,
                    "reflection_model": "mock",
                    "max_metric_calls": 12,
                },
                {"instructions": "", "model": "mock"},
                Principal(0, "cli"),
                services,
            )
        self.assertEqual(result["test_baseline"], 0)
        self.assertEqual(result["test_candidate"], 1)
        self.assertTrue(reflection_calls)
        self.assertNotIn("exercise-2", "\n".join(reflection_calls))
