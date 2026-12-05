"""Tools for reviewing traces, running labelers, and evaluating rules over MCP."""

import asyncio
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import HTTPException
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field

from . import (
    agent_queue,
    agentic,
    alignment,
    evaluation,
    review,
    reviewer_prompt_optimization,
)
from .auth import Principal
from .contracts import BotIdentity, FileAnnotation, RangeAnnotation
from .trace_search import AcceleratedSearch, TraceSearch


def make_mcp(services: review.ReviewServices):
    mcp = FastMCP(
        "NLLint",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
        instructions=(
            "A trace is a recorded lint request for one file. A run is one rule's result "
            "within a trace. Search by project and use matching_run_ids to find runs to inspect. "
            "Use the pair_id from read_run to annotate a file or range. Saved labeler results "
            "are second opinions. Explicit annotations can change CLI and editor diagnostics. "
            "For accelerated annotation, queue a low-confidence sample with request_agent_annotations, "
            "then use accelerated_annotation_candidates to find disagreements worth labeling. "
            "Save an evaluation set to score later rule revisions against fixed answers."
        ),
    )

    def principal(ctx: Context) -> Principal:
        original = ctx.request_context.request
        actor = (
            getattr(original.state, "principal", None) if original is not None else None
        )
        if not isinstance(actor, Principal) or actor.key_id is None:
            raise HTTPException(401, "Valid gateway API key required")
        return actor

    @mcp.tool()
    async def search_traces(query: TraceSearch, ctx: Context) -> dict[str, Any]:
        """Find lint traces. Read matching_run_ids for the rules that matched and cells for context.

        Set summary_only to skip snippets and ranges. Advance offset by limit if more is true.
        """
        return await review.find_traces(query, principal(ctx), services)

    @mcp.tool()
    async def accelerated_annotation_candidates(
        query: AcceleratedSearch, ctx: Context
    ) -> dict[str, Any]:
        """Find ranges where the hosted reviewer disagrees with the pipeline, highest file-check confidence first.

        Queue a low-confidence sample with request_agent_annotations, poll agent_annotation_request,
        then pass the request_id here or search across completed results by project and labeler.
        Use read_run on each run_id for source, rule and ranges before calling annotate_range
        with the pair_id and candidate bounds. Then use reviewer="human" with the project to preview
        the human disagreement queue. Share human_review_url to open that project's full queue.
        """
        result = await review.find_accelerated(query, principal(ctx), services)
        if query.reviewer == "human" and query.project:
            settings = services.settings
            origin = settings.nllint_dev_ui_url or settings.nllint_app_url
            scope = urlencode({"project": query.project})
            result["human_review_url"] = (
                f"{origin.rstrip('/')}/accelerated-annotation?{scope}"
            )
        return result

    @mcp.tool()
    async def read_source(trace_id: str, ctx: Context) -> dict[str, Any]:
        """Read the source snapshot for a trace, including related files found by search_traces."""
        return await review.read_source(trace_id, principal(ctx), services)

    @mcp.tool()
    async def read_run(run_id: int, ctx: Context) -> dict[str, Any]:
        """Read a run by run_id. Returns the source, rule text, pipeline decisions, agent results, and current annotations."""
        return await review.read_run(run_id, principal(ctx), services)

    @mcp.tool()
    async def annotate_file(
        pair_id: int,
        decision: bool | None,
        ctx: Context,
        run_id: int | None = None,
        identity: BotIdentity | None = None,
    ) -> dict[str, bool | None]:
        """Annotate a file and rule using pair_id from read_run.

        True confirms a violation, false suppresses findings for the pair, and null clears
        the annotation. Pass the reviewed run_id when available. Human and legacy annotations
        are protected from replacement.
        """
        return await review.write_file_annotation(
            pair_id,
            FileAnnotation(
                decision=decision,
                run_id=run_id,
                labeler_type="BOT",
                labeler_identity=identity,
            ),
            principal(ctx),
            services,
        )

    @mcp.tool()
    async def annotate_range(
        pair_id: int,
        start: int,
        end: int,
        decision: bool | None,
        ctx: Context,
        identity: BotIdentity | None = None,
    ) -> dict[str, bool | None]:
        """Annotate one range using pair_id and inclusive, one-based start and end lines.

        True confirms a violation, false rejects the range, and null clears the annotation.
        Human and legacy annotations are protected from replacement.
        """
        return await review.write_range_annotation(
            pair_id,
            RangeAnnotation(
                start=start,
                end=end,
                decision=decision,
                labeler_type="BOT",
                labeler_identity=identity,
            ),
            principal(ctx),
            services,
        )

    @mcp.tool()
    async def annotation_history(
        pair_id: int,
        ctx: Context,
        limit: Annotated[int, Field(ge=1, le=100)] = 30,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        """List past file and range annotation edits with attribution. A null decision marks a cleared annotation."""
        return await review.annotation_history(
            pair_id, principal(ctx), services, limit, offset
        )

    @mcp.tool()
    async def list_labelers(ctx: Context) -> list[dict[str, Any]]:
        """List saved agent labelers and their IDs for use in searches, labeling, and evaluation sets."""
        return await agentic.list_labelers(principal(ctx), services)

    @mcp.tool()
    async def configure_labeler(
        config: agentic.Labeler, ctx: Context
    ) -> dict[str, Any]:
        """Create or update an agent labeler by name. Set its OpenRouter model, context lookup limit, and extra instructions."""
        return await agentic.configure_labeler(config, principal(ctx), services)

    @mcp.tool()
    async def label_run(run_id: int, labeler_id: int, ctx: Context) -> dict[str, Any]:
        """Run a saved agent labeler on one run. Saves its verdict and ranges as a separate result for review."""
        result = await agentic.run_labeler(run_id, labeler_id, principal(ctx), services)
        return {**result, "run_id": run_id}

    @mcp.tool()
    async def label_runs(
        run_ids: Annotated[list[int], Field(min_length=1, max_length=6)],
        labeler_id: int,
        ctx: Context,
    ) -> dict[str, Any]:
        """Run a saved agent labeler on up to six runs. Returns each result or error and saves completed results."""
        actor = principal(ctx)
        slots = asyncio.Semaphore(3)

        async def label(run_id):
            async with slots:
                try:
                    result = await agentic.run_labeler(
                        run_id, labeler_id, actor, services
                    )
                    return {"run_id": run_id, **result}
                except HTTPException as error:
                    return {"run_id": run_id, "error": error.detail}

        return {
            "results": await asyncio.gather(
                *(label(run_id) for run_id in dict.fromkeys(run_ids))
            )
        }

    @mcp.tool()
    async def request_agent_annotations(
        request: agent_queue.AgentRequest, ctx: Context
    ) -> dict[str, Any]:
        """Queue explicit run IDs or sample unique completed runs by lowest pipeline file confidence.

        For sampling, set sample.limit to the number of runs and below_confidence to the
        exclusive cutoff. Sample scope and issue filters match search_traces. Already
        labeled or queued runs for this labeler are skipped. Supply an idempotency_key UUID
        and reuse it with the same request after a timeout. Poll using the returned ID.
        """
        return await agent_queue.create_request(request, principal(ctx), services)

    @mcp.tool()
    async def agent_annotation_request(
        request_id: int, ctx: Context, disagreements_only: bool = False
    ) -> dict[str, Any]:
        """Poll a hosted request. Optionally return only completed items that disagree with the pipeline."""
        return await agent_queue.get_request(
            request_id, principal(ctx), services, disagreements_only=disagreements_only
        )

    @mcp.tool()
    async def cancel_agent_annotation_request(
        request_id: int, ctx: Context
    ) -> dict[str, Any]:
        """Cancel pending items, letting work already in progress finish."""
        return await agent_queue.get_request(
            request_id, principal(ctx), services, cancel=True
        )

    @mcp.tool()
    async def annotation_alignment(
        query: alignment.Alignment, ctx: Context, measure: bool = True
    ) -> dict[str, Any]:
        """Compare stored pipeline, hosted, and MCP/CLI verdicts with human labels on a stable split."""
        return await alignment.score_alignment(
            query, principal(ctx), services, measure=measure
        )

    @mcp.tool()
    async def optimize_reviewer_prompt(
        options: reviewer_prompt_optimization.ReviewerPromptOptimization, ctx: Context
    ) -> dict[str, Any]:
        """Queue revision of a hosted reviewer's prompt instructions and score them on held-out human labels."""
        return await reviewer_prompt_optimization.queue_reviewer_prompt_optimization(
            options, principal(ctx), services
        )

    mcp.add_tool(
        optimize_reviewer_prompt,
        name="optimize_agent_labeler",
        description="Deprecated alias for optimize_reviewer_prompt.",
    )

    @mcp.tool()
    async def list_eval_sets(ctx: Context) -> list[dict[str, Any]]:
        """List saved evaluation sets, their IDs, and their example counts."""
        return await evaluation.list_sets(principal(ctx), services)

    @mcp.tool()
    async def list_eval_examples(
        set_id: int,
        ctx: Context,
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict[str, Any]:
        """List dataset members with trace, rule, and run IDs and any frozen expected answers. Omits source text."""
        return await evaluation.get_examples(
            set_id, principal(ctx), services, offset, limit
        )

    @mcp.tool()
    async def create_eval_set(
        dataset: evaluation.NewEvalSet, ctx: Context
    ) -> dict[str, Any]:
        """Save selected runs as a dataset with or without annotations.

        Pass trace_id alongside run_id to retain the exact trace for a reused run.
        To freeze expected answers for one rule revision, explicitly set annotation_source
        to "human" or "mcp". Use the current label or a matching past annotation_event_id.
        Returns a set ID and a REST path for downloading its JSONL.
        """
        result = await evaluation.create_set(dataset, principal(ctx), services)
        return {**result, "export_path": f"/v1/eval-sets/{result['id']}/export"}

    @mcp.tool()
    async def score_eval_set(
        set_id: int, query: evaluation.Evaluation, ctx: Context
    ) -> dict[str, Any]:
        """Score a rule revision on the same source using frozen answers or current annotations.

        Set annotation_source to "human" (default) or "mcp" for a dataset without frozen answers.
        Unlabeled members are reported separately. Rerun lint on the set's files first. Scores use raw pipeline ranges that meet the
        threshold. Pass examples='none' for counts and metrics without the example rows.
        """
        return await evaluation.score_set(set_id, query, principal(ctx), services)

    return mcp
