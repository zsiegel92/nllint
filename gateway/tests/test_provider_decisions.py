import json
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock

import httpx
from pydantic import JsonValue

from nllint_gateway.provider_requests import (
    AdjudicationState,
    CandidateSnippet,
    SourceFile,
)
from nllint_gateway.providers import (
    AdjudicationTrace,
    Decision,
    IncompleteDecisionResponse,
    Providers,
)
from nllint_gateway.routing import ProviderRoute
from nllint_gateway.upstream import parse_retry_after


class ProviderDecisionsTest(IsolatedAsyncioTestCase):
    def test_retry_after_accepts_seconds_and_http_dates(self):
        self.assertEqual(
            parse_retry_after("Sun, 06 Nov 1994 08:49:37 GMT"),
            datetime(1994, 11, 6, 8, 49, 37, tzinfo=UTC),
        )
        before = datetime.now(UTC)
        deadline = parse_retry_after("3")
        assert deadline is not None
        self.assertGreaterEqual(deadline, before + timedelta(seconds=3))
        self.assertLessEqual(deadline, datetime.now(UTC) + timedelta(seconds=3))
        self.assertIsNone(parse_retry_after("invalid"))

    async def test_response_must_answer_every_requested_question(self):
        provider = Providers.__new__(Providers)
        provider.observation = Mock(return_value=nullcontext())
        payloads: list[JsonValue] = [
            {"answers": {}},
            {
                "answers": {
                    "requested": {"choice": "yes", "confidence": 0.9},
                    "extra": {"choice": "no", "confidence": 0.7},
                }
            },
        ]
        responses = iter(payloads)

        def reply(request: httpx.Request):
            self.assertEqual(str(request.url), "https://example.test/v1/systemone")
            self.assertEqual(request.headers["Authorization"], "Bearer mock")
            self.assertEqual(
                json.loads(request.content),
                {
                    "model": "test",
                    "state": {
                        "file": {"source": "print(1)"},
                        "rule": "Test rule",
                        "project_instructions": "",
                        "candidates": {
                            "1": {"start": 1, "end": 1, "snippet": "print(1)"}
                        },
                    },
                    "questions": {
                        "requested": {
                            "type": "choice",
                            "instructions": "Review this file.",
                            "criteria": {
                                "yes": "The supplied code contains an instance of the stated violation.",
                                "no": "The supplied code does not contain an instance of the stated violation.",
                            },
                        },
                    },
                },
            )
            return httpx.Response(200, json=next(responses))

        args = (
            "batch",
            AdjudicationState(
                file=SourceFile(source="print(1)"),
                rule="Test rule",
                project_instructions="",
                candidates={"1": CandidateSnippet(start=1, end=1, snippet="print(1)")},
            ),
            {"requested": "Review this file."},
            ProviderRoute(
                base_url="https://example.test", model="test", api_key="mock"
            ),
        )
        trace = AdjudicationTrace(file="test.py", rule="test.md", pair_id=1)
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
            provider.http = http
            with self.assertRaises(IncompleteDecisionResponse):
                _ = await provider.decisions(*args, trace=trace)
            self.assertEqual(
                await provider.decisions(*args, trace=trace),
                {"requested": Decision(True, 0.9, "test")},
            )
