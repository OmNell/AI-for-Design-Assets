"""检索和向量索引接口。"""
from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from app.schemas.catalog import ProjectRow
from app.services.ai.field_catalog import FIXED_FIELDS

SearchMode = Literal["quick", "semantic"]

Term = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]


class Conditions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    fields: dict[str, list[Term]] = Field(default_factory=dict, max_length=11)
    required_fields: list[str] = Field(default_factory=list, max_length=11)
    keywords: list[Term] = Field(default_factory=list, max_length=12)
    exclude: list[Term] = Field(default_factory=list, max_length=8)

    @field_validator("fields")
    @classmethod
    def fixed_keys(cls, fields: dict[str, list[str]]) -> dict[str, list[str]]:
        if any(key not in FIXED_FIELDS or not 1 <= len(terms) <= 6 for key, terms in fields.items()):
            raise ValueError("字段或同义表达数量不符合要求")
        return fields

    @model_validator(mode="after")
    def validate_required_fields(self) -> Self:
        keys = set(self.required_fields)
        if len(keys) != len(self.required_fields) or not keys.issubset(self.fields):
            raise ValueError("必选字段必须唯一，并且具有对应的查询值")
        return self


class SearchConditions(Conditions):
    # 快速匹配保留原始整词，查询模型的输出仍受原有 Term 上限约束。
    keywords: list[Annotated[str, StringConstraints(min_length=1, max_length=250)]] = Field(default_factory=list, max_length=12)


class Requirement(BaseModel):
    """查询时的证据要求。span 必须来自原话，正式商品标签仍为原来的 11 项。"""
    model_config = ConfigDict(extra="forbid", strict=True)
    id: int = Field(ge=1, le=99)
    target: str = Field(default="product", pattern=r"^(product|member[1-8])$")
    field: str
    span: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)]

    @field_validator("field")
    @classmethod
    def known_dimension(cls, field: str) -> str:
        if field not in FIXED_FIELDS and field not in {
            "kind", "appearance", "packaging", "background", "compatibility", "text",
        }:
            raise ValueError("无法识别的检索维度")
        return field


class SearchGroup(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: int = Field(ge=1, le=8)
    must: list[Requirement] = Field(default_factory=list, max_length=16)
    prefer: list[Requirement] = Field(default_factory=list, max_length=8)
    exclude: list[Requirement] = Field(default_factory=list, max_length=8)

    @property
    def rules(self) -> list[Requirement]:
        return [*self.must, *self.prefer, *self.exclude]

    @model_validator(mode="after")
    def validate_ids(self) -> Self:
        if not self.rules or len({r.id for r in self.rules}) != len(self.rules):
            raise ValueError("分组需有条件，组内条件编号不可重复")
        return self


VerificationStatus = Literal["not_applicable", "verified", "partial", "local", "uncertain", "no_candidates"]


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)]
    mode: SearchMode = "semantic"
    intent_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    won: bool | None = None
    industry: str = Field(default="", max_length=120)
    company: str = Field(default="", max_length=120)
    remove: list[str] = Field(default_factory=list, max_length=24)
    limit: int = Field(default=10, ge=1, le=10)
    include_candidates: bool = False


class ClickRequest(BaseModel):
    search_id: int = Field(gt=0)
    kind: Literal["project", "product"]
    id: int = Field(gt=0)


class CallUsage(BaseModel):
    model: str
    kind: str
    input_tokens: int
    output_tokens: int
    success: bool


class SearchHit(BaseModel):
    partial: bool = False
    match_type: Literal["direct", "containing_set", "related"] = "direct"
    id: int
    file_id: int
    project_id: int
    product_code: str
    name: str
    kind: str
    project_name: str
    project_code: str
    company_name: str
    won: bool
    project_url: str | None
    url: str | None
    tags: dict[str, str]
    related: list[str]
    matches: list[str]
    keyword_score: float
    similarity: float | None
    reason: str


class SearchProjectHit(ProjectRow):
    reason: str | None = None
    partial: bool = False


class SearchResult(BaseModel):
    search_id: int
    mode: SearchMode
    products: list[SearchHit]
    projects: list[SearchProjectHit]
    conditions: SearchConditions
    groups: list[SearchGroup] = Field(default_factory=list)
    verification_status: VerificationStatus = "not_applicable"
    verification_candidate_codes: list[str] | None = None
    verification_counts: dict[str, int] = Field(default_factory=dict)
    warnings: list[str]
    degraded: bool
    exact: bool
    permission_filtered: bool
    index_generation: int | None
    candidate_codes: list[str]
    project_candidate_codes: list[str] = Field(default_factory=list)
    keyword_candidates: int
    vector_candidates: int
    keyword_candidate_codes: list[str] | None = None
    vector_candidate_codes: list[str] | None = None
    field_labels: dict[str, str]
    usage: list[CallUsage]
    elapsed_ms: int


class BuildIndex(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    revision: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] = ""


class IndexInfo(BaseModel):
    generation: int
    name: str
    version: str
    revision: str
    status: str
    dimension: int | None
    total: int
    ready: int
    failures: int
    pending: int
    verified: bool
    running: bool
    estimated_calls: int = 0
    estimated_input_tokens: int | None = None
    retry_product_ids: list[int] = Field(default_factory=list)
    model_issue: str | None = None


class IndexStatus(BaseModel):
    backend: str
    indexes: list[IndexInfo]
