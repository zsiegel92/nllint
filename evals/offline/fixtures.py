import argparse
import os
from datetime import datetime
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, JsonValue, TypeAdapter, field_validator


class SavedRange(BaseModel):
    start: int
    end: int
    annotation: bool | None = None
    labeler_identity: dict[str, JsonValue] | None = None


class Trace(BaseModel):
    project: str
    key_id: int
    trace_id: str
    run_id: int
    trace_created_at: datetime
    file_path: str
    file_hash: str
    rule_id: str
    rule_path: str
    rule_hash: str
    prompt_hash: str
    source: str
    rule: str
    prompt: str
    file_label: bool | None = None
    labeler_identity: dict[str, JsonValue] | None = None
    ranges: list[SavedRange] = []

    @field_validator("trace_created_at", mode="before")
    @classmethod
    def postgres_timestamp(cls, value: object) -> object:
        return datetime.fromisoformat(value) if isinstance(value, str) else value

    @field_validator("ranges")
    @classmethod
    def annotated_ranges(cls, ranges: list[SavedRange]) -> list[SavedRange]:
        return [region for region in ranges if region.annotation is not None]


class Judgment(BaseModel):
    run_id: int
    split: Literal["development", "holdout", "human"]
    source: Literal["mcp", "human"]
    violates: bool
    ranges: list[tuple[int, int]]
    complete_ranges: bool
    reason: str


class GatewayCredentials(BaseModel):
    gateway_base_url: str | None = None
    gateway_api_key: str | None = None


def gateway_credentials() -> tuple[str, str]:
    home = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
    path = home / "nllint" / "config.json"
    saved = (
        GatewayCredentials.model_validate_json(path.read_bytes())
        if path.exists()
        else GatewayCredentials()
    )
    url = os.getenv("NLLINT_GATEWAY_BASE_URL") or saved.gateway_base_url
    key = os.getenv("NLLINT_GATEWAY_API_KEY") or saved.gateway_api_key
    if not url or not key:
        raise SystemExit(
            "Set NLLINT gateway credentials or run from a configured NLLint client."
        )
    return url.rstrip("/"), key


def pull(project: str, run_ids: set[int], key_id: int | None) -> list[Trace]:
    url, key = gateway_credentials()
    params = {"project": project}
    if key_id is not None:
        params["key_id"] = str(key_id)
    traces: list[Trace] = []
    with httpx.stream(
        "GET",
        f"{url}/v1/export/all",
        params=params,
        headers={"Authorization": f"Bearer {key}"},
        timeout=90,
    ) as response:
        _ = response.raise_for_status()
        for line in response.iter_lines():
            if line.strip():
                trace = Trace.model_validate_json(line)
                if not run_ids or trace.run_id in run_ids:
                    traces.append(trace)
    if not traces:
        raise SystemExit(f"No traces exported for {project}")
    missing = run_ids - {trace.run_id for trace in traces}
    if missing:
        raise SystemExit(f"Runs absent from {project}: {sorted(missing)}")
    return sorted(
        traces, key=lambda row: (row.trace_created_at, row.trace_id, row.run_id)
    )


def load_traces(directory: Path) -> list[Trace]:
    return [
        Trace.model_validate_json(line)
        for path in sorted(directory.glob("*.jsonl"))
        for line in path.read_text().splitlines()
        if line.strip()
    ]


def load_judgments(path: Path) -> list[Judgment]:
    return TypeAdapter(list[Judgment]).validate_json(path.read_bytes())


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Pull immutable trace inputs for offline evaluation."
    )
    _ = parser.add_argument("project")
    _ = parser.add_argument("output", type=Path)
    _ = parser.add_argument("--run", type=int, action="append", default=[])
    _ = parser.add_argument("--key-id", type=int)
    args = parser.parse_args()
    traces = pull(args.project, set(args.run), args.key_id)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x") as output:
        for trace in traces:
            _ = output.write(trace.model_dump_json() + "\n")
    print(f"Wrote {len(traces)} trace records to {args.output}")


if __name__ == "__main__":
    main()
