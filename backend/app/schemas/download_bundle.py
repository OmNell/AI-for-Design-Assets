"""浏览器只传正式文件 ID 或工作目录内的相对路径。"""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


Identifier = Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]


class ProjectBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["project"]
    project_id: Identifier


class SelectedBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["selection"]
    project_id: Identifier
    file_ids: list[Identifier] = Field(min_length=1, max_length=100_000)


class NasBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["nas"]
    paths: list[Annotated[str, Field(min_length=1, max_length=768)]] = Field(min_length=1, max_length=500)


BundleRequest = Annotated[ProjectBundle | SelectedBundle | NasBundle, Field(discriminator="kind")]


class BundleProgress(BaseModel):
    token: str
    status: Literal["pending", "sending", "sent", "partial", "failed"] = "pending"
    total: int = 0
    processed: int = 0
    failed: int = 0
    message: str | None = None
