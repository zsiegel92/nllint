from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from .contracts import LineRange, RangeServiceTier


class ProviderRequestModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class SourceFile(ProviderRequestModel):
    source: str


class FileDecisionState(ProviderRequestModel):
    project_instructions: str
    file: SourceFile


class CandidateSnippet(LineRange, ProviderRequestModel):
    snippet: str


class AdjudicationState(ProviderRequestModel):
    file: SourceFile
    rule: str
    project_instructions: str
    candidates: dict[str, CandidateSnippet]


class ViolationCriteria(ProviderRequestModel):
    yes: str = "The supplied code contains an instance of the stated violation."
    no: str = "The supplied code does not contain an instance of the stated violation."


class DecisionQuestion(ProviderRequestModel):
    type: Literal["choice"] = "choice"
    instructions: str
    criteria: ViolationCriteria = Field(default_factory=ViolationCriteria)


class DecisionRequest(ProviderRequestModel):
    model: str
    state: FileDecisionState | AdjudicationState
    questions: dict[str, DecisionQuestion]


class ChatMessage(ProviderRequestModel):
    role: Literal["system", "user"]
    content: str


class ChatProviderOptions(ProviderRequestModel):
    require_parameters: bool = True


class ChatJsonSchema(ProviderRequestModel):
    name: str
    strict: bool = True
    definition: dict[str, JsonValue] = Field(serialization_alias="schema")


class ChatResponseFormat(ProviderRequestModel):
    type: Literal["json_schema"] = "json_schema"
    json_schema: ChatJsonSchema


class RangeRequest(ProviderRequestModel):
    model: str
    messages: list[ChatMessage]
    provider: ChatProviderOptions = Field(default_factory=ChatProviderOptions)
    response_format: ChatResponseFormat
    service_tier: RangeServiceTier | None = None


class ProviderRequestOptions(ProviderRequestModel):
    model: str
    service_tier: RangeServiceTier | None = None
    provider: ChatProviderOptions | None = None
    response_format: ChatResponseFormat | None = None
