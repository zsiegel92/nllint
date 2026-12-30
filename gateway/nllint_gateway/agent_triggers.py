"""Ranked, tenant-scoped escalation policies for hosted review."""

from hashlib import sha256

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import TypeAdapter

from . import agent_queue, agentic
from .contracts import LineRange, Strict
from .db import Connection
from .services import Principal, ReviewServices, principal_for, services_for
from .sql_annotation_singleton import sql
from .trigger_policy import STORED_TRIGGERS, AgentTrigger, Trigger, ordered_triggers

router = APIRouter()


class TriggerPlan(Strict):
    revision: str
    triggers: list[AgentTrigger]


async def read_plan(conn: Connection, *, lock: bool = False) -> TriggerPlan:
    lock_clause: sql = """ FOR UPDATE"""
    plan_query: sql = f"""SELECT id,triggers::text FROM agentic_labelers WHERE deleted_at IS NULL
        ORDER BY id{lock_clause if lock else ""}"""
    rows = await conn.fetch(plan_query)
    triggers = ordered_triggers(rows)
    revision = sha256(TypeAdapter(list[AgentTrigger]).dump_json(triggers)).hexdigest()
    return TriggerPlan(revision=revision, triggers=triggers)


async def get_plan(actor: Principal, services: ReviewServices):
    async with services.db.tenant(actor.user_id, readonly=True) as conn:
        return await read_plan(conn)


@router.get("/agent-triggers")
async def get_triggers(request: Request):
    return await get_plan(principal_for(request), services_for(request.app))


async def replace_plan(plan: TriggerPlan, actor: Principal, services: ReviewServices):
    async with services.db.tenant(actor.user_id) as conn:
        pg_advisory_xact_lock_query: sql = """
            SELECT pg_advisory_xact_lock(hashtextextended($1, 160310))
        """
        _ = await conn.execute(
            pg_advisory_xact_lock_query,
            str(actor.user_id),
        )
        current = await read_plan(conn, lock=True)
        if current.revision != plan.revision:
            raise HTTPException(
                409, "Agent settings changed. Reload the trigger plan before saving."
            )
        by_agent: dict[int, list[Trigger]] = {}
        for i, trigger in enumerate(plan.triggers):
            if any(
                other.kind == trigger.kind
                and other.threshold == trigger.threshold
                and other.labeler_id != trigger.labeler_id
                and other.overlaps(trigger)
                for other in plan.triggers[:i]
            ):
                raise HTTPException(
                    422,
                    f"Choose different {trigger.kind} thresholds for agents with overlapping rule scopes.",
                )
            by_agent.setdefault(trigger.labeler_id, []).append(trigger)
        # Include agents whose last trigger was removed.
        for trigger in current.triggers:
            _ = by_agent.setdefault(trigger.labeler_id, [])
        for agent_id, policy in by_agent.items():
            updated_query: sql = """
                UPDATE agentic_labelers SET triggers=$2::jsonb WHERE id=$1 AND deleted_at IS NULL
            """
            updated = await conn.execute(
                updated_query,
                agent_id,
                STORED_TRIGGERS.dump_json(policy).decode(),
            )
            if updated == "UPDATE 0":
                raise HTTPException(422, f"Unknown hosted agent {agent_id}.")
        return await read_plan(conn)


@router.put("/agent-triggers")
async def put_triggers(body: TriggerPlan, request: Request):
    return await replace_plan(body, principal_for(request), services_for(request.app))


@router.get("/agent-triggers/rules")
async def rule_paths(request: Request, search: str = Query("", max_length=200)):
    return await find_rule_paths(
        principal_for(request), services_for(request.app), search
    )


async def find_rule_paths(
    actor: Principal, services: ReviewServices, search: str
) -> list[str]:
    async with services.db.tenant(actor.user_id, readonly=True) as conn:
        rows_query: sql = """SELECT DISTINCT rule_path FROM file_rules WHERE strpos(lower(rule_path),lower($1))>0
               ORDER BY rule_path LIMIT 100"""
        rows = await conn.fetch(
            rows_query,
            search.strip(),
        )
    return [row["rule_path"] for row in rows]


async def schedule_trigger(
    conn: Connection, run_id: int, *, awaiting_candidates: bool = False
):
    # advance() holds the run lock. A reopened run keeps its original automatic request.
    agents_query: sql = """SELECT id,triggers::text FROM agentic_labelers
           WHERE deleted_at IS NULL AND triggers <> '[]'::jsonb
           AND NOT EXISTS (SELECT 1 FROM agent_requests WHERE trigger_run_id=$1)
           ORDER BY id FOR SHARE"""
    agents = await conn.fetch(
        agents_query,
        run_id,
    )
    if not agents:
        return
    questions_query: sql = """SELECT r.user_id,f.key_id,f.rule_path,q.stage,q.confidence,q.start_line,q.end_line
           FROM runs r JOIN file_rules f ON f.id=r.pair_id JOIN questions q ON q.run_id=r.id
           WHERE r.id=$1 AND q.confidence IS NOT NULL ORDER BY q.start_line,q.end_line"""
    questions = await conn.fetch(
        questions_query,
        run_id,
    )
    if not questions:
        return
    run = questions[0]
    applicable = [
        t
        for t in ordered_triggers(agents)
        if t.threshold > 0 and t.applies(run["rule_path"])
    ]
    file_score = next(
        (q["confidence"] for q in questions if q["stage"] == "file"), None
    )
    file_agents = {
        t.labeler_id
        for t in applicable
        if t.kind == "file" and file_score is not None and file_score < t.threshold
    }
    instances = [q for q in questions if q["stage"] == "adjudication"]
    for trigger in applicable:
        if trigger.kind == "file" and (
            file_score is None or file_score >= trigger.threshold
        ):
            continue
        candidates = None
        if trigger.kind == "instance":
            if awaiting_candidates:
                # This trigger could still take precedence over later file triggers.
                return
            if not any(q["confidence"] < trigger.threshold for q in instances):
                continue
            if trigger.labeler_id not in file_agents:
                threshold = max(
                    t.threshold
                    for t in applicable
                    if t.kind == "instance" and t.labeler_id == trigger.labeler_id
                )
                candidates = [
                    LineRange(start=q["start_line"], end=q["end_line"])
                    for q in instances
                    if q["confidence"] < threshold
                ]
        labeler = await agentic.get_labeler(conn, trigger.labeler_id)
        _ = await agent_queue.enqueue(
            conn,
            labeler.model_copy(update={"harness_version": agentic.HARNESS_VERSION}),
            Principal(run["user_id"], "trigger", run["key_id"]),
            [run_id],
            trigger_run_id=run_id,
            trigger_candidates=candidates,
        )
        return
