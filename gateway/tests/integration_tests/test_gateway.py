# pyright: standard
"""Run against a disposable Postgres database initialized with schema.sql."""

import asyncio
import json
import os
import unittest
from datetime import UTC, datetime
from secrets import randbelow
from time import monotonic, sleep
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import asyncpg
import httpx
from blake3 import blake3
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from nllint_gateway.agentic import AgentEvaluation, AgentIdentity
from nllint_gateway.contracts import LineRange
from nllint_gateway.jobs import Worker
from nllint_gateway.lint import ReadyLintResult, RuleResult
from nllint_gateway.main import app, create_app
from nllint_gateway.provider_requests import ProviderRequestOptions
from nllint_gateway.providers import Decision, Providers
from nllint_gateway.reviewer_prompt_optimization import ReviewerPromptResult
from nllint_gateway.services import services_for
from nllint_gateway.sql_annotation_singleton import sql

UI = {"X-NLLint-UI": "1"}


@unittest.skipUnless(
    os.environ.get("NLLINT_TEST_DATABASE_URL"), "set NLLINT_TEST_DATABASE_URL"
)
class GatewayTest(unittest.TestCase):
    def test_active_poll_recovers_missed_dispatch_and_worker_retries(self):
        user = 50_000_000 + randbelow(1_000_000_000)
        env = {
            "DATABASE_URL": os.environ["NLLINT_TEST_DATABASE_URL"],
            "NLLINT_SESSION_SECRET": "local-integration-signing-secret-123456",
            "NLLINT_PROVIDER_ENCRYPTION_KEY": Fernet.generate_key().decode(),
            "TYPESAFE_API_KEY": "mock",
            "OPENROUTER_API_KEY": "mock",
            "LANGFUSE_PUBLIC_KEY": "pk-test",
            "LANGFUSE_SECRET_KEY": "sk-test",
            "LANGFUSE_TRACING_ENABLED": "false",
            "NLLINT_ANNOTATION_DELAY_SECONDS": "60",
            "NLLINT_APP_URL": "http://127.0.0.1",
            "GITHUB_CLIENT_ID": "test-client",
            "GITHUB_CLIENT_SECRET": "mock",
            "ALLOWED_GITHUB_USER_IDS": str(user),
        }
        dispatch = AsyncMock(side_effect=RuntimeError("submission missed"))
        hosted = create_app(dispatch)
        with (
            patch.dict(os.environ, env),
            TestClient(hosted, base_url=env["NLLINT_APP_URL"]) as client,
        ):
            self.login(client, user)
            key = self.key(client)
            trace = self.submit(
                client,
                key,
                {
                    "project": "recovery",
                    "path": "sample.py",
                    "source": "pass",
                    "prompt": "",
                    "rules": [
                        {"id": "a", "path": "rules/a.md", "text": "Find violations"}
                    ],
                },
            )
            submitted = dispatch.await_args
            portal = client.portal
            assert submitted is not None and portal is not None
            run = submitted.args[0][0]
            dispatch.reset_mock(side_effect=True)
            services = services_for(hosted)
            worker = Worker(
                services.db, services.providers, services.settings, services.routing
            )

            async def make_stale():
                async with services.db.tenant(user) as conn:
                    update_runs: sql = """
                        UPDATE runs SET available_at=now()-interval '6 seconds' WHERE id=$1
                    """
                    await conn.execute(
                        update_runs,
                        run.id,
                    )

            def poll():
                return self.json(
                    client.post("/v1/lint/results", headers=key, json={"ids": [trace]})
                )[0]["status"]

            self.assertEqual(poll(), "pending")
            dispatch.assert_not_awaited()
            portal.call(make_stale)
            self.assertEqual(poll(), "pending")
            dispatch.assert_awaited_once_with([run])
            self.assertEqual(poll(), "pending")
            dispatch.assert_awaited_once()

            async def tick():
                with patch.object(worker, "reserve", return_value=None):
                    return await worker.tick(slot=None, user_id=user, run_id=run.id)

            with patch.object(
                Providers, "decisions", side_effect=RuntimeError("temporary")
            ):
                self.assertEqual(portal.call(tick), 5)
                self.assertIsNone(portal.call(tick))
            portal.call(make_stale)

            async def decisions(_, batch, state, instructions, route, **kwargs):
                return {key: Decision(False, 0.95, route.model) for key in instructions}

            with patch.object(Providers, "decisions", decisions):
                self.assertEqual(portal.call(tick), 0)
            self.assertEqual(poll(), "ready")
            dispatch.assert_awaited_once()
            pair_id = self.wait(client, key, trace)[0].pair_id
            dispatch.reset_mock()
            self.json(
                client.put(
                    f"/api/pairs/{pair_id}/file", headers=UI, json={"decision": True}
                )
            )
            dispatch.assert_awaited_once()
            annotation = dispatch.await_args
            assert annotation is not None
            delayed = annotation.args[0][0]
            self.assertEqual(delayed.id, run.id)
            self.assertGreater(delayed.delay_seconds, 59)
            self.assertEqual(poll(), "pending")
            dispatch.assert_awaited_once()

    def test_review_provider_versions_and_tenant_isolation(self):
        user = 50_000_000 + randbelow(1_000_000_000)
        other = user + 1
        env = {
            "DATABASE_URL": os.environ["NLLINT_TEST_DATABASE_URL"],
            "NLLINT_SESSION_SECRET": "local-integration-signing-secret-123456",
            "NLLINT_PROVIDER_ENCRYPTION_KEY": Fernet.generate_key().decode(),
            "TYPESAFE_API_KEY": "mock",
            "OPENROUTER_API_KEY": "mock",
            "LANGFUSE_PUBLIC_KEY": "pk-test",
            "LANGFUSE_SECRET_KEY": "sk-test",
            "LANGFUSE_TRACING_ENABLED": "false",
            "NLLINT_APP_URL": "http://127.0.0.1",
            "GITHUB_CLIENT_ID": "test-client",
            "GITHUB_CLIENT_SECRET": "mock",
            "ALLOWED_GITHUB_USER_IDS": f"{user},{other}",
            "NLLINT_ANNOTATION_DELAY_SECONDS": "2",
            "NLLINT_DECISION_REQUESTS_PER_MINUTE": "6000",
            "NLLINT_RANGE_REQUESTS_PER_MINUTE": "6000",
            "NLLINT_ALLOWED_PROVIDER_BASE_URLS": "https://model.example.test",
        }
        calls = []

        async def fake_response():
            return httpx.Response(
                200,
                json={
                    "id": "mock-request",
                    "model": "resolved-model",
                    "usage": {
                        "prompt_tokens": 12,
                        "completion_tokens": 3,
                        "cost": 0.001,
                    },
                },
            )

        async def decisions(_, batch, state, instructions, route, *, trace, audit=None):
            calls.append((trace.stage, len(instructions), route.model))
            assert audit is not None
            await audit.record(
                ProviderRequestOptions(model=route.model),
                fake_response,
                question_count=len(instructions),
            )
            return {
                key: Decision(
                    ("detect" in instruction)
                    if trace.stage == "file-candidates"
                    else key == "2",
                    0.95,
                    route.model,
                )
                for key, instruction in instructions.items()
            }

        async def candidates(_, batch, candidate, route, *, trace, audit=None):
            calls.append(("ranges", candidate.rule, route.model))
            assert audit is not None
            await audit.record(
                ProviderRequestOptions(
                    model=route.model, service_tier=route.service_tier
                ),
                fake_response,
            )
            return [LineRange(start=2, end=3), LineRange(start=5, end=5)], route.model

        with (
            patch.dict(os.environ, env),
            patch.object(Providers, "decisions", decisions),
            patch.object(Providers, "candidates", candidates),
            TestClient(app, base_url="http://127.0.0.1") as client,
        ):
            self.assertEqual(client.get("/api/keys").status_code, 401)
            self.login(client, user, destination="/datasets")
            defaults = self.json(client.get("/api/agentic-labelers"))
            self.assertEqual(len(defaults), 1)
            default_labeler = defaults[0]
            self.assertTrue(default_labeler["built_in"])
            self.assertEqual(default_labeler["name"], "gpt-sol-6.2-low")
            self.assertEqual(default_labeler["model"], "openai/gpt-6.2-sol")
            self.assertEqual(default_labeler["reasoning_effort"], "low")
            self.assertEqual(
                default_labeler["instructions"],
                "Thoroughly adjudicate this potential code smell. "
                "Use as few lookups as possible but be sure to understand the context!",
            )
            custom_labeler = self.json(
                client.post(
                    "/api/agentic-labelers",
                    headers=UI,
                    json={"name": default_labeler["name"], "model": "example/custom"},
                ),
                201,
            )
            self.assertFalse(custom_labeler["built_in"])
            self.assertEqual(
                self.json(client.get("/api/agentic-labelers")),
                [default_labeler, custom_labeler],
            )
            custom_path = f"/api/agentic-labelers/{custom_labeler['id']}"
            edits = {
                "name": "Renamed reviewer",
                "model": "example/updated",
                "reasoning_effort": "medium",
                "max_tool_calls": 2,
                "instructions": "Review the changed rules.",
            }
            self.assertEqual(
                client.post(
                    "/api/agentic-labelers?create_only=true",
                    headers=UI,
                    json={**edits, "name": custom_labeler["name"]},
                ).status_code,
                409,
            )
            self.assertEqual(
                client.put(
                    f"/api/agentic-labelers/{default_labeler['id']}",
                    headers=UI,
                    json=edits,
                ).status_code,
                404,
            )
            updated_labeler = self.json(client.put(custom_path, headers=UI, json=edits))
            self.assertEqual(updated_labeler["id"], custom_labeler["id"])
            self.assertEqual({field: updated_labeler[field] for field in edits}, edits)
            self.assertEqual(
                self.json(client.get("/api/agentic-labelers")),
                [default_labeler, updated_labeler],
            )
            self.assertEqual(
                client.post("/api/keys", json={"name": "blocked"}).status_code, 403
            )
            key = self.key(client)
            registered = self.json(
                client.post("/api/projects", headers=UI, json={"name": "demo"}), 201
            )
            self.assertEqual(registered["requests"], 0)
            data = {
                "project": "demo",
                "path": "a.py",
                "source": "a\nb\nc\nd\ne\n",
                "rules": [
                    {"id": "a", "path": "rules/a.md", "text": "detect the marker"},
                    {
                        "id": "b",
                        "path": "rules/b.md",
                        "text": "find a different marker",
                    },
                ],
            }
            first_submission = self.json(
                client.post("/v1/lint", headers=key, json=data), 202
            )
            trace_id = first_submission["id"]
            self.assertEqual(first_submission["new_rule_ids"], ["a", "b"])
            ready = self.wait(client, key, trace_id)
            self.assertEqual([row.evaluated for row in ready], [True, True])
            self.assertEqual(
                self.json(client.get(f"/api/traces/{trace_id}/source")),
                {"file_path": data["path"], "source": data["source"]},
            )
            self.assertEqual(len(calls), 3)
            self.assertEqual(calls[0][:2], ("file-candidates", 2))
            repeated = self.json(client.post("/v1/lint", headers=key, json=data))
            self.assertEqual(repeated["id"], trace_id)
            self.assertEqual(repeated["new_rule_ids"], [])
            self.assertEqual(repeated["results"], [row.model_dump() for row in ready])
            project = self.json(client.get("/api/projects"))[0]
            self.assertEqual((project["rules"], project["requests"]), (2, 1))
            key_id = self.json(client.get("/api/keys"))[0]["id"]
            self.assertEqual(
                self.json(client.get("/api/projects", params={"key_id": key_id})),
                [project],
            )
            self.assertEqual(
                self.json(client.get("/api/projects", params={"key_id": -1})), []
            )
            trace = self.json(client.get("/api/traces"))["traces"][0]
            first, second = trace["cells"]
            self.assertTrue(first["ranges_checked"])
            self.assertFalse(second["ranges_checked"])
            unlabeled_dataset = self.json(
                client.post(
                    "/api/eval-sets",
                    headers=UI,
                    json={
                        "name": "Unlabeled selection",
                        "examples": [{"trace_id": trace_id, "run_id": first["run_id"]}],
                    },
                ),
                201,
            )
            self.assertFalse(unlabeled_dataset["frozen"])
            self.assertEqual(
                unlabeled_dataset["baseline_rule_version"], first["rule_version"]
            )
            score_path = f"/api/eval-sets/{unlabeled_dataset['id']}/score"
            unlabeled_score = self.json(
                client.post(
                    score_path, headers=UI, json={"rule_version": first["rule_version"]}
                )
            )
            self.assertEqual(unlabeled_score["unlabeled"], 1)
            self.assertIsNone(unlabeled_score["examples"][0]["expected"])
            response = client.get("/api/export/all", params={"trace_id": trace_id})
            records = [json.loads(line) for line in response.text.splitlines()]
            positive, negative = sorted(records, key=lambda row: row["rule_id"])
            self.assertEqual(positive["source"], data["source"])
            self.assertEqual(positive["ranges"][0]["snippet"], "b\nc")
            self.assertIsNone(positive["ranges"][0]["annotation"])
            self.assertFalse(negative["questions"][0]["decision"])
            self.assertEqual(negative["ranges"], [])
            self.assertEqual(
                client.get("/api/export/annotated", params={"trace_id": trace_id}).text,
                "",
            )
            self.assertEqual(first["ranges"][0]["preview"], "b\nc")
            self.assertEqual(ready[1].ranges, [])
            for issue in ("file-range-positives", "adjudicated-positives"):
                filtered = self.json(
                    client.get(
                        "/api/traces", params={"issue": issue, "trace_id": trace_id}
                    )
                )
                self.assertEqual(
                    [trace["id"] for trace in filtered["traces"]], [trace_id]
                )
                clean = self.json(
                    client.get(
                        "/api/traces", params={"issue": issue, "rule": "rules/b.md"}
                    )
                )
                self.assertEqual(clean["traces"], [])

            history_path = f"/api/runs/{first['run_id']}/provider-requests"
            history = self.json(client.get(history_path))
            self.assertEqual(len(history["requests"]), 3)
            self.assertEqual(history["settings"]["ranges"]["service_tier"], "flex")
            self.assertEqual(history["requests"][0]["question_count"], 2)
            self.assertEqual(history["requests"][1]["usage"]["cost"], 0.001)
            self.assertEqual(
                history["requests"][1]["request_options"]["service_tier"], "flex"
            )
            self.assertTrue(all(not item["reused"] for item in history["requests"]))

            renamed = self.submit(client, key, {**data, "path": "renamed.py"})
            renamed_ready = self.wait(client, key, renamed)
            self.assertEqual([row.evaluated for row in renamed_ready], [False, False])
            self.assertEqual(
                [(row.rule_id, row.ranges) for row in renamed_ready],
                [(row.rule_id, row.ranges) for row in ready],
            )
            self.assertNotEqual(renamed_ready[0].pair_id, ready[0].pair_id)
            self.assertEqual(
                len(calls), 3, "a different path reused the three model stages"
            )

            renamed_view = self.json(client.get(f"/api/traces?trace_id={renamed}"))[
                "traces"
            ][0]
            renamed_run = renamed_view["cells"][0]["run_id"]
            reused = self.json(client.get(f"/api/runs/{renamed_run}/provider-requests"))
            self.assertEqual(
                [item["id"] for item in reused["requests"]],
                [item["id"] for item in history["requests"]],
            )
            self.assertTrue(all(item["reused"] for item in reused["requests"]))

            catalog = self.json(
                client.get("/api/rules", params={"search": "rules/a.md"})
            )
            self.assertEqual(len(catalog), 1)
            selected_a = catalog[0]
            self.assertEqual(selected_a["name"], "a")
            self.assertEqual(selected_a["file_positives"], 2)
            self.assertEqual(selected_a["range_positives"], 4)
            self.assertEqual(selected_a["adjudicated_positives"], 2)
            alternate = {
                **data,
                "path": "more.py",
                "rules": [
                    data["rules"][0],
                    {**data["rules"][1], "text": "detect a second marker"},
                ],
            }
            higher = self.submit(client, key, alternate)
            self.wait(client, key, higher)
            newer = self.submit(client, key, {**data, "path": "later.py"})
            self.wait(client, key, newer)
            filter_params = [("rule_version", selected_a["id"])]
            ranked = self.json(client.get("/api/traces", params=filter_params))[
                "traces"
            ]
            self.assertEqual((ranked[0]["id"], ranked[0]["score"]), (higher, 16))
            self.assertEqual(ranked[1]["score"], 8)
            newest = self.json(
                client.get("/api/traces", params=[*filter_params, ("sort", "newest")])
            )
            self.assertEqual(newest["traces"][0]["id"], newer)
            versions = self.json(
                client.get("/api/rules", params={"search": "rules/b.md"})
            )
            self.assertEqual(len(versions), 2)
            self.assertNotEqual(versions[0]["id"], versions[1]["id"])
            positive_b = next(item for item in versions if item["file_positives"])
            negative_b = next(item for item in versions if not item["file_positives"])
            only_b = self.json(
                client.get("/api/traces", params={"rule_version": positive_b["id"]})
            )
            self.assertEqual([item["id"] for item in only_b["traces"]], [higher])
            any_selected = self.json(
                client.get(
                    "/api/traces",
                    params=[
                        *filter_params,
                        ("rule_version", negative_b["id"]),
                    ],
                )
            )
            self.assertEqual(
                [item["id"] for item in any_selected["traces"]],
                [item["id"] for item in ranked],
            )

            self.json(
                client.put(
                    f"/api/pairs/{second['pair_id']}/file",
                    headers=UI,
                    json={"decision": True},
                )
            )
            self.assertEqual(
                client.get(f"/v1/lint/{trace_id}", headers=key).status_code, 202
            )
            batch = self.json(
                client.post(
                    "/v1/lint/results",
                    headers=key,
                    json={"ids": [trace_id, renamed, trace_id]},
                )
            )
            self.assertEqual([item["id"] for item in batch], [trace_id, renamed])
            self.assertEqual([item["status"] for item in batch], ["pending", "ready"])
            self.assertEqual(
                batch[1], self.json(client.get(f"/v1/lint/{renamed}", headers=key))
            )
            self.assertEqual(self.wait(client, key, trace_id)[1].ranges[0].start, 2)
            labeled_file = self.json(
                client.get("/api/export/annotated", params={"trace_id": trace_id})
            )
            self.assertEqual(labeled_file["rule_id"], second["rule_id"])
            self.assertTrue(labeled_file["file_label"])
            self.json(
                client.put(
                    f"/api/pairs/{second['pair_id']}/range",
                    headers=UI,
                    json={"start": 4, "end": 4, "decision": True},
                )
            )
            since = self.json(
                client.get("/v1/sync", headers=key, params={"project": "demo"})
            )
            self.assertTrue(since["changes"][0]["has_violation"])
            self.assertIn('"snippet": "d"', client.get("/api/export/adjudication").text)
            response = client.get(
                "/api/export/all",
                params={"trace_id": trace_id, "rule_version": second["rule_version"]},
            )
            annotated = json.loads(response.text)
            self.assertTrue(annotated["file_label"])
            self.assertTrue(
                any(
                    region["annotation"] and not region["candidate"]
                    for region in annotated["ranges"]
                )
            )
            self.assertEqual(
                self.json(
                    client.get("/api/export/annotated", params={"trace_id": trace_id})
                ),
                annotated,
            )
            self.assertIn(
                '"coverage": "reviewed-positives"',
                client.get("/api/export/ranges").text,
            )

            self.assertEqual(annotated["labeler_identity"]["user_id"], user)
            self.assertEqual(annotated["labeler_identity"]["origin"], "webapp")
            self.assertEqual(len(annotated["labeler_identity"]["signature"]), 64)
            self.assertEqual(ready[0].pair_id, first["pair_id"])
            self.assertEqual(client.post("/v1/traces/search", json={}).status_code, 401)
            search = {"path": "a.py", "source_text": "d", "min_confidence": 0.8}
            self.assertEqual(
                self.json(client.post("/v1/traces/search", headers=key, json=search))[
                    "traces"
                ][0]["id"],
                trace_id,
            )
            mcp_request = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "search_traces", "arguments": {"query": search}},
            }
            mcp_headers = {
                **key,
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-06-18",
            }
            self.assertEqual(client.post("/mcp", json=mcp_request).status_code, 401)
            mcp_response = self.json(
                client.post("/mcp", json=mcp_request, headers=mcp_headers)
            )
            self.assertFalse(mcp_response["result"].get("isError"), mcp_response)
            self.assertEqual(
                mcp_response["result"]["structuredContent"]["traces"][0]["id"], trace_id
            )

            write = self.json(
                client.post(
                    "/mcp",
                    headers=mcp_headers,
                    json={
                        **mcp_request,
                        "params": {
                            "name": "annotate_range",
                            "arguments": {
                                "pair_id": first["pair_id"],
                                "start": 1,
                                "end": 1,
                                "decision": False,
                                "identity": {
                                    "type": "BOT",
                                    "model": "example/reviewer",
                                },
                            },
                        },
                    },
                )
            )
            self.assertEqual(write["result"]["structuredContent"], {"decision": False})
            run = self.json(client.get(f"/v1/runs/{first['run_id']}", headers=key))
            self.assertEqual(
                run["ranges"][0]["labeler_identity"],
                {
                    "type": "BOT",
                    "origin": "mcp",
                    "model": "example/reviewer",
                    "key_id": key_id,
                },
            )

            def mcp_tool(name, arguments, *, expect_error=False):
                reply = self.json(
                    client.post(
                        "/mcp",
                        headers=mcp_headers,
                        json={
                            **mcp_request,
                            "params": {"name": name, "arguments": arguments},
                        },
                    )
                )["result"]
                if expect_error:
                    self.assertTrue(reply.get("isError"), reply)
                    return reply["content"]
                self.assertFalse(reply.get("isError"), reply)
                return reply["structuredContent"]

            self.assertEqual(ready[0].run_id, first["run_id"])
            issue_path = f"/v1/pairs/{first['pair_id']}/issue"
            span = {"start": 1, "end": 1}
            issue = mcp_tool(
                "read_issue",
                {"pair_id": first["pair_id"], "span": span, "run_id": first["run_id"]},
            )
            self.assertEqual(
                issue,
                self.json(
                    client.post(
                        issue_path,
                        params={"run_id": first["run_id"]},
                        headers=key,
                        json=span,
                    )
                ),
            )
            self.assertEqual(issue["run_id"], first["run_id"])
            self.assertEqual(issue["annotation_range"], span)
            self.assertEqual(
                issue["source_excerpt"]["lines"][0], run["source"].splitlines()[0]
            )
            self.assertEqual(issue["rule"], run["rule"])
            self.assertIs(issue["ranges"][0]["annotation"], False)
            self.assertNotIn("source", issue)
            unavailable = client.post(
                issue_path,
                params={"run_id": 999_999_999},
                headers=key,
                json=span,
            )
            self.assertEqual(unavailable.status_code, 404)

            self.check_range_batch(client, key, mcp_tool, first, second)

            labeler = mcp_tool(
                "configure_labeler",
                {
                    "config": {
                        "name": "Test labeler",
                        "model": "example/reasoning",
                        "max_tool_calls": 1,
                        "instructions": "Review parser contracts.",
                        "reasoning_effort": "high",
                    }
                },
            )
            self.assertEqual(labeler["configured_via"], "mcp")
            self.assertEqual(labeler["reasoning_effort"], "high")

            def mock_agent(messages, info):
                self.assertEqual(
                    info.model_settings["openrouter_reasoning"], {"effort": "high"}
                )
                if info.function_tools:
                    return ModelResponse(
                        parts=[
                            ToolCallPart(
                                "search_code",
                                {
                                    "query": {
                                        "path": "renamed.py",
                                        "terms": ["D", "a"],
                                    },
                                },
                            )
                        ]
                    )
                context = next(
                    part
                    for message in messages
                    for part in message.parts
                    if isinstance(part, ToolReturnPart)
                    and part.tool_name == "search_code"
                )
                assert isinstance(context.content, list)
                match = context.content[0]
                assert isinstance(match, dict)
                self.assertEqual(match["path"], "renamed.py")
                self.assertEqual(match["match_line"], 4)
                self.assertEqual(match["source"], data["source"].rstrip("\n"))
                return ModelResponse(
                    parts=[
                        ToolCallPart(
                            info.output_tools[0].name,
                            {
                                "ranges": [{"start": 1, "end": 1}],
                            },
                        )
                    ]
                )

            with patch(
                "nllint_gateway.agentic.OpenRouterModel",
                return_value=FunctionModel(mock_agent),
            ):
                agentic = mcp_tool(
                    "label_run",
                    {"run_id": first["run_id"], "labeler_id": labeler["id"]},
                )
            self.assertTrue(agentic["violates"])
            self.assertEqual(agentic["labeler_identity"]["harness_version"], "4")
            self.assertEqual(agentic["labeler_identity"]["origin"], "agentic")
            self.assertEqual(agentic["labeler_identity"]["invoked_via"], "mcp")
            trajectory_id = agentic["labeler_identity"]["trajectory_id"]
            trajectory = mcp_tool(
                "read_agent_trajectory", {"trajectory_id": trajectory_id}
            )
            self.assertEqual(
                trajectory,
                self.json(
                    client.get(f"/v1/agent-trajectories/{trajectory_id}", headers=key)
                ),
            )
            self.assertEqual(trajectory["run_id"], first["run_id"])
            self.assertFalse(trajectory["failed"])
            self.assertIsNone(trajectory["langfuse_url"])
            call, returned = trajectory["events"]
            self.assertEqual((call["kind"], call["tool"]), ("call", "search_code"))
            self.assertEqual(call["call_id"], returned["call_id"])
            self.assertEqual(returned["kind"], "return")
            self.assertEqual(returned["data"][0]["path"], "renamed.py")

            def interrupted_agent(messages, info):
                if not info.function_tools:
                    raise RuntimeError("fixture model failed after reading context")
                return mock_agent(messages, info)

            with patch(
                "nllint_gateway.agentic.OpenRouterModel",
                return_value=FunctionModel(interrupted_agent),
            ):
                failure = client.post(
                    f"/v1/runs/{first['run_id']}/agentic-label",
                    headers=key,
                    json={"labeler_id": labeler["id"]},
                )
            self.assertEqual(failure.status_code, 502)
            failed_trajectory = mcp_tool(
                "read_agent_trajectory",
                {"trajectory_id": failure.headers["X-NLLint-Trajectory"]},
            )
            self.assertTrue(failed_trajectory["failed"])
            self.assertEqual(
                [event["kind"] for event in failed_trajectory["events"]],
                ["call", "return"],
            )

            summary = mcp_tool(
                "search_traces", {"query": {"trace_id": trace_id, "summary_only": True}}
            )
            agent_summary = summary["traces"][0]["cells"][0]["agentic_labels"][0]
            self.assertEqual(agent_summary["range_count"], 1)
            self.assertEqual(agent_summary["ranges"], [])
            self.assertNotIn("instructions", agent_summary["labeler_identity"])

            dataset_path = "/api/eval-sets"
            for example in (
                {"run_id": first["run_id"]},
                {"run_id": first["run_id"], "labeler_id": labeler["id"]},
                {"run_id": first["run_id"], "ranges": [{"start": 1, "end": 1}]},
            ):
                self.assertEqual(
                    client.post(
                        dataset_path,
                        headers=UI,
                        json={
                            "name": "Missing MCP reference",
                            "annotation_source": "mcp",
                            "examples": [example],
                        },
                    ).status_code,
                    422,
                )
            self.json(
                client.post(
                    dataset_path,
                    headers=UI,
                    json={
                        "name": "Human annotations",
                        "annotation_source": "human",
                        "examples": [{"run_id": second["run_id"]}],
                    },
                ),
                201,
            )
            self.assertEqual(
                client.post(
                    dataset_path,
                    headers=UI,
                    json={
                        "name": "Mismatched source",
                        "annotation_source": "mcp",
                        "examples": [{"run_id": second["run_id"]}],
                    },
                ).status_code,
                422,
            )
            for cell, decision in ((first, True), (renamed_view["cells"][0], False)):
                mcp_tool(
                    "annotate_file",
                    {
                        "pair_id": cell["pair_id"],
                        "run_id": cell["run_id"],
                        "decision": decision,
                    },
                )
            self.assertEqual(
                client.post(
                    dataset_path,
                    headers=UI,
                    json={
                        "name": "Mismatched source",
                        "annotation_source": "human",
                        "examples": [{"run_id": first["run_id"]}],
                    },
                ).status_code,
                422,
            )
            dataset = mcp_tool(
                "create_eval_set",
                {
                    "dataset": {
                        "name": "parser-calibration",
                        "annotation_source": "mcp",
                        "examples": [
                            {"run_id": first["run_id"]},
                            {"run_id": renamed_run},
                        ],
                    }
                },
            )
            baseline = mcp_tool(
                "score_eval_set",
                {
                    "set_id": dataset["id"],
                    "query": {
                        "rule_version": first["rule_version"],
                        "threshold": 0.8,
                    },
                },
            )
            self.assertEqual(
                baseline["file_counts"],
                {
                    "tp": 1,
                    "fp": 1,
                    "tn": 0,
                    "fn": 0,
                    "failed": 0,
                    "incomplete": 0,
                    "missing": 0,
                },
            )
            self.assertEqual(
                baseline["exact_range_counts"], {"tp": 0, "fp": 1, "fn": 0}
            )
            revised = {
                **data,
                "rules": [
                    {**data["rules"][0], "text": "Check a stricter marker."},
                    data["rules"][1],
                ],
            }
            revised_id = self.submit(client, key, revised)
            self.wait(client, key, revised_id)
            revised_view = self.json(client.get(f"/api/traces?trace_id={revised_id}"))[
                "traces"
            ][0]
            candidate_version = revised_view["cells"][0]["rule_version"]
            members = [
                {"trace_id": trace_id, "run_id": first["run_id"]},
                {"trace_id": trace_id, "run_id": second["run_id"]},
                {"trace_id": revised_id, "run_id": second["run_id"]},
            ]
            self.assertEqual(
                client.post(
                    dataset_path,
                    headers=UI,
                    json={
                        "name": "Rule collection",
                        "examples": [members[0], members[0]],
                    },
                ).status_code,
                422,
            )
            collection = self.json(
                client.post(
                    dataset_path,
                    headers=UI,
                    json={"name": "Rule collection", "examples": members},
                ),
                201,
            )
            self.assertEqual(collection["examples"], 3)
            self.assertIsNone(collection["baseline_rule_version"])
            append_path = f"/api/eval-sets/{collection['id']}/examples"
            new_member = {
                "trace_id": revised_id,
                "run_id": revised_view["cells"][0]["run_id"],
            }
            invalid_member = {"trace_id": renamed, "run_id": first["run_id"]}
            self.assertEqual(
                client.post(
                    append_path,
                    headers=UI,
                    json={"examples": [new_member, invalid_member]},
                ).status_code,
                404,
            )
            append_body = {"examples": [members[0], new_member, new_member]}
            appended = self.json(client.post(append_path, headers=UI, json=append_body))
            self.assertEqual((appended["added"], appended["examples"]), (1, 4))
            retried = self.json(client.post(append_path, headers=UI, json=append_body))
            self.assertEqual((retried["added"], retried["examples"]), (0, 4))
            members.append(new_member)
            saved = mcp_tool("list_eval_examples", {"set_id": collection["id"]})
            expected_members = {(item["trace_id"], item["run_id"]) for item in members}
            self.assertEqual(
                {(item["trace_id"], item["run_id"]) for item in saved["examples"]},
                expected_members,
            )
            self.assertEqual(
                {item["rule_id"] for item in saved["examples"]}, {"a", "b"}
            )
            self.assertTrue(
                all("violates" not in item["reference"] for item in saved["examples"])
            )

            export_path = f"/v1/eval-sets/{collection['id']}/export"
            for origin, labeled in (
                (None, set()),
                ("human", {second["run_id"]}),
                ("mcp", {first["run_id"]}),
            ):
                download = client.get(
                    export_path,
                    headers=key,
                    params={"reviewer_origin": origin} if origin else None,
                )
                self.assertEqual(download.status_code, 200)
                rows = [json.loads(line) for line in download.text.splitlines()]
                self.assertEqual(
                    {(item["trace_id"], item["run_id"]) for item in rows},
                    expected_members,
                )
                self.assertEqual(
                    {item["run_id"] for item in rows if item["file_label"] is not None},
                    labeled,
                )
            scored_later = self.json(
                client.post(
                    score_path,
                    headers=UI,
                    json={
                        "rule_version": first["rule_version"],
                        "annotation_source": "mcp",
                    },
                )
            )
            self.assertEqual(scored_later["unlabeled"], 0)
            self.assertEqual(scored_later["file_counts"]["tp"], 1)
            partial = mcp_tool(
                "score_eval_set",
                {
                    "set_id": dataset["id"],
                    "query": {
                        "rule_version": candidate_version,
                    },
                },
            )
            self.assertEqual(partial["file_counts"]["missing"], 1)
            revised_renamed_id = self.submit(
                client, key, {**revised, "path": "renamed.py"}
            )
            self.wait(client, key, revised_renamed_id)
            improved = mcp_tool(
                "score_eval_set",
                {
                    "set_id": dataset["id"],
                    "query": {
                        "rule_version": candidate_version,
                    },
                },
            )
            self.assertEqual(improved["file_counts"]["missing"], 0)
            self.assertEqual(improved["file_counts"]["fn"], 1)
            self.assertEqual(improved["file_counts"]["tn"], 1)
            self.assertEqual(improved["examples"][0]["path"], "a.py")

            examples = mcp_tool(
                "list_eval_examples", {"set_id": dataset["id"], "limit": 1}
            )
            self.assertTrue(examples["more"])
            self.assertEqual(examples["examples"][0]["reference"]["file_path"], "a.py")
            self.assertNotIn("source", examples["examples"][0])

            peer = mcp_tool(
                "configure_labeler",
                {
                    "config": {
                        "name": "Second opinion",
                        "model": "example/other",
                        "max_tool_calls": 0,
                    }
                },
            )

            def clean_agent(_, info):
                self.assertFalse(info.function_tools)
                self.assertNotIn("openrouter_reasoning", info.model_settings)
                return ModelResponse(
                    parts=[ToolCallPart(info.output_tools[0].name, {"ranges": []})]
                )

            with patch(
                "nllint_gateway.agentic.OpenRouterModel",
                return_value=FunctionModel(clean_agent),
            ):
                batch = mcp_tool(
                    "label_runs",
                    {
                        "run_ids": [first["run_id"], renamed_run],
                        "labeler_id": peer["id"],
                    },
                )
            self.assertEqual(
                [row["violates"] for row in batch["results"]], [False, False]
            )
            peer_conflict = self.json(
                client.get(
                    "/api/traces",
                    params={
                        "trace_id": trace_id,
                        "issue": "agent-agent-disagreements",
                        "sort": "disagreement",
                        "agent_labeler_id": labeler["id"],
                        "peer_labeler_id": peer["id"],
                    },
                )
            )
            self.assertEqual(
                peer_conflict["traces"][0]["matching_run_ids"], [first["run_id"]]
            )
            self.assertEqual(peer_conflict["traces"][0]["disagreements"], 1)

            exported_set = client.get(dataset["export_path"], headers=key)
            self.assertEqual(exported_set.status_code, 200)
            dataset_rows = [json.loads(line) for line in exported_set.text.splitlines()]
            self.assertEqual(
                dataset_rows[0]["reference"]["labeler_identity"]["origin"], "mcp"
            )
            self.assertEqual(dataset_rows[1]["reference"]["ranges"], [])

            appended_frozen = self.json(
                client.post(
                    f"/api/eval-sets/{dataset['id']}/examples",
                    headers=UI,
                    json={"examples": [members[0], members[1]]},
                )
            )
            self.assertEqual(
                (appended_frozen["added"], appended_frozen["examples"]), (1, 3)
            )
            self.assertFalse(appended_frozen["frozen"])
            self.assertTrue(appended_frozen["has_frozen"])
            mixed_export = client.get(dataset["export_path"], headers=key)
            self.assertEqual(mixed_export.status_code, 200)
            mixed_rows = [json.loads(line) for line in mixed_export.text.splitlines()]
            self.assertCountEqual(
                [row for row in mixed_rows if "violates" in row["reference"]],
                dataset_rows,
            )

            selected = client.post(
                "/v1/export/selection",
                headers=key,
                json={
                    "selection": [{"trace_id": trace_id, "run_id": first["run_id"]}],
                    "include_agentic": True,
                    "include_history": True,
                    "agent_labeler_ids": [labeler["id"]],
                },
            )
            self.assertEqual(selected.status_code, 200)
            exported_selection = json.loads(selected.text)
            self.assertEqual(exported_selection["run_id"], first["run_id"])
            self.assertEqual(
                exported_selection["annotation_history"][0]["labeler_identity"][
                    "origin"
                ],
                "mcp",
            )
            self.assertEqual(
                exported_selection["agentic_labels"][0]["labeler_id"], labeler["id"]
            )

            pipeline_only = client.post(
                "/v1/export/selection",
                headers=key,
                json={
                    "selection": [{"trace_id": trace_id, "run_id": first["run_id"]}],
                    "include_review": False,
                    "include_history": True,
                    "reviewer_origin": "human",
                },
            )
            self.assertEqual(pipeline_only.status_code, 200)
            pipeline_record = json.loads(pipeline_only.text)
            self.assertEqual(pipeline_record["annotation_history"], [])
            self.assertTrue(
                all(
                    region["candidate"] and region["annotation"] is None
                    for region in pipeline_record["ranges"]
                )
            )
            self.assertNotIn("agentic_labels", pipeline_record)

            disagreement = self.json(
                client.get(
                    "/api/traces",
                    params={
                        "issue": "agent-disagreements",
                        "sort": "confidence-desc",
                        "trace_id": trace_id,
                    },
                )
            )
            self.assertEqual(
                disagreement["traces"][0]["matching_run_ids"], [first["run_id"]]
            )
            catalog = self.json(client.get("/api/trace-search-options"))
            issue_ids = [item["value"] for item in catalog["issues"]]
            self.assertEqual(
                issue_ids[:3],
                ["has-human-annotation", "has-hosted-annotation", "has-mcp-annotation"],
            )
            self.assertEqual(
                issue_ids[-2:],
                ["mcp-without-human-annotation", "hosted-without-mcp-annotation"],
            )
            for issues, match, expected in (
                (["has-human-annotation"], "all", [second["run_id"]]),
                (["has-hosted-annotation"], "all", [first["run_id"]]),
                (["has-mcp-annotation"], "all", [first["run_id"]]),
                (["mcp-without-human-annotation"], "all", [first["run_id"]]),
                (["hosted-without-mcp-annotation"], "all", []),
                (["agent-disagreements", "has-human-annotation"], "all", []),
                (
                    ["agent-disagreements", "has-human-annotation"],
                    "any",
                    sorted([first["run_id"], second["run_id"]]),
                ),
            ):
                with self.subTest(issues=issues, match=match):
                    query = {
                        "trace_id": trace_id,
                        "issues": issues,
                        "match": match,
                        "sort": "confidence-desc",
                    }
                    browser = self.json(
                        client.post("/api/traces/search", headers=UI, json=query)
                    )
                    mcp = mcp_tool("search_traces", {"query": query})
                    self.assertEqual(mcp["more"], browser["more"])
                    for result in (browser, mcp):
                        self.assertEqual(
                            [
                                (trace["id"], trace["matching_run_ids"])
                                for trace in result["traces"]
                            ],
                            [(trace_id, expected)] if expected else [],
                        )
            exported = client.get(
                "/api/export/ranges",
                params={"trace_id": trace_id, "include_agentic": True},
            )
            self.assertIn('"coverage": "agentic"', exported.text)
            self.assertIn('"origin": "agentic"', exported.text)
            self.assertNotIn(
                '"origin": "agentic"', client.get("/api/export/ranges").text
            )

            editor_path = f"/v1/editor/pairs/{first['pair_id']}/range"
            editor = {"source": data["source"], "start": 2, "end": 3, "decision": True}
            self.assertEqual(
                client.put(
                    editor_path, headers=key, json={**editor, "source": "stale"}
                ).status_code,
                409,
            )
            self.json(client.put(editor_path, headers=key, json=editor))
            run = self.json(client.get(f"/v1/runs/{first['run_id']}", headers=key))
            self.assertEqual(
                next(
                    region["labeler_identity"]
                    for region in run["ranges"]
                    if region["start"] == 2
                ),
                {"type": "HUMAN", "origin": "ide", "user_id": user, "key_id": key_id},
            )
            self.assertEqual(
                client.put(
                    f"/v1/pairs/{first['pair_id']}/file",
                    headers=key,
                    json={
                        "decision": True,
                        "labeler_type": "HUMAN",
                        "labeler_identity": {"type": "HUMAN", "user_id": other},
                    },
                ).status_code,
                422,
            )
            self.json(
                client.put(
                    f"/v1/pairs/{first['pair_id']}/file",
                    headers=key,
                    json={"decision": True},
                )
            )
            run = self.json(client.get(f"/v1/runs/{first['run_id']}", headers=key))
            self.assertEqual(
                run["labeler_identity"],
                {"type": "BOT", "origin": "api", "key_id": key_id},
            )

            for decision in (False, None):
                self.assertEqual(
                    client.put(
                        f"/v1/pairs/{second['pair_id']}/file",
                        headers=key,
                        json={"decision": decision},
                    ).status_code,
                    409,
                )
                self.assertEqual(
                    client.put(
                        f"/v1/pairs/{first['pair_id']}/range",
                        headers=key,
                        json={"start": 2, "end": 3, "decision": decision},
                    ).status_code,
                    409,
                )
            file_path = f"/v1/pairs/{first['pair_id']}/file"
            # A negative file label would suppress the positive IDE annotation.
            self.assertEqual(
                client.put(
                    file_path, headers=key, json={"decision": False}
                ).status_code,
                409,
            )
            self.json(
                client.put(editor_path, headers=key, json={**editor, "decision": False})
            )
            # Bulk rejection must also preserve attribution on an already rejected range.
            response = client.put(
                file_path,
                headers=key,
                json={
                    "decision": False,
                    "run_id": first["run_id"],
                    "reject_all": True,
                },
            )
            self.assertEqual(response.status_code, 409)
            run = self.json(client.get(f"/v1/runs/{first['run_id']}", headers=key))
            self.assertTrue(run["file_label"])
            self.assertEqual(
                next(
                    region["labeler_identity"]["origin"]
                    for region in run["ranges"]
                    if region["start"] == 2
                ),
                "ide",
            )
            self.json(
                client.put(
                    f"/v1/pairs/{first['pair_id']}/range",
                    headers=key,
                    json={"start": 1, "end": 1, "decision": None},
                )
            )

            with patch(
                "nllint_gateway.agentic.OpenRouterModel",
                return_value=FunctionModel(mock_agent),
            ):
                request = mcp_tool(
                    "request_agent_annotations",
                    {
                        "request": {
                            "labeler_id": labeler["id"],
                            "sample": {"limit": 2},
                            "sample_trace_ids": [trace_id],
                            "below_confidence": 1,
                        }
                    },
                )
                self.assertEqual(request["run_ids"], [second["run_id"]])
                status = self.wait_for_request(
                    client, key, request["id"], disagreements_only=True
                )
                self.assertEqual(status["counts"]["completed"], 1, status)
                self.assertEqual(status["items"][0]["run_id"], second["run_id"])
                self.assertEqual(status["items"][0]["file_path"], "a.py")
                self.assertEqual(status["items"][0]["rule_id"], second["rule_id"])
                self.assertEqual(status["items"][0]["trace_id"], trace_id)
                self.assertTrue(status["items"][0]["result"]["pipeline_disagrees"])
                self.assertEqual(
                    status["items"][0]["result"]["labeler_identity"]["invoked_via"],
                    "mcp",
                )
            hosted_only = mcp_tool(
                "search_traces",
                {
                    "query": {
                        "trace_id": trace_id,
                        "issues": ["hosted-without-mcp-annotation"],
                    }
                },
            )
            self.assertEqual(
                hosted_only["traces"][0]["matching_run_ids"],
                sorted([first["run_id"], second["run_id"]]),
            )
            # Finish an older evaluation after the winning label has been committed.
            winner = status["items"][0]["result"]
            stale = AgentEvaluation(
                labeler_id=labeler["id"],
                ranges=[],
                labeler_identity=AgentIdentity(type="BOT"),
            )
            run_id = second["run_id"]
            with patch(
                "nllint_gateway.agentic.evaluate_run",
                return_value=(stale, datetime(2000, 1, 1, tzinfo=UTC)),
            ):
                direct = mcp_tool(
                    "label_run", {"run_id": run_id, "labeler_id": labeler["id"]}
                )
                queued = mcp_tool(
                    "request_agent_annotations",
                    {"request": {"run_ids": [run_id], "labeler_id": labeler["id"]}},
                )
                completed = self.wait_for_request(
                    client, key, queued["id"], disagreements_only=True
                )
                self.assertEqual(completed["items"][0]["result"], winner)
                for field in ("labeler_id", "ranges", "violates", "labeler_identity"):
                    self.assertEqual(direct[field], winner[field])
            already_labeled = mcp_tool(
                "request_agent_annotations",
                {
                    "request": {
                        "labeler_id": labeler["id"],
                        "sample": {"trace_id": trace_id},
                        "below_confidence": 0.96,
                    }
                },
            )
            self.assertEqual(already_labeled["run_ids"], [])
            priority = mcp_tool(
                "search_traces", {"query": {"trace_id": trace_id, "sort": "active"}}
            )
            self.assertGreaterEqual(priority["traces"][0]["review_priority"], 2)
            self.assertIn(
                priority["traces"][0]["cells"][0]["split"],
                {"train", "validation", "test"},
            )
            availability = mcp_tool("annotation_alignment", {"query": {}})
            self.assertFalse(availability["ready"])
            self.assertEqual(availability["minimum"], 10)
            self.assertEqual(
                client.post(
                    "/v1/reviewer-prompt-optimizations",
                    headers=key,
                    json={
                        "labeler_id": labeler["id"],
                    },
                ).status_code,
                409,
            )

            project_id = trace["project_id"]
            self.assertEqual(registered["id"], project_id)
            path = f"/api/projects/{project_id}/routing"
            self.assertEqual(
                client.put(
                    path,
                    headers=UI,
                    json={
                        "ranges": {
                            "base_url": "https://unknown.example.test",
                            "api_key": "mock",
                        }
                    },
                ).status_code,
                422,
            )
            updated = self.json(
                client.put(
                    path,
                    headers=UI,
                    json={
                        "ranges": {
                            "base_url": "https://model.example.test",
                            "model": "range-finetune",
                            "api_key": "project-secret",
                        }
                    },
                )
            )
            self.assertTrue(updated["ranges"]["custom_key"])
            self.assertNotIn("project-secret", str(updated))
            new_version = self.json(
                client.get("/v1/sync", headers=key, params={"project": "demo"})
            )
            self.assertNotEqual(new_version["version"], since["version"])
            self.assertEqual(self.json(client.get(history_path)), history)
            self.wait(client, key, self.submit(client, key, data))
            self.assertTrue(
                any(
                    call[0] == "ranges" and call[2] == "range-finetune"
                    for call in calls
                )
            )

            self.check_human_alignment(
                client, key, labeler["id"], data["rules"][1], mcp_tool
            )

            labeler_path = f"/api/agentic-labelers/{labeler['id']}"
            before_delete = self.json(client.get("/api/agentic-labelers"))
            trace_query = {"query": {"trace_id": trace_id, "summary_only": True}}
            previous_trace = mcp_tool("search_traces", trace_query)
            self.assertEqual(
                client.delete(
                    f"/api/agentic-labelers/{default_labeler['id']}", headers=UI
                ).status_code,
                404,
            )

            async def delete_during_evaluation(*args, **kwargs):
                response = await asyncio.to_thread(
                    client.delete, labeler_path, headers=UI
                )
                self.assertEqual(response.status_code, 204)
                return stale, datetime.now(UTC)

            with patch(
                "nllint_gateway.agentic.evaluate_run",
                side_effect=delete_during_evaluation,
            ):
                in_flight = self.json(
                    client.post(
                        "/api/agent-requests",
                        headers=UI,
                        json={
                            "labeler_id": labeler["id"],
                            "run_ids": [first["run_id"]],
                        },
                    ),
                    202,
                )
                stopped = self.wait_for_request(client, key, in_flight["id"])
                self.assertEqual(
                    stopped["items"][0]["result"],
                    {"error": "Agentic labeler not found"},
                )
            self.assertEqual(
                self.json(client.get("/api/agentic-labelers")),
                [item for item in before_delete if item["id"] != labeler["id"]],
            )
            self.assertEqual(
                client.put(labeler_path, headers=UI, json=edits).status_code, 404
            )
            self.assertEqual(
                client.post(
                    f"/api/runs/{first['run_id']}/agentic-label",
                    headers=UI,
                    json={"labeler_id": labeler["id"]},
                ).status_code,
                404,
            )
            self.assertEqual(
                client.post(
                    "/api/agent-requests",
                    headers=UI,
                    json={"labeler_id": labeler["id"], "run_ids": [first["run_id"]]},
                ).status_code,
                404,
            )
            for trace in previous_trace["traces"]:
                for cell in trace["cells"]:
                    cell["agentic_labels"] = [
                        result
                        for result in cell["agentic_labels"]
                        if result["labeler_id"] != labeler["id"]
                    ]
            self.assertEqual(mcp_tool("search_traces", trace_query), previous_trace)
            cleared_request = self.json(
                client.get(f"/api/agent-requests/{request['id']}")
            )
            self.assertEqual(cleared_request["counts"]["completed"], 1)
            self.assertIsNone(cleared_request["items"][0]["result"])
            self.assertEqual(client.delete(labeler_path, headers=UI).status_code, 204)
            replacement = self.json(
                client.post(
                    "/api/agentic-labelers?create_only=true",
                    headers=UI,
                    json={"name": labeler["name"], "model": labeler["model"]},
                ),
                201,
            )
            self.assertNotEqual(replacement["id"], labeler["id"])

            with patch(
                "nllint_gateway.agentic.OpenRouterModel",
                return_value=FunctionModel(
                    lambda messages, info: ModelResponse(
                        parts=[ToolCallPart(info.output_tools[0].name, {"ranges": []})]
                    )
                ),
            ):
                whole_page = mcp_tool(
                    "request_agent_annotations",
                    {
                        "request": {
                            "labeler_id": replacement["id"],
                            "sample": {"limit": 1},
                            "sample_trace_ids": [trace_id],
                            "sample_all_on_page": True,
                            "below_confidence": 1,
                        }
                    },
                )
                self.assertCountEqual(
                    whole_page["run_ids"], [first["run_id"], second["run_id"]]
                )
                status = self.wait_for_request(client, key, whole_page["id"])
                self.assertEqual(status["counts"]["completed"], 2)

                page_first = mcp_tool(
                    "request_agent_annotations",
                    {
                        "request": {
                            "labeler_id": default_labeler["id"],
                            "sample": {
                                "limit": 2,
                                "rule_version": [first["rule_version"]],
                            },
                            "sample_priority_trace_ids": [renamed],
                            "below_confidence": 1,
                        }
                    },
                )
                self.assertEqual(page_first["run_ids"], [renamed_run, first["run_id"]])
                status = self.wait_for_request(client, key, page_first["id"])
                self.assertEqual(status["counts"]["completed"], 2)

            self.check_accelerated_annotation(client, key, replacement["id"], mcp_tool)
            self.check_agent_triggers(client, key, mcp_tool)
            self.login(client, other)
            other_labelers = self.json(client.get("/api/agentic-labelers"))
            self.assertEqual(len(other_labelers), 1)
            self.assertNotEqual(other_labelers[0]["id"], default_labeler["id"])
            self.assertTrue(other_labelers[0]["built_in"])
            self.assertEqual(
                client.put(custom_path, headers=UI, json=edits).status_code, 404
            )
            self.assertEqual(client.delete(custom_path, headers=UI).status_code, 404)
            other_key = self.key(client)
            self.assertEqual(
                client.get(
                    f"/v1/agent-trajectories/{trajectory_id}", headers=other_key
                ).status_code,
                404,
            )

            self.assertEqual(self.json(client.get("/api/traces"))["traces"], [])
            self.assertEqual(
                client.get(f"/api/runs/{first['run_id']}").status_code, 404
            )
            self.assertEqual(client.get(history_path).status_code, 404)
            self.assertEqual(
                client.get(
                    f"/v1/agent-requests/{request['id']}", headers=other_key
                ).status_code,
                404,
            )
            self.assertEqual(
                client.get(f"/api/traces/{trace_id}/source").status_code, 404
            )
            self.assertEqual(client.get(path).status_code, 404)
            self.assertEqual(
                client.get(f"/v1/lint/{trace_id}", headers=other_key).status_code, 404
            )
            self.assertEqual(
                client.post(
                    "/v1/lint/results", headers=other_key, json={"ids": [trace_id]}
                ).status_code,
                404,
            )
            self.assertEqual(
                client.put(
                    f"/api/pairs/{first['pair_id']}/range",
                    headers=UI,
                    json={"start": 1, "end": 1, "decision": True},
                ).status_code,
                404,
            )
            self.assertEqual(client.get("/api/export/adjudication").text, "")
            self.assertEqual(client.get("/api/export/all").text, "")
            self.assertEqual(
                client.get(
                    f"/v1/runs/{first['run_id']}", headers=other_key
                ).status_code,
                404,
            )
            foreign = self.json(
                client.post(
                    "/v1/traces/search",
                    headers=other_key,
                    json={"trace_id": trace_id},
                )
            )
            self.assertEqual(foreign["traces"], [])
            foreign_mcp = self.json(
                client.post(
                    "/mcp",
                    headers={**mcp_headers, **other_key},
                    json={
                        **mcp_request,
                        "params": {
                            "name": "search_traces",
                            "arguments": {"query": {"trace_id": trace_id}},
                        },
                    },
                )
            )
            self.assertEqual(foreign_mcp["result"]["structuredContent"]["traces"], [])

            self.assertEqual(
                client.get(dataset["export_path"], headers=other_key).status_code, 404
            )
            self.assertEqual(
                client.post(
                    f"/v1/eval-sets/{collection['id']}/examples",
                    headers=other_key,
                    json={"examples": members[:1]},
                ).status_code,
                404,
            )
            self.wait(client, other_key, self.submit(client, other_key, data))
            self.assertNotEqual(
                self.json(client.get("/api/traces"))["traces"][0]["project_id"],
                project_id,
            )
            asyncio.run(self.assert_rls(user, other, project_id))

    def check_range_batch(self, client, key, tool, first, second):
        target = {"pair_id": first["pair_id"], "run_id": first["run_id"]}
        spans = [{"start": n, "end": n} for n in (3, 5)]
        verdicts = [
            {**span, "decision": i == 0, "reason": f"Reviewed line {span['start']}"}
            for i, span in enumerate(spans)
        ]

        def sync(cursor=0):
            return self.json(
                client.get(
                    "/v1/sync",
                    headers=key,
                    params={"project": "demo", "cursor": cursor},
                )
            )

        def history():
            return tool("annotation_history", {"pair_id": target["pair_id"]})["events"]

        original = history()
        cursor = sync()["cursor"]
        before = tool("read_issues", {**target, "spans": spans})
        self.assertEqual([item["annotation_range"] for item in before["issues"]], spans)
        self.assertNotIn("source", before)
        for invalid in (
            {"run_id": second["run_id"]},
            {"verdicts": [verdicts[0], verdicts[0]]},
            {"verdicts": [verdicts[0], {**verdicts[1], "end": 99}]},
            {"verdicts": [verdicts[0], {**verdicts[1], "start": 1, "end": 1}]},
        ):
            tool(
                "annotate_ranges",
                {**target, "verdicts": verdicts, **invalid},
                expect_error=True,
            )
        self.assertEqual(sync(cursor)["cursor"], cursor)
        self.assertEqual(history(), original)
        result = tool("annotate_ranges", {**target, "verdicts": verdicts})
        self.assertEqual(result["saved"], verdicts)
        self.assertEqual(len(history()), len(original) + 2)
        delta = sync(cursor)
        self.assertEqual(delta["cursor"], cursor + 1)
        self.assertEqual(len(delta["changes"]), 1)
        self.assertEqual(sync(cursor + 1)["changes"], [])
        after = tool("read_issues", {**target, "spans": spans})
        for verdict in verdicts:
            row = next(
                r for r in after["ranges"] if r["start"] == r["end"] == verdict["start"]
            )
            self.assertEqual(row["annotation"], verdict["decision"])
            self.assertEqual(row["labeler_identity"]["reason"], verdict["reason"])
            tool(
                "annotate_range",
                {
                    "pair_id": target["pair_id"],
                    "start": row["start"],
                    "end": row["end"],
                    "decision": None,
                },
            )

    def check_agent_triggers(self, client, key, mcp_tool):
        plan = mcp_tool("list_agent_triggers", {})
        self.assertEqual(plan, self.json(client.get("/v1/agent-triggers", headers=key)))
        self.assertEqual(plan["triggers"], [])
        labelers = self.json(client.get("/v1/agentic-labelers", headers=key))
        smart, fallback = [labeler["id"] for labeler in reversed(labelers)][:2]
        scope = {
            "all_except": True,
            "rules": ["rules/excluded.md"],
            "kind": "file",
            "threshold": 0.5,
        }
        broad = {**scope, "labeler_id": fallback}
        narrow = {**scope, "labeler_id": smart}
        plan["triggers"] = [broad, narrow]
        self.assertEqual(
            client.put("/api/agent-triggers", headers=UI, json=plan).status_code, 422
        )
        narrow["all_except"] = False
        disjoint = self.json(client.put("/api/agent-triggers", headers=UI, json=plan))
        plan["revision"] = disjoint["revision"]
        narrow.update(all_except=True, threshold=1e-6)
        plan["triggers"].extend(
            [
                {
                    "kind": "instance",
                    "labeler_id": smart,
                    "threshold": 1e-6,
                    "all_except": False,
                    "rules": ["rules/instance.md", "rules/both.md"],
                },
                {
                    "kind": "file",
                    "labeler_id": smart,
                    "threshold": 0.3,
                    "all_except": False,
                    "rules": ["rules/second-file.md"],
                },
                {
                    "kind": "instance",
                    "labeler_id": smart,
                    "threshold": 0.2,
                    "all_except": False,
                    "rules": ["rules/instance.md", "rules/second-instance.md"],
                },
            ]
        )
        saved = mcp_tool("configure_agent_triggers", {"plan": plan})
        self.assertEqual(
            saved["triggers"],
            sorted(plan["triggers"], key=lambda t: (t["threshold"], t["kind"])),
        )
        self.assertEqual(saved, self.json(client.get("/api/agent-triggers")))
        self.assertEqual(
            mcp_tool("search_trigger_rules", {"search": "rules/"})["result"],
            self.json(client.get("/api/agent-triggers/rules?search=rules/")),
        )
        listed = self.json(client.get("/api/agentic-labelers"))
        self.assertEqual([a["id"] for a in listed[:2]], [smart, fallback])
        self.assertEqual(
            client.put("/v1/agent-triggers", headers=key, json=plan).status_code, 409
        )

        async def decisions(_, batch, state, instructions, route, *, trace, audit=None):
            if trace.stage == "file-candidates":
                scores = {
                    "rules/equal.md": 0.5,
                    "rules/fallback.md": 1e-6,
                    "rules/instance.md": 1e-6,
                    "rules/second-file.md": 0.2,
                    "rules/second-instance.md": 0.9,
                }
                return {
                    k: Decision(
                        path
                        in {
                            "rules/instance.md",
                            "rules/both.md",
                            "rules/second-instance.md",
                        },
                        scores.get(path, 0),
                        route.model,
                    )
                    for k, path in trace.rules.items()
                }
            return {
                k: Decision(False, 1e-9 if k == "2" else 0.1, route.model)
                for k in instructions
            }

        def model(_, info):
            output = info.output_tools[0]
            if "decisions" in output.parameters_json_schema.get("properties", {}):
                self.assertTrue(info.function_tools)
                args = {"decisions": [True, False]}
            else:
                args = {"ranges": []}
            return ModelResponse(parts=[ToolCallPart(output.name, args)])

        names = [
            "instance",
            "fallback",
            "extreme",
            "excluded",
            "equal",
            "both",
            "second-file",
            "second-instance",
        ]
        with (
            patch.object(Providers, "decisions", decisions),
            patch(
                "nllint_gateway.agentic.OpenRouterModel",
                return_value=FunctionModel(model),
            ),
        ):
            data = {
                "project": "trigger-tests",
                "path": "sample.py",
                "source": "a\nb\nc\nd\ne",
                "rules": [{"id": n, "path": f"rules/{n}.md", "text": n} for n in names],
            }
            submission = self.submit(client, key, data)
            runs = self.wait(client, key, submission)
            for r in runs:
                url = f"/v1/runs/{r.run_id}"
                automatic = self.json(client.get(url, headers=key))["automatic_review"]
                if r.rule_id in ("excluded", "equal"):
                    self.assertIsNone(automatic)
                    continue
                request = self.wait_for_request(client, key, automatic["request_id"])
                self.assertEqual(request["items"][0]["status"], "completed", request)
                self.assertEqual(
                    request["labeler_id"],
                    fallback if r.rule_id == "fallback" else smart,
                )
                evidence = self.json(client.get(url, headers=key))
                self.assertEqual(
                    automatic["kind"],
                    "instance"
                    if r.rule_id in {"instance", "second-instance"}
                    else "file",
                )
                if r.rule_id in {"instance", "second-instance"}:
                    self.assertEqual(
                        evidence["automatic_review"]["decisions"],
                        [
                            {"start": 2, "end": 3, "violates": True},
                            {"start": 5, "end": 5, "violates": False},
                        ],
                    )
                    self.assertEqual(evidence["agentic_labels"], [])
                else:
                    self.assertEqual(
                        evidence["agentic_labels"][0]["labeler_identity"][
                            "invoked_via"
                        ],
                        "trigger",
                    )
            self.assertEqual(self.submit(client, key, data), submission)

        # Moving the fallback threshold below a peer reorders both the plan and routing.
        saved["triggers"][-1]["threshold"] = 1e-8
        reordered = self.json(client.put("/v1/agent-triggers", headers=key, json=saved))
        self.assertEqual(reordered["triggers"][0]["labeler_id"], fallback)
        with (
            patch.object(Providers, "decisions", decisions),
            patch(
                "nllint_gateway.agentic.OpenRouterModel",
                return_value=FunctionModel(model),
            ),
        ):
            moved = self.submit(
                client,
                key,
                {
                    **data,
                    "path": "reordered.py",
                    "source": "different",
                    "rules": [
                        {"id": "extreme", "path": "rules/extreme.md", "text": "extreme"}
                    ],
                },
            )
            result = self.wait(client, key, moved)[0]
            automatic = self.json(client.get(f"/v1/runs/{result.run_id}", headers=key))[
                "automatic_review"
            ]
            self.assertEqual(
                self.wait_for_request(client, key, automatic["request_id"])[
                    "labeler_id"
                ],
                fallback,
            )
        reordered["triggers"] = []
        cleared = self.json(
            client.put("/api/agent-triggers", headers=UI, json=reordered)
        )
        self.assertEqual(cleared["triggers"], [])
        self.assertEqual(mcp_tool("list_agent_triggers", {}), cleared)

    def check_accelerated_annotation(self, client, key, labeler_id, mcp_tool):
        project = "accelerated-fixture"
        confidence = {"low.py": 0.2, "mid.py": 0.55, "high.py": 0.6, "outside.py": 0.9}

        async def decisions(_, batch, state, instructions, route, *, trace, audit=None):
            return {
                key: Decision(
                    trace.file in ("mid.py", "high.py"),
                    confidence[trace.file],
                    route.model,
                )
                for key in instructions
            }

        async def candidates(_, batch, candidate, route, *, trace, audit=None):
            return [LineRange(start=2, end=2)], route.model

        traces = {}
        with (
            patch.object(Providers, "decisions", decisions),
            patch.object(Providers, "candidates", candidates),
        ):
            for index, path in enumerate(confidence):
                trace_id = self.submit(
                    client,
                    key,
                    {
                        "project": project,
                        "path": path,
                        "source": f"x = {index}\ny = 1\nz = 2\n",
                        "rules": [
                            {
                                "id": "review",
                                "path": "review.md",
                                "text": "Review this file.",
                            }
                        ],
                    },
                )
                self.wait(client, key, trace_id)
                traces[path] = self.json(
                    client.get("/api/traces", params={"trace_id": trace_id})
                )["traces"][0]["cells"][0]

        sample = {
            "labeler_id": labeler_id,
            "project": project,
            "limit": 2,
            "below_confidence": 0.65,
            "idempotency_key": "d85df769-c397-44df-af80-e435ee5864ef",
        }
        with patch(
            "nllint_gateway.agentic.OpenRouterModel",
            return_value=FunctionModel(
                lambda messages, info: ModelResponse(
                    parts=[
                        ToolCallPart(
                            info.output_tools[0].name,
                            {"ranges": [{"start": 1, "end": 1}]},
                        )
                    ]
                )
            ),
        ):
            request = mcp_tool(
                "sample_annotation_candidates",
                {"sample": sample},
            )
            self.assertEqual(
                request["run_ids"],
                [traces[path]["run_id"] for path in ("low.py", "mid.py")],
            )
            self.assertEqual(
                request["human_review_url"],
                f"http://127.0.0.1/accelerated-annotation?agentRequest={request['id']}",
            )
            batch = mcp_tool(
                "annotation_batch",
                {"request_id": request["id"], "wait_seconds": 10, "limit": 1},
            )
            self.assertTrue(batch["done"])
            self.assertEqual(
                batch["counts"],
                {"completed": 2, "pending": 0, "failed": 0, "cancelled": 0},
            )
            self.assertEqual(batch["human_review_url"], request["human_review_url"])
            self.assertEqual(len(batch["candidates"]), 1)
            self.assertTrue(batch["more"])
            compact = self.json(
                client.get(f"/api/agent-requests/{request['id']}?include_items=false")
            )
            self.assertEqual(compact["counts"], batch["counts"])
            self.assertEqual(compact["items"], [])
            self.assertEqual(
                batch,
                self.json(
                    client.get(
                        f"/v1/annotation-batches/{request['id']}?limit=1", headers=key
                    )
                ),
            )
            status = self.wait_for_request(
                client, key, request["id"], disagreements_only=True
            )
            self.assertEqual(
                [item["file_path"] for item in status["items"]], ["mid.py", "low.py"]
            )
            self.assertEqual(
                request,
                self.json(
                    client.post("/v1/annotation-batches", headers=key, json=sample), 202
                ),
            )
            self.assertEqual(
                client.post(
                    "/v1/annotation-batches",
                    headers=key,
                    json={**sample, "below_confidence": 0.95},
                ).status_code,
                409,
            )

        projects = self.json(client.get("/v1/projects", headers=key))
        self.assertEqual(projects, mcp_tool("list_projects", {})["result"])
        self.assertIn(project, [entry["name"] for entry in projects])
        built_in = next(
            labeler
            for labeler in mcp_tool("list_labelers", {})["result"]
            if labeler["built_in"]
        )
        empty = mcp_tool(
            "sample_annotation_candidates",
            {"sample": {"project": project, "path": "missing-test-file"}},
        )
        self.assertEqual((empty["total"], empty["labeler_id"]), (0, built_in["id"]))
        empty_batch = mcp_tool("annotation_batch", {"request_id": empty["id"]})
        self.assertTrue(empty_batch["done"])
        self.assertEqual(empty_batch["candidates"], [])

        query = {"project": project, "request_id": request["id"]}
        tool = "accelerated_annotation_candidates"
        result = mcp_tool(tool, {"query": {**query, "limit": 1}})
        self.assertTrue(result["more"])
        self.assertEqual(result["candidates"][0]["file_path"], "mid.py")
        self.assertEqual(result["candidates"][0]["start_line"], 1)
        candidate = result["candidates"][0]
        trajectory = mcp_tool(
            "read_agent_trajectory",
            {"trajectory_id": candidate["hosted_trajectory_id"]},
        )
        self.assertEqual(trajectory["run_id"], candidate["run_id"])
        self.assertEqual(trajectory["file_path"], "mid.py")

        self.assertEqual(
            [
                row["start_line"]
                for row in mcp_tool(tool, {"query": query})["candidates"]
            ],
            [1, 2, 1],
        )
        self.assertEqual(
            mcp_tool(tool, {"query": {**query, "limit": 1, "offset": 2}})["candidates"][
                0
            ]["file_path"],
            "low.py",
        )

        for path, line, decision in (
            ("low.py", 2, True),
            ("mid.py", 1, False),
            ("high.py", 2, False),
        ):
            mcp_tool(
                "annotate_range",
                {
                    "pair_id": traces[path]["pair_id"],
                    "start": line,
                    "end": line,
                    "decision": decision,
                    "require_unannotated": True,
                    "identity": {"reason": "Independent review of this test range."},
                },
            )
        self.json(
            client.put(
                f"/v1/pairs/{traces['low.py']['pair_id']}/range",
                headers={**key, "X-NLLint-Client": "cli"},
                json={
                    "start": 1,
                    "end": 1,
                    "decision": True,
                    "require_unannotated": True,
                    "labeler_identity": {
                        "type": "BOT",
                        "reason": "Independent review of this test range.",
                    },
                },
            )
        )
        remaining = mcp_tool(tool, {"query": query})["candidates"]
        self.assertEqual(
            [(row["file_path"], row["start_line"]) for row in remaining],
            [("mid.py", 2)],
        )

        human = {"project": project, "reviewer": "human"}
        path = "/accelerated-annotation/search"
        browser = self.json(client.post(f"/api{path}", headers=UI, json=human))
        self.assertEqual(
            browser, self.json(client.post(f"/v1{path}", headers=key, json=human))
        )
        handoff = mcp_tool(tool, {"query": human})
        self.assertEqual(
            handoff["human_review_url"],
            f"http://127.0.0.1/accelerated-annotation?project={project}",
        )
        self.assertEqual(browser, handoff)
        self.assertEqual(
            [
                (row["file_path"], row["disagreement"], row["start_line"])
                for row in browser["candidates"]
            ],
            [
                ("low.py", "both", 1),
                ("high.py", "agent-only", 2),
                ("low.py", "agent-only", 2),
                ("mid.py", "hosted-only", 1),
                ("mid.py", "hosted-only", 2),
            ],
        )
        self.assertEqual(
            [
                row["file_path"]
                for row in mcp_tool(
                    tool,
                    {
                        "query": {
                            **human,
                            "sort": "confidence-desc",
                            "agent_labeler_id": labeler_id,
                        }
                    },
                )["candidates"]
            ],
            ["mid.py", "mid.py", "low.py", "low.py"],
        )
        pair_id = traces["low.py"]["pair_id"]
        read = mcp_tool("read_run", {"run_id": traces["low.py"]["run_id"]})
        checked = next(row for row in read["ranges"] if row["start"] == row["end"] == 1)
        self.assertEqual(checked["labeler_identity"]["origin"], "cli")
        self.assertEqual(
            checked["labeler_identity"]["reason"],
            "Independent review of this test range.",
        )
        overwrite = {
            "start": 1,
            "end": 1,
            "decision": False,
            "require_unannotated": True,
        }
        self.assertEqual(
            client.put(
                f"/v1/pairs/{pair_id}/range", headers=key, json=overwrite
            ).status_code,
            409,
        )
        annotation = f"/api/pairs/{pair_id}/range"
        body = {
            "start": 1,
            "end": 1,
            "decision": False,
            "expected_agent_decision": True,
        }
        self.json(client.put(annotation, headers=UI, json=body))
        self.assertEqual(client.put(annotation, headers=UI, json=body).status_code, 409)
        self.assertEqual(
            mcp_tool(tool, {"query": {**human, "disagreement": "both"}})["candidates"],
            [],
        )

        mid = traces["mid.py"]
        hosted_only = next(
            row
            for row in browser["candidates"]
            if row["run_id"] == mid["run_id"] and row["start_line"] == 2
        )
        self.assertIsNone(hosted_only["agent_decision"])
        self.assertTrue(hosted_only["pipeline_decision"])
        self.assertFalse(hosted_only["hosted_decision"])
        hosted_annotation = f"/api/pairs/{mid['pair_id']}/range"
        body = {"start": 2, "end": 2, "decision": False, "require_unannotated": True}
        self.json(client.put(hosted_annotation, headers=UI, json=body))
        self.assertEqual(
            client.put(hosted_annotation, headers=UI, json=body).status_code, 409
        )
        self.assertEqual(mcp_tool(tool, {"query": query})["candidates"], [])

        high = traces["high.py"]
        mcp_tool(
            "annotate_file",
            {
                "pair_id": high["pair_id"],
                "run_id": high["run_id"],
                "decision": False,
            },
        )
        rows = mcp_tool(tool, {"query": human})["candidates"]
        self.assertTrue(all(row["start_line"] is not None for row in rows))
        self.assertEqual(
            [
                (row["start_line"], row["pipeline_decision"], row["agent_decision"])
                for row in rows
                if row["pair_id"] == high["pair_id"]
            ],
            [(2, True, False)],
        )

        self.check_hosted_evaluation(client, key, labeler_id, traces, mcp_tool)

    def check_hosted_evaluation(self, client, key, labeler_id, traces, mcp_tool):
        run_ids = [traces[path]["run_id"] for path in ("low.py", "mid.py", "high.py")]
        dataset = mcp_tool(
            "create_eval_set",
            {
                "dataset": {
                    "name": "Hosted reviewer fixture",
                    "annotation_source": "best",
                    "examples": [{"run_id": run_id} for run_id in run_ids],
                }
            },
        )
        export = client.get(f"/v1/eval-sets/{dataset['id']}/export", headers=key)
        records = {
            row["run_id"]: row["reference"]
            for row in map(json.loads, export.text.splitlines())
        }
        low = records[run_ids[0]]["judged_ranges"]
        self.assertEqual(
            [(span["decision"], span["labeler_identity"]["type"]) for span in low],
            [(False, "HUMAN"), (True, "BOT")],
        )

        def model(messages, info):
            results = {
                part.tool_name: part.content
                for message in messages
                for part in message.parts
                if isinstance(part, ToolReturnPart)
            }
            if "search_code" not in results:
                call = ToolCallPart(
                    "search_code",
                    {"query": {"terms": ["y = 1", "x = 1"], "path": "mid.py"}},
                )
            elif "read_file" not in results:
                matches = results["search_code"]
                assert isinstance(matches, list)
                (match,) = matches
                assert isinstance(match, dict)
                self.assertEqual((match["path"], match["match_line"]), ("mid.py", 2))
                call = ToolCallPart(
                    "read_file", {"trace_id": match["trace_id"], "start_line": 2}
                )
            else:
                page = results["read_file"]
                assert isinstance(page, dict)
                self.assertEqual(page["source"], "y = 1\nz = 2")
                call = ToolCallPart(
                    info.output_tools[0].name, {"ranges": [{"start": 1, "end": 1}]}
                )
            return ModelResponse(parts=[call])

        with patch(
            "nllint_gateway.agentic.OpenRouterModel", return_value=FunctionModel(model)
        ):
            batch = mcp_tool(
                "run_hosted_eval",
                {
                    "set_id": dataset["id"],
                    "config": {"labeler_id": labeler_id},
                },
            )
            self.wait_for_request(client, key, batch["id"])
        result = mcp_tool("hosted_eval_report", {"request_id": batch["id"]})
        self.assertEqual(
            result,
            self.json(client.get(f"/v1/hosted-evaluations/{batch['id']}", headers=key)),
        )
        self.assertTrue(result["done"])
        self.assertEqual(result["counts"], {"completed": 3})
        self.assertEqual(result["usage"]["tool_calls"], 6)
        self.assertEqual(result["hosted"]["files"], {"tp": 1, "fp": 1})
        self.assertEqual(result["hosted"]["judged_ranges"], {"fp": 3, "fn": 1, "tn": 2})
        self.assertEqual(result["pipeline"]["files"], {"fn": 1, "fp": 1})
        high = mcp_tool("read_run", {"run_id": run_ids[-1]})
        self.assertEqual(high["agentic_labels"], [])

    def check_human_alignment(self, client, key, labeler_id, rule, mcp_tool):
        project = "alignment-fixture"
        counts = dict.fromkeys(("train", "validation", "test"), 0)
        trace_ids: list[str] = []
        for number in range(200):
            source = f"example = {number}\n"
            first_byte = blake3(source.encode()).digest()[0]
            split = (
                "train"
                if first_byte < 154
                else "validation"
                if first_byte < 205
                else "test"
            )
            if counts[split] == 10:
                continue
            counts[split] += 1
            trace_ids.append(
                self.submit(
                    client,
                    key,
                    {
                        "project": project,
                        "path": f"{number}.py",
                        "source": source,
                        "rules": [rule],
                    },
                )
            )
            if len(trace_ids) == 30:
                break
        self.assertEqual(len(trace_ids), 30)
        for trace_id in trace_ids:
            (lint_result,) = self.wait(client, key, trace_id)
            self.json(
                client.put(
                    f"/api/pairs/{lint_result.pair_id}/file",
                    headers=UI,
                    json={"decision": False},
                )
            )
        test_traces = self.json(
            client.get("/api/traces", params={"project": project, "split": "test"})
        )
        self.assertEqual(len(test_traces["traces"]), 10)
        self.assertTrue(
            all(trace["cells"][0]["split"] == "test" for trace in test_traces["traces"])
        )
        body = {"project": project, "labeler_id": labeler_id}
        alignment = self.json(
            client.post("/v1/evals/alignment", headers=key, json=body)
        )
        self.assertTrue(alignment["ready"])
        self.assertEqual(alignment["counts"], counts)
        self.assertEqual(alignment["scores"]["pipeline_file"]["accuracy"], 1)
        self.assertEqual(alignment["scores"]["pipeline_file"]["compared"], 10)
        self.assertEqual(alignment["scores"]["hosted"]["compared"], 0)
        with patch(
            "nllint_gateway.reviewer_prompt_optimization.optimize_reviewer_prompt",
            new_callable=AsyncMock,
        ) as optimize:
            optimize.return_value = ReviewerPromptResult(
                instructions="candidate",
                baseline_instructions="",
                validation_baseline=0,
                validation_candidate=1,
                validation_count=10,
                test_baseline=0,
                test_candidate=1,
                test_count=10,
                model="mock",
                reflection_model="mock",
            )
            request = self.json(
                client.post(
                    "/v1/reviewer-prompt-optimizations", headers=key, json=body
                ),
                202,
            )
            status = self.wait_for_request(client, key, request["id"])
            self.assertEqual(status["items"][0]["result"]["instructions"], "candidate")
            call = optimize.await_args
            assert call is not None
            examples = call.args[0].examples.model_dump()
            self.assertEqual(
                {split: len(items) for split, items in examples.items()}, counts
            )

    def wait_for_request(self, client, key, request_id, *, disagreements_only=False):
        deadline = monotonic() + 5
        while True:
            status = self.json(
                client.get(
                    f"/v1/agent-requests/{request_id}",
                    headers=key,
                    params={"disagreements_only": disagreements_only},
                )
            )
            if status["done"]:
                return status
            self.assertLess(monotonic(), deadline)
            sleep(0.05)

    def login(self, client, user, destination="/?traceId=example"):
        client.cookies.clear()
        start = client.get(
            "/api/session/github/start",
            params={"next": destination},
            follow_redirects=False,
        )
        params = parse_qs(urlsplit(start.headers["location"]).query)
        self.assertEqual(params["code_challenge_method"], ["S256"])
        self.assertEqual(
            client.get(
                "/api/session/github/callback?code=mock&state=wrong"
            ).status_code,
            401,
        )
        provider = AsyncMock()
        provider.__aenter__.return_value = provider
        provider.post.return_value = httpx.Response(
            200,
            request=httpx.Request("POST", "https://github.com"),
            json={"access_token": "test"},
        )
        provider.get.return_value = httpx.Response(
            200,
            request=httpx.Request("GET", "https://api.github.com"),
            json={"id": user},
        )
        with patch("nllint_gateway.auth.httpx.AsyncClient", return_value=provider):
            done = client.get(
                "/api/session/github/callback",
                params={"code": "mock", "state": params["state"][0]},
                follow_redirects=False,
            )
        self.assertEqual(done.headers["location"], destination)
        self.assertEqual(self.json(client.get("/api/session"))["user_id"], str(user))

    async def assert_rls(self, user, other, project_id):
        # A runtime transaction without a tenant sees no tenant rows.
        from nllint_gateway.db import Database
        from nllint_gateway.settings import Settings

        db = await Database.open(Settings.from_env())
        try:
            async with db.tenant(user, readonly=True) as conn:
                select_projects: sql = """SELECT id FROM projects WHERE id=$1"""
                self.assertEqual(
                    await conn.fetchval(select_projects, project_id),
                    project_id,
                )
            async with db.tenant(other, readonly=True) as conn:
                self.assertIsNone(await conn.fetchval(select_projects, project_id))
            with self.assertRaises(asyncpg.InsufficientPrivilegeError):
                async with db.tenant(other) as conn:
                    insert_projects: sql = """
                        INSERT INTO projects(user_id,name) VALUES ($1,'wrong owner')
                    """
                    await conn.execute(
                        insert_projects,
                        user,
                    )
            async with db._control() as conn:
                count_projects: sql = """SELECT count(*) FROM projects"""
                self.assertEqual(await conn.fetchval(count_projects), 0)
                query: sql = """SELECT current_user"""
                self.assertEqual(await conn.fetchval(query), "nllint_runtime")
        finally:
            await db.close()

    def key(self, client):
        secret = self.json(
            client.post("/api/keys", json={"name": "Client"}, headers=UI), 201
        )["secret"]
        return {"Authorization": f"Bearer {secret}"}

    def submit(self, client, key, data):
        response = client.post("/v1/lint", headers=key, json=data)
        self.assertIn(response.status_code, (200, 202), response.text)
        return response.json()["id"]

    def wait(
        self, client: TestClient, key: dict[str, str], trace_id: str
    ) -> list[RuleResult]:
        end = monotonic() + 15
        while monotonic() < end:
            response = client.get(f"/v1/lint/{trace_id}", headers=key)
            if response.status_code == 200:
                return ReadyLintResult.model_validate_json(response.content).results
            self.assertEqual(response.status_code, 202, response.text)
            sleep(0.05)
        raise AssertionError(f"gateway job {trace_id} did not finish")

    def json(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json()
