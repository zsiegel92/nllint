"""Ranked, tenant-scoped escalation policies for hosted review."""

from hashlib import sha256
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field, TypeAdapter

from . import agent_queue, agentic
from .contracts import LineRange, Strict
from .db import Connection
from .services import Principal, ReviewServices, principal_for, request_db, services_for

router = APIRouter()
RulePath = Annotated[str, Field(min_length=1)]


class Trigger(Strict):
    enabled: bool = False
    threshold: float = Field(default=0, ge=0, le=1, allow_inf_nan=False)
    all_except: bool = False
    rules: list[RulePath] = Field(default_factory=list[RulePath])

    def applies(self, path: str) -> bool:
        return self.enabled and ((path in self.rules) != self.all_except)

    def overlaps(self, other: "Trigger") -> bool:
        if self.all_except and other.all_except:
            return True
        included, second = (other, self) if self.all_except else (self, other)
        return any(second.applies(path) for path in included.rules)


class Triggers(Strict):
    file: Trigger = Field(default_factory=Trigger)
    instance: Trigger = Field(default_factory=Trigger)


class RankedAgent(Triggers):
    labeler_id: int = Field(ge=1)


class TriggerPlan(Strict):
    revision: str
    agents: list[RankedAgent]


async def read_plan(conn: Connection, *, lock: bool = False) -> TriggerPlan:
    rows = await conn.fetch(
        """SELECT id,triggers::text FROM agentic_labelers WHERE deleted_at IS NULL
           ORDER BY trigger_rank NULLS LAST,id"""
        + (" FOR UPDATE" if lock else "")
    )
    agents = [
        RankedAgent(
            labeler_id=row["id"],
            **Triggers.model_validate_json(row["triggers"]).model_dump(),
        )
        for row in rows
    ]
    revision = sha256(TypeAdapter(list[RankedAgent]).dump_json(agents)).hexdigest()
    return TriggerPlan(revision=revision, agents=agents)


async def get_plan(actor: Principal, services: ReviewServices):
    async with services.db.tenant(actor.user_id, readonly=True) as conn:
        return await read_plan(conn)


@router.get("/agent-triggers")
async def get_triggers(request: Request):
    return await get_plan(principal_for(request), services_for(request.app))


def validate_order(agents: list[RankedAgent]) -> None:
    for kind in ("file", "instance"):
        earlier: list[Trigger] = []
        for agent in agents:
            trigger = agent.file if kind == "file" else agent.instance
            if not trigger.enabled:
                continue
            if any(
                t.threshold >= trigger.threshold and t.overlaps(trigger)
                for t in earlier
            ):
                raise HTTPException(
                    422,
                    f"Higher-ranked agents need a lower {kind} threshold wherever enabled rule scopes overlap.",
                )
            earlier.append(trigger)


async def replace_plan(plan: TriggerPlan, actor: Principal, services: ReviewServices):
    async with services.db.tenant(actor.user_id) as conn:
        # Serialize reorders before taking row locks in the current rank order.
        _ = await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended($1, 160310))",
            str(actor.user_id),
        )
        current = await read_plan(conn, lock=True)
        if current.revision != plan.revision or sorted(
            a.labeler_id for a in current.agents
        ) != sorted(a.labeler_id for a in plan.agents):
            raise HTTPException(
                409, "Agent settings changed. Reload the trigger plan before saving."
            )
        validate_order(plan.agents)
        await conn.executemany(
            "UPDATE agentic_labelers SET trigger_rank=$2,triggers=$3::jsonb WHERE id=$1",
            [
                (a.labeler_id, i, a.model_dump_json(exclude={"labeler_id"}))
                for i, a in enumerate(plan.agents)
            ],
        )
        return await read_plan(conn)


@router.put("/agent-triggers")
async def put_triggers(body: TriggerPlan, request: Request):
    return await replace_plan(body, principal_for(request), services_for(request.app))


@router.get("/agent-triggers/rules")
async def rule_paths(request: Request, search: str = Query("", max_length=200)):
    async with request_db(request, readonly=True) as conn:
        rows = await conn.fetch(
            """SELECT DISTINCT rule_path FROM file_rules WHERE strpos(lower(rule_path),lower($1))>0
               ORDER BY rule_path LIMIT 100""",
            search.strip(),
        )
    return [row["rule_path"] for row in rows]


async def schedule_trigger(conn: Connection, run_id: int):
    # advance() holds the run lock. A reopened run keeps its original automatic request.
    agents = await conn.fetch(
        """SELECT id,triggers::text FROM agentic_labelers
           WHERE deleted_at IS NULL AND (triggers @> '{"file":{"enabled":true}}'
             OR triggers @> '{"instance":{"enabled":true}}')
           AND NOT EXISTS (SELECT 1 FROM agent_requests WHERE trigger_run_id=$1)
           ORDER BY trigger_rank NULLS LAST,id""",
        run_id,
    )
    if not agents:
        return
    questions = await conn.fetch(
        """SELECT r.user_id,f.key_id,f.rule_path,q.stage,q.confidence,q.start_line,q.end_line
           FROM runs r JOIN file_rules f ON f.id=r.pair_id JOIN questions q ON q.run_id=r.id
           WHERE r.id=$1 AND q.confidence IS NOT NULL ORDER BY q.start_line,q.end_line""",
        run_id,
    )
    if not questions:
        return
    run = questions[0]
    for row in agents:
        policy = Triggers.model_validate_json(row["triggers"])
        candidates = None
        if not (
            policy.file.applies(run["rule_path"])
            and any(
                q["stage"] == "file" and q["confidence"] < policy.file.threshold
                for q in questions
            )
        ):
            if not policy.instance.applies(run["rule_path"]):
                continue
            candidates = [
                LineRange(start=q["start_line"], end=q["end_line"])
                for q in questions
                if q["stage"] == "adjudication"
                and q["confidence"] < policy.instance.threshold
            ]
            if not candidates:
                continue
        labeler = await agentic.get_labeler(conn, row["id"])
        _ = await agent_queue.enqueue(
            conn,
            labeler.model_copy(update={"harness_version": agentic.HARNESS_VERSION}),
            Principal(run["user_id"], "trigger", run["key_id"]),
            [run_id],
            trigger_run_id=run_id,
            trigger_candidates=candidates,
        )
        return
