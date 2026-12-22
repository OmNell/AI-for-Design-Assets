"""简报参数。接收地址只能是企业内的机器人会话或账号标识。"""
from __future__ import annotations

import datetime
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

Period = Literal["daily", "weekly", "monthly"]
Kind = Literal["daily", "weekly", "monthly", "alert"]
Section = Literal["activity", "uploads", "projects", "review", "quality", "search", "downloads", "sensitive", "system"]


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Schedule(Parameters):
    enabled: bool = False
    time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


def identifier(value: str) -> str:
    if not value.isprintable() or any(c.isspace() for c in value) or "://" in value:
        raise ValueError("请输入有效标识，不能使用 Webhook 地址")
    return value


class Target(Parameters):
    label: str = Field(min_length=1, max_length=40)
    type: Literal["group", "user"]
    id: str = Field(min_length=1, max_length=256)
    reports: bool
    alerts: bool

    _validate_id = field_validator("id")(identifier)


class Revision(Parameters):
    revision: int = Field(ge=0, strict=True)


class Preferences(Revision):
    ai_enabled: bool = False
    depth: Literal["short", "standard", "detailed"] = "standard"
    sections: list[Section] = Field(default_factory=lambda: list(get_args(Section)), min_length=1, max_length=9)
    daily: Schedule = Schedule(time="09:00")
    weekly: Schedule = Schedule(time="09:30")
    monthly: Schedule = Schedule(time="10:00")
    ding_enabled: bool = False
    # 历史配置未授权外发人员和操作对象，升级时保留汇总推送。
    ding_people: bool = Field(default=False, strict=True)
    auto_send: bool = False
    alerts_enabled: bool = False
    download_limit: int = Field(default=20, ge=1, le=10000, strict=True)
    client_id: str = Field(default="", max_length=256)
    robot_code: str = Field(default="", max_length=256)
    targets: list[Target] = Field(default_factory=list, max_length=10)

    _validate_ids = field_validator("client_id", "robot_code")(identifier)

    @model_validator(mode="after")
    def unique_options(self):
        if len(set(self.sections)) != len(self.sections):
            raise ValueError("统计栏目重复")
        if (len({t.label for t in self.targets}) != len(self.targets)
                or len({(t.type, t.id) for t in self.targets}) != len(self.targets)):
            raise ValueError("接收目标或名称重复")
        return self


class SavePreferences(Preferences):
    client_secret: SecretStr = Field(default=SecretStr(""), max_length=512)
    clear_secret: bool = False


class Generate(Parameters):
    kind: Period
    date: datetime.date = Field(ge=datetime.date(2000, 1, 1))


class TestTarget(Revision):
    target_index: int = Field(ge=0, le=9, strict=True)
    confirm: bool = Field(strict=True)

    @field_validator("confirm")
    @classmethod
    def confirmed(cls, value: bool):
        if not value:
            raise ValueError("请确认发送")
        return value


class Send(TestTarget):
    retry: bool = Field(default=False, strict=True)
