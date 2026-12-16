"""核对页的请求与响应；标签取值是自由文本，不做取值校验。"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.project_category import ProjectCategory


class TagView(BaseModel):
    confirmation_status: Literal["pending", "confirmed_value", "confirmed_unknown"]
    previous_value: str | None = None
    value: str
    terms: list[str]
    source: str
    ai_value: str
    flag: str | None


class RelationView(BaseModel):
    batch_product_id: int
    source: str


class ReviewProduct(BaseModel):
    id: int
    batch_file_id: int
    kind: str
    display_name: str
    file_name: str
    fingerprint: str | None
    thumb_status: str | None
    thumb_error: str | None
    ai_status: str
    ai_error: str | None
    visual_ai_succeeded: bool
    tags: dict[str, TagView]
    free_text: str
    free_text_source: str
    ai_free_text: str
    ai_raw_result: str | None = None
    pre_description: str | None = None
    pre_description_state: Literal["missing", "ready", "reconfirm"] = "missing"
    flags: list[str]
    relation_items: list[RelationView]
    recommended_existing_item_ids: list[int] = Field(default_factory=list)
    relation_confirmed: bool
    relation_confirm_kind: Literal["pending", "confirmed_members", "confirmed_empty"]


class ReviewField(BaseModel):
    key: str
    label: str
    hint: str


class Pending(BaseModel):
    fields_unconfirmed: int
    invalid_files: int
    missing_main_image: bool
    yellow: int
    relations_unconfirmed: int
    failed: int
    processing: int
    can_submit: bool


class FolderFile(BaseModel):
    name: str
    size: int


class FolderGroup(BaseModel):
    name: str
    files: list[FolderFile]


class ReviewBatch(BaseModel):
    id: int
    batch_no: str
    project_code: str
    kind: str = "ingest"
    project_id: int | None = None
    folder_name: str
    company_name: str
    project_name: str
    status: str
    won: ProjectCategory
    round: int
    owner_id: int
    owner_name: str
    uploader_id: int
    recommended_path: str | None
    note_to_reviewer: str | None
    editable: bool
    review_snapshot_hash: str | None


class PinView(BaseModel):
    batch_product_id: int
    product_name: str
    x: float
    y: float
    text: str


class RoundView(BaseModel):
    round: int
    stage: str
    reviewer_name: str
    decision: str
    comment: str | None
    decided_at: datetime | None
    pins: list[PinView]


class ReviewResponse(BaseModel):
    history: list[RoundView] = Field(default_factory=list)
    batch: ReviewBatch
    fields: list[ReviewField]
    products: list[ReviewProduct]
    pending: Pending
    folders: list[FolderGroup]


class ProductUpdate(BaseModel):
    product: ReviewProduct
    pending: Pending


class BulkTagConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fields: list[str] = Field(min_length=1)
    status: Literal["confirmed_value", "pending"]


class DraftValue(BaseModel):
    value: str
    status: Literal["pending", "confirmed_value", "confirmed_unknown"] | None = None


class RecoveryExpected(BaseModel):
    round: int
    fingerprint: str | None
    fields: dict[str, DraftValue]


class ProductPatch(BaseModel):
    recovery_expected: RecoveryExpected | None = None
    model_config = ConfigDict(extra="forbid")
    tags: dict[str, str] = Field(default_factory=dict)
    free_text: str | None = None
    confirmations: dict[str, Literal["confirmed_value", "confirmed_unknown"]] = Field(default_factory=dict)
    bulk_confirmation: BulkTagConfirmation | None = None
    resolve_flags: list[Literal["multi_object", "description_conflict"]] = Field(default_factory=list)


class BulkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_ids: list[int] = Field(min_length=1, max_length=2000)
    tags: dict[str, str] = Field(min_length=1)

    @field_validator("product_ids")
    @classmethod
    def distinct(cls, value: list[int]) -> list[int]:
        if len(set(value)) != len(value):
            raise ValueError("商品不能重复")
        return value


class RelationsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_kind: Literal["confirmed_members", "confirmed_empty"]
    item_ids: list[int] = Field(max_length=2000)


class SubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    note: str = ""


class SubmissionRequest(SubmitRequest):
    params: dict[str, object] | None = None


class SubmissionReceipt(BaseModel):
    id: int
    batch_id: int
    round: int
    status: Literal["queued", "running", "succeeded", "failed", "interrupted"]
    requests: int
    files_total: int
    files_checked: int
    message: str
    error_code: str | None = None


class OwnerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: int = Field(gt=0)


class OwnerResponse(BaseModel):
    id: int
    owner_id: int
    owner_name: str


class TagValue(BaseModel):
    term: str
    count: int
