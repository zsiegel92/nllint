from contextlib import nullcontext
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

import httpx

from nllint_gateway.providers import IncompleteDecisionResponse, Providers


class ProviderDecisionsTest(IsolatedAsyncioTestCase):
    async def test_response_must_answer_every_requested_question(self):
        provider = Providers.__new__(Providers)
        provider.observation = Mock(return_value=nullcontext())
        request = httpx.Request("POST", "https://example.test/v1/systemone")
        provider.post = AsyncMock(
            side_effect=[
                httpx.Response(200, request=request, json={"answers": {}}),
                httpx.Response(
                    200,
                    request=request,
                    json={
                        "answers": {
                            "requested": {"choice": "yes", "confidence": 0.9},
                            "extra": {"choice": "no", "confidence": 0.7},
                        }
                    },
                ),
            ]
        )
        args = (
            "batch",
            {},
            {"requested": "Review this file."},
            "file",
            {},
            {"model": "test"},
        )
        with self.assertRaises(IncompleteDecisionResponse):
            await provider.decisions(*args)
        self.assertEqual(
            await provider.decisions(*args), {"requested": (True, 0.9, "test")}
        )
