from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.project_category import ProjectCategory


class ManifestEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rel_path: str = Field(min_length=1)
    size: int = Field(default=0, ge=0, le=2**63-1)
    mtime: int = Field(default=0, ge=0, le=2**63-1)
    is_dir: bool = False


class PrecheckRequest(BaseModel):
    folder_name: str
    files: list[ManifestEntry]
    # 省略时按文件夹中的名称匹配，显式 null 表示交给终审选择。
    company_id: int | None = Field(default=None, gt=0, strict=True)


class Issue(BaseModel):
    rule_code: str
    level: Literal["block", "warn", "ignore"]
    path: str
    message: str


class PrecheckResponse(BaseModel):
    won_path: str | None = None
    lost_path: str | None = None
    paused_path: str | None = None
    self_developed_path: str | None = None
    project_code: str
    company_name: str
    company_id: int | None = None
    project_name: str
    code_status: Literal["new", "exists", "need_h_code"]
    project_id: int | None = None
    issues: list[Issue]
    path_prefix_length: int = 0

    def category_path(self, category: ProjectCategory) -> str | None:
        return {True: self.won_path, False: self.lost_path, "paused": self.paused_path,
                "self_developed": self.self_developed_path}[category]


class CreateBatchRequest(PrecheckRequest):
    kind: Literal["ingest"] = "ingest"
    won: ProjectCategory
    historical_year: int | None = Field(default=None, ge=1, le=9999)
    acks: list[str] = Field(default_factory=list)


class PrefixProof(BaseModel):
    length: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ResumeRequest(PrecheckRequest):
    prefixes: dict[str, PrefixProof] = Field(default_factory=dict)
    confirmed_differences: dict[str, list[str]] | None = None
    accept_changes: bool = False
    acks: list[str] = Field(default_factory=list)


class TerminateBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=500)
    confirmed: bool = False

    @field_validator("reason", mode="before")
    @classmethod
    def trim_reason(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class UploadFileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    rel_path: str
    size: int
    mtime: int
    upload_status: str
    bytes_received: int
    fingerprint: str | None
    fingerprint_kind: str | None = None
    thumb_status: str | None = None
    thumb_error: str | None = None
    conflict: str | None = None
    conflict_choice: str | None = None


class FileCompletion(BaseModel):
    batch_id: int
    batch_status: str
    file: UploadFileResponse


class ThumbnailState(BaseModel):
    id: int
    thumb_status: str
    thumb_error: str | None


class ThumbnailStates(BaseModel):
    files: list[ThumbnailState]


class BatchSummary(BaseModel):
    id: int
    owner_id: int
    owner_name: str | None
    batch_no: str
    folder_name: str
    kind: str
    status: str
    display_status: str
    asset_status: str | None
    queued: bool
    updated_at: datetime


class RetryAiInput(BaseModel):
    expected_run: str | None = Field(max_length=128)


class UploadTurn(BaseModel):
    id: int
    status: str
    queued: bool
    queue_ahead: int = 0
    queue_reason: str | None = None
    resume_pending: bool = False


class BatchResponse(UploadTurn):
    ai_run: str | None = None
    batch_no: str
    project_code: str
    kind: str = "ingest"
    project_id: int | None = None
    company_id: int | None = None
    folder_name: str
    original_folder_name: str
    display_status: str | None = None
    asset_status: str | None = None
    won: ProjectCategory
    terminated_at: datetime | None = None
    termination_reason: str | None = None
    updated_at: datetime
    files: list[UploadFileResponse]
    directories: list[str]
    chunk_bytes: int
    parallel_files: int
    upload_token: str | None = None
    differences: dict[str, list[str]] | None = None
    owner_id: int | None = None
    uploader_id: int | None = None
    recommended_path: str | None = None
    pause_reason: str | None = None
    tag_labels: dict[str, str] = Field(default_factory=dict)
    ai_progress: AiProgress = Field(default_factory=lambda: AiProgress())
    products: list[BatchProductResponse] = Field(default_factory=list)


class AiProgress(BaseModel):
    items_total: int = 0
    items_done: int = 0
    sets_total: int = 0
    sets_done: int = 0
    failed: int = 0


class BatchProductResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    batch_file_id: int
    kind: str
    display_name: str
    ai_status: str
    ai_error: str | None
    visual_ai_succeeded: bool = False
    tags: dict[str, object]
    free_text: str
    flags: list[str]
    relation_items: list[dict[str, object]]
    relation_confirmed: bool


BatchResponse.model_rebuild()


class PreDescriptionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str = Field(max_length=180)
    version: int = Field(ge=0)
    fingerprint: str | None


class PreDescriptionProduct(BaseModel):
    id: int
    batch_file_id: int
    kind: Literal["item", "set"]
    display_name: str
    file_name: str
    thumb_status: str | None
    thumb_error: str | None
    fingerprint: str | None
    description: str | None
    version: int
    state: Literal["missing", "ready", "reconfirm"]
    ai_status: str
    ai_error: str | None
    visual_ai_succeeded: bool
    ai_in_progress: bool


class PreDescriptionView(BaseModel):
    ai_run: str | None = None
    batch_id: int
    status: str
    folder_name: str
    kind: str
    editable: bool
    products: list[PreDescriptionProduct]
