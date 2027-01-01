"""Tools for reviewing traces, running labelers, and evaluating rules over MCP."""

import asyncio
from typing import Annotated, Any

from fastapi import HTTPException, Request
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.session import ServerSession
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field

from . import (
    agent_queue,
    agent_trajectory,
    agent_triggers,
    agentic,
    alignment,
    annotation_workflow,
    evaluation,
    review,
    reviewer_eval,
    reviewer_prompt_optimization,
)
from .auth import Principal
from .contracts import BotIdentity, FileAnnotation, LineRange, RangeAnnotation
from .range_review import RangeVerdict
from .trace_search import AcceleratedSearch, EvalSplit, TraceSearch

McpContext = Context[ServerSession, object, Request]


def make_mcp(services: review.ReviewServices):
    mcp = FastMCP(
        "NLLint",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
        instructions=(
            "For current workspace findings, run the local nllint CLI first and use its "
            "pair_id, annotation range, and run_id with read_issue and annotate_range. "
            "For several spans on one pair use read_issues and annotate_ranges. "
            "Inspect local callers or tests when they determine the verdict. For historical or "
            "missed findings, search_traces then read_run using a matching run ID. For active "
            "sampling, use sample_annotation_candidates, then annotation_batch and "
            "accelerated_annotation_candidates. See the NLLint skill for the full workflow."
        ),
    )

    def principal(ctx: McpContext) -> Principal:
        original = ctx.request_context.request
        actor = (
            getattr(original.state, "principal", None) if original is not None else None
        )
        if not isinstance(actor, Principal) or actor.key_id is None:
            raise HTTPException(401, "Valid gateway API key required")
        return actor

    @mcp.tool()
    async def list_projects(ctx: McpContext) -> list[dict[str, Any]]:
        """List your projects. Use their names as the project filter in trace and annotation tools."""
        return await review.list_projects(principal(ctx), services)

    @mcp.tool()
    async def search_traces(query: TraceSearch, ctx: McpContext) -> dict[str, Any]:
        """Find lint traces. Read matching_run_ids for the rules that matched and cells for context.

        Set summary_only to skip snippets and ranges. Advance offset by limit if more is true.
        """
        return await review.find_traces(query, principal(ctx), services)

    @mcp.tool()
    async def accelerated_annotation_candidates(
        query: AcceleratedSearch, ctx: McpContext
    ) -> dict[str, Any]:
        """Find ranges where the hosted reviewer disagrees with the pipeline, highest file-check confidence first.

        Pass the ID from sample_annotation_candidates to focus on one batch, or search
        completed results by project and labeler. For progress and a human handoff, use annotation_batch.
        Use read_agent_trajectory with hosted_trajectory_id for the reviewer’s lookups.
        Use read_run for the saved source, rule, and bounds. Investigate relevant code in your
        checkout, including callers and history when they clarify the rule. Use reviewer="human" to preview
        the human disagreement queue. Share human_review_url to open the batch or project queue.
        """
        return await review.find_accelerated(query, principal(ctx), services)

    @mcp.tool()
    async def sample_annotation_candidates(
        sample: annotation_workflow.AnnotationSample, ctx: McpContext
    ) -> dict[str, Any]:
        """Queue the lowest-confidence completed runs in a project for a hosted second opinion.

        Defaults to up to eight runs and the built-in labeler. Skips runs already
        reviewed or pending for that labeler configuration. Returns immediately with
        an ID for annotation_batch. Reuse the same idempotency_key UUID on retry.
        """
        return await annotation_workflow.sample_candidates(
            sample, principal(ctx), services
        )

    @mcp.tool()
    async def annotation_batch(
        request_id: int,
        ctx: McpContext,
        wait_seconds: annotation_workflow.WaitSeconds = 0,
        limit: annotation_workflow.CandidateLimit = 8,
    ) -> dict[str, Any]:
        """Check a batch's counts and preview disputed ranges ready for human review.

        Optionally wait up to 20 seconds for completion. If done is false, call again
        with the same request ID. Share human_review_url for the full batch queue.
        Use agent_annotation_request for per-run errors or full hosted verdicts.
        """
        return await annotation_workflow.batch_status(
            request_id, principal(ctx), services, wait_seconds=wait_seconds, limit=limit
        )

    @mcp.tool()
    async def read_agent_trajectory(
        trajectory_id: agent_trajectory.TrajectoryId, ctx: McpContext
    ) -> dict[str, Any]:
        """Read the ordered search and file-read calls and results for a hosted review.

        Use hosted_trajectory_id from accelerated_annotation_candidates or trajectory_id
        from a hosted label's identity. The stored excerpts are the context the reviewer saw.
        """
        return await agent_trajectory.read_trajectory(
            trajectory_id, principal(ctx), services
        )

    @mcp.tool()
    async def read_source(trace_id: str, ctx: McpContext) -> dict[str, Any]:
        """Read the source snapshot for a trace, including related files found by search_traces."""
        return await review.read_source(trace_id, principal(ctx), services)

    @mcp.tool()
    async def read_run(run_id: int, ctx: McpContext) -> dict[str, Any]:
        """Read saved source, rule text, pipeline decisions, agent results, and current annotations.

        Use the saved revision for the annotation target. Inspect surrounding code, callers,
        tests, and history in your checkout when they bear on the verdict.
        """
        return await review.read_run(run_id, principal(ctx), services)

    @mcp.tool()
    async def read_issue(
        pair_id: int, span: LineRange, ctx: McpContext, run_id: int | None = None
    ) -> dict[str, Any]:
        """Inspect a current diagnostic using its CLI pair, annotation range, and optional run ID.

        Returns a numbered source excerpt with the exact rule, decisions and current annotations.
        Use read_run with the returned ID if you need the entire saved file.
        """
        return await review.read_issue(
            pair_id, span, principal(ctx), services, run_id=run_id
        )

    @mcp.tool()
    async def read_issues(
        pair_id: int,
        spans: Annotated[list[LineRange], Field(min_length=1, max_length=20)],
        ctx: McpContext,
        run_id: int | None = None,
    ) -> dict[str, Any]:
        """Inspect up to 20 CLI annotation ranges for one pair in a single snapshot.

        Pass spans as [{start, end}, ...] with inclusive one-based lines. Issues follow input
        order. Rule and overlapping ranges are shared. Match annotations by exact start and end.
        Use read_run for the full source when an excerpt is truncated.
        """
        return await review.run_evidence(
            principal(ctx), services, pair_id=pair_id, run_id=run_id, spans=spans
        )

    @mcp.tool()
    async def annotate_ranges(
        pair_id: int,
        run_id: int,
        verdicts: Annotated[list[RangeVerdict], Field(min_length=1, max_length=20)],
        ctx: McpContext,
        identity: BotIdentity | None = None,
    ) -> dict[str, Any]:
        """Save first reviews for one pair and run atomically. Supply start, end, decision and reason per range.

        True confirms, false rejects. Any existing annotation, duplicate span or invalid target
        cancels the entire batch. Refresh with read_issues on conflict. Use annotate_range for edits.
        """
        await review.save_first_reviews(
            pair_id,
            [v.annotation(identity) for v in verdicts],
            principal(ctx),
            services,
            run_id=run_id,
        )
        return {
            "pair_id": pair_id,
            "run_id": run_id,
            "saved": [v.model_dump() for v in verdicts],
        }

    @mcp.tool()
    async def annotate_file(
        pair_id: int,
        decision: bool | None,
        ctx: McpContext,
        run_id: int | None = None,
        identity: BotIdentity | None = None,
    ) -> dict[str, bool | None]:
        """Annotate a file and rule using pair_id from read_run.

        True confirms a violation, false suppresses findings for the pair, and null clears
        the annotation. Pass the reviewed run_id when available. Human and unattributed annotations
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
        ctx: McpContext,
        identity: BotIdentity | None = None,
        require_unannotated: bool = False,
    ) -> dict[str, bool | None]:
        """Annotate one range using pair_id and inclusive, one-based start and end lines.

        True confirms a violation, false rejects the range, and null clears the annotation.
        Use require_unannotated for a first pass over shared candidates, and put
        the reason for your verdict in identity.reason. Human and unattributed annotations
        are protected from replacement.
        """
        return await review.write_range_annotation(
            pair_id,
            RangeAnnotation(
                start=start,
                end=end,
                decision=decision,
                require_unannotated=require_unannotated,
                labeler_type="BOT",
                labeler_identity=identity,
            ),
            principal(ctx),
            services,
        )

    @mcp.tool()
    async def annotation_history(
        pair_id: int,
        ctx: McpContext,
        limit: Annotated[int, Field(ge=1, le=100)] = 30,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        """List past file and range annotation edits with attribution. A null decision marks a cleared annotation."""
        return await review.annotation_history(
            pair_id, principal(ctx), services, limit, offset
        )

    @mcp.tool()
    async def list_labelers(ctx: McpContext) -> list[dict[str, Any]]:
        """List saved agent labelers and their IDs for use in searches, labeling, and evaluation sets."""
        return await agentic.list_labelers(principal(ctx), services)

    @mcp.tool()
    async def list_agent_triggers(ctx: McpContext) -> agent_triggers.TriggerPlan:
        """Read the saved trigger plan and revision, lowest confidence threshold first. Use list_labelers for agent IDs."""
        return await agent_triggers.get_plan(principal(ctx), services)

    @mcp.tool()
    async def search_trigger_rules(
        ctx: McpContext, search: Annotated[str, Field(max_length=200)] = ""
    ) -> list[str]:
        """Find rule paths for automatic triggers by substring. Returns up to 100 paths."""
        return await agent_triggers.find_rule_paths(principal(ctx), services, search)

    @mcp.tool()
    async def configure_agent_triggers(
        plan: agent_triggers.TriggerPlan, ctx: McpContext
    ) -> agent_triggers.TriggerPlan:
        """Save the complete trigger list with its current revision. Add, edit, or remove entries.
        Use labeler_id from list_labelers and exact paths from search_trigger_rules. The lowest
        matching threshold wins. Omit a trigger to delete it. A stale revision requires a fresh read."""
        return await agent_triggers.replace_plan(plan, principal(ctx), services)

    @mcp.tool()
    async def configure_labeler(
        config: agentic.Labeler, ctx: McpContext
    ) -> dict[str, Any]:
        """Create or update an agent labeler by name. Set its OpenRouter model, context lookup limit, and extra instructions."""
        return await agentic.configure_labeler(config, principal(ctx), services)

    @mcp.tool()
    async def label_run(
        run_id: int, labeler_id: int, ctx: McpContext
    ) -> dict[str, Any]:
        """Run a saved agent labeler on one run. Saves its verdict and ranges as a separate result for review."""
        result = await agentic.run_labeler(run_id, labeler_id, principal(ctx), services)
        return {**result, "run_id": run_id}

    @mcp.tool()
    async def label_runs(
        run_ids: Annotated[list[int], Field(min_length=1, max_length=6)],
        labeler_id: int,
        ctx: McpContext,
    ) -> dict[str, Any]:
        """Run a saved agent labeler on up to six runs. Returns each result or error and saves completed results."""
        actor = principal(ctx)
        slots = asyncio.Semaphore(3)

        async def label(run_id: int) -> dict[str, Any]:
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
        request: agent_queue.AgentRequest, ctx: McpContext
    ) -> dict[str, Any]:
        """Queue explicit run IDs or sample unique completed runs by lowest pipeline file confidence.

        For sampling, set sample.limit to the number of runs and below_confidence to the
        exclusive cutoff. Sample scope and issue filters match search_traces. Already
        labeled or queued runs for this labeler are skipped. Supply an idempotency_key UUID
        and reuse it with the same request after a timeout. Poll using the returned ID.
        """
        return dict(await agent_queue.create_request(request, principal(ctx), services))

    @mcp.tool()
    async def agent_annotation_request(
        request_id: int, ctx: McpContext, disagreements_only: bool = False
    ) -> dict[str, Any]:
        """Poll a hosted request. Optionally return only completed items that disagree with the pipeline."""
        status = await agent_queue.get_request(
            request_id, principal(ctx), services, disagreements_only=disagreements_only
        )
        return status.model_dump()

    @mcp.tool()
    async def cancel_agent_annotation_request(
        request_id: int, ctx: McpContext
    ) -> dict[str, Any]:
        """Cancel pending items, letting work already in progress finish."""
        status = await agent_queue.get_request(
            request_id, principal(ctx), services, cancel=True
        )
        return status.model_dump()

    @mcp.tool()
    async def annotation_alignment(
        query: alignment.Alignment, ctx: McpContext, measure: bool = True
    ) -> dict[str, Any]:
        """Compare stored pipeline, hosted, and MCP/CLI verdicts with human labels on a stable split."""
        return await alignment.score_alignment(
            query, principal(ctx), services, measure=measure
        )

    @mcp.tool()
    async def optimize_reviewer_prompt(
        options: reviewer_prompt_optimization.ReviewerPromptOptimization,
        ctx: McpContext,
    ) -> dict[str, Any]:
        """Queue revision of a hosted reviewer's prompt instructions and score them on held-out human labels."""
        return dict(
            await reviewer_prompt_optimization.queue_reviewer_prompt_optimization(
                options, principal(ctx), services
            )
        )

    @mcp.tool()
    async def list_eval_sets(ctx: McpContext) -> list[dict[str, Any]]:
        """List saved evaluation sets, their IDs, and their example counts."""
        return await evaluation.list_sets(principal(ctx), services)

    @mcp.tool()
    async def list_eval_examples(
        set_id: int,
        ctx: McpContext,
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict[str, Any]:
        """List dataset members with trace, rule, and run IDs and any frozen expected answers. Omits source text."""
        return await evaluation.get_examples(
            set_id, principal(ctx), services, offset, limit
        )

    @mcp.tool()
    async def create_eval_set(
        dataset: evaluation.NewEvalSet, ctx: McpContext
    ) -> dict[str, Any]:
        """Save selected runs as a dataset with or without annotations.

        Pass trace_id alongside run_id to retain the exact trace for a reused run.
        To freeze expected answers for one rule revision, explicitly set annotation_source
        to "human" or "mcp". Use the current label or a matching past annotation_event_id.
        Use "best" to freeze current human and MCP file and range judgments for hosted evaluation.
        Returns a set ID and a REST path for downloading its JSONL.
        """
        result = await evaluation.create_set(dataset, principal(ctx), services)
        return {
            **result.model_dump(),
            "export_path": f"/v1/eval-sets/{result.id}/export",
        }

    @mcp.tool()
    async def score_eval_set(
        set_id: int, query: evaluation.Evaluation, ctx: McpContext
    ) -> dict[str, Any]:
        """Score a rule revision on the same source using frozen answers or current annotations.

        Set annotation_source to "human" (default) or "mcp" for a dataset without frozen answers.
        Unlabeled members are reported separately. Rerun lint on the set's files first. Scores use raw pipeline ranges that meet the
        threshold. Pass examples='none' for counts and metrics without the example rows.
        """
        return await evaluation.score_set(set_id, query, principal(ctx), services)

    @mcp.tool()
    async def run_hosted_eval(
        set_id: int, ctx: McpContext, config: reviewer_eval.ReviewerEval | None = None
    ) -> dict[str, Any]:
        """Queue a hosted reviewer experiment against a frozen dataset without writing annotations.

        Runs the installed reviewer. Compare Git revisions using the same frozen dataset,
        split, model, and labeler settings on each build.
        Poll hosted_eval_report using the returned request ID.
        """
        return dict(
            await reviewer_eval.start_eval(set_id, config, principal(ctx), services)
        )

    @mcp.tool()
    async def hosted_eval_report(
        request_id: int, ctx: McpContext, split: EvalSplit | None = None
    ) -> dict[str, Any]:
        """Read a hosted eval's progress, file and exact judged-range scores, and usage.

        Unjudged predictions are counted separately. An optional split filters the report.
        Pipeline scores use the same completed examples as the hosted reviewer.
        """
        return await reviewer_eval.eval_report(
            request_id, principal(ctx), services, split
        )

    return mcp
