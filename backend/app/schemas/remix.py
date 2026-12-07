"""二创请求和响应中的公开字段。"""
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.services.remix.plan import Plan


class Mutation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: Annotated[str, StringConstraints(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")]


class Create(Mutation):
    product_id: int = Field(gt=0)
    file_id: int = Field(gt=0)


class Versioned(Mutation):
    expected_revision: int = Field(ge=1)


class Message(Versioned):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class Edit(Versioned):
    changes: dict[str, str] = Field(min_length=1, max_length=24)


class ImageChoice(BaseModel):
    id: int
    name: str


class ProductChoice(BaseModel):
    id: int
    display_name: str
    product_code: str


class Summary(BaseModel):
    id: int
    product_id: int
    file_id: int
    revision: int
    updated_at: datetime


class ChatMessage(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    content: str
    options: list[str]
    questions: list[str]


class FactTag(BaseModel):
    label: str
    value: str
    source: str


class Facts(BaseModel):
    product_name: str
    file_name: str
    description: str
    description_source: str
    tags: list[FactTag]


class ReviewIssue(BaseModel):
    field: str
    problem: str
    fix: str


class RunView(BaseModel):
    id: int
    revision: int
    status: Literal["queued", "generating", "reviewing", "revising", "ready", "needs_user", "unchecked", "failed", "stale"]
    prompt: str
    issues: list[ReviewIssue]
    calls: int
    revisions: int
    error: str | None


class MutationReceipt(BaseModel):
    request_id: str
    operation: str
    state: Literal["pending", "done", "failed"]
    revision: int | None
    run_id: int | None


class Detail(Summary):
    receipt: MutationReceipt | None = None
    created_at: datetime
    source: Facts
    observation: str
    model_mode: str
    image_egress_allowed: bool
    plan: Plan
    sources: dict[str, str]
    confirmed_revision: int | None
    messages: list[ChatMessage]
    runs: list[RunView]
    pending_message: bool
    message_error: str | None


class Result(BaseModel):
    prompt: str
    revision: int
    run_id: int
