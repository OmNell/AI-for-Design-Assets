"""使用明细严格列出允许返回的字段，日志原文和文件指纹不对外提供。"""
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.services.usage import UploadKind

EventCategory = Literal["access", "config", "asset", "transfer", "recovery"]
EventLevel = Literal["high", "normal"]
EventResult = Literal["success", "failed", "pending"]


class Period(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    start: date
    end: date
    page: int = Field(1, ge=1, le=10_000_000)
    page_size: int = Field(20, ge=1, le=100)
    q: str = Field("", max_length=160)


class MemberFilter(Period):
    order: Literal["files", "bytes", "projects", "searches", "active_days", "last_active"] = "files"


class UploadFilter(Period):
    scope: Literal["self", "team"] = "self"
    user_id: int | None = Field(None, gt=0, le=2**63-1)
    category: UploadKind | None = None


class SensitiveFilter(Period):
    user_id: int | None = Field(None, gt=0, le=2**63-1)
    category: EventCategory | None = None
    level: EventLevel | None = None
    result: EventResult | None = None


class Records(BaseModel):
    page: int
    page_size: int
    total: int


class Person(BaseModel):
    user_id: int
    username: str
    display_name: str | None


class Sources(BaseModel):
    new_files: int
    extra_files: int
    main_files: int


class Member(Person, Sources):
    active_days: int
    last_active: date | None
    files: int
    bytes: int
    projects: int
    searches: int
    quick: int
    semantic: int
    zero: int
    failed: int
    pending: int


class Members(Records):
    active: int
    uploaders: int
    files: int
    max_files: int
    bytes: int
    projects: int
    searches: int
    items: list[Member]


class Uploader(Person):
    files: int
    bytes: int
    batches: int


class UploadedFile(Person):
    day: date
    uploaded_at: datetime | None
    category: UploadKind
    size: int
    batch_id: int | None
    batch_no: str | None
    batch_status: str | None
    project_code: str | None
    project_name: str | None
    company_name: str | None
    rel_path: str | None
    file_name: str | None


class Uploads(Records, Sources):
    start: date
    end: date
    bytes: int
    users: int
    batches: int
    unknown_files: int
    untimed_files: int
    people: list[Uploader]
    items: list[UploadedFile]


class SensitiveEvent(BaseModel):
    id: int
    ts: datetime
    user_id: int | None
    username: str | None
    display_name: str | None
    category: EventCategory
    level: EventLevel
    action: str
    target: str
    result: EventResult
    result_label: str
    summary: str


class SensitiveEvents(Records):
    high: int
    failed: int
    items: list[SensitiveEvent]


class SearchFrequency(BaseModel):
    name: str
    count: int


class SearchStats(BaseModel):
    popular: list[SearchFrequency]
    zero: list[SearchFrequency]
    low: list[SearchFrequency]
    fields: list[SearchFrequency]
    searches: int
    manual: int
    degraded: int
    avg_ms: int
    calls: int
    input_tokens: int
    output_tokens: int
