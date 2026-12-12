"""功能启停采用 SQLite 当前读，业务授权仍由各服务负责。"""
from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Job, Setting, User, UserSession, utcnow
from app.errors import AppError
from app.services.oplog import OplogService

from .jobs import DELETION_FEATURES, deletion_keys, job_rules
from .registry import DEPENDENCIES, FEATURES

if TYPE_CHECKING:
    from app.config import Settings
    from app.services.auth.service import LoginContext

KEY = "feature_flags"
BUSINESS = "workbench.business_access"


class FeaturePaused(Exception):
    """允许在有持久检查点的任务边界暂停。"""
    def __init__(self, feature: str, *, manual: bool = False) -> None:
        self.feature, self.manual = feature, manual
        super().__init__(f"{FEATURES[feature].label}已暂停")


class FeatureFlags:
    def __init__(self, config: Settings) -> None:
        self.config = config

    def bound(self, user: User | None) -> bool:
        control = self.config.feature_control
        return bool(user and user.id == control.user_id and user.username == control.username)

    def owner(self, user: User | None) -> bool:
        from app.services.auth.service import account_alias

        return bool(self.bound(user) and user and user.enabled and "admin" in user.roles
                    and account_alias(user.username) != account_alias(self.config.nas.system_user))

    def require_owner(self, session: Session, login: LoginContext) -> User:
        from app.services.auth.service import is_expired

        actor = session.get(User, login.user.id)
        token = session.get(UserSession, login.session_id)
        if (not self.owner(actor) or not token or token.user_id != login.user.id
                or token.revoked_at is not None or is_expired(token.expires_at)):
            raise AppError("forbidden", "只有绑定的功能开关负责人可以操作", 403)
        assert actor is not None
        return actor

    @staticmethod
    def state(session: Session) -> tuple[Setting | None, int, dict[str, bool], bool]:
        row = session.scalar(select(Setting).where(Setting.key == KEY))
        if row is None:
            return None, 0, {key: False for key, feature in FEATURES.items() if not feature.default_enabled}, False
        return row, *FeatureFlags.decode(row.value)

    @staticmethod
    def decode(value: object) -> tuple[int, dict[str, bool], bool]:
        if isinstance(value, dict) and type(value.get("revision")) is int and value["revision"] >= 1:
            flags = value.get("flags")
            updated = value.get("updated_at")
            try:
                if updated is not None:
                    datetime.fromisoformat(updated)
            except (TypeError, ValueError):
                return -1, {}, True
            if isinstance(flags, dict) and all(type(state) is bool for state in flags.values()):
                defaults = {key: False for key, feature in FEATURES.items() if not feature.default_enabled}
                return value["revision"], {**defaults, **flags}, False
        return -1, {}, True

    @staticmethod
    def blocker(values: dict[str, bool], key: str) -> str | None:
        if not values.get(key, FEATURES[key].default_enabled):
            return key
        return next((blocked for dependency in DEPENDENCIES.get(key, ())
                     if (blocked := FeatureFlags.blocker(values, dependency))), None)

    @staticmethod
    def availability_blocker(values: dict[str, bool], key: str) -> str | None:
        # 这里只描述普通业务操作入口。后台任务仍按自身检查点和依赖开关运行。
        if reason := FeatureFlags.blocker(values, key):
            return reason
        if not values.get(BUSINESS, True) and (
            key.startswith(("upload.", "review.", "audit.", "catalog.", "search.", "postop."))
            or key in {"nas.browse", "nas.preview", "nas.download", "ai.batch_tag", "ai.retry",
                       "ai.pre_description", "ops.usage_dashboard", "ops.company_map_edit"}
        ):
            return BUSINESS
        return None

    def checkpoint(self, session: Session, key: str, *, manual: bool = False) -> None:
        _, _, values, damaged = self.state(session)
        if reason := (key if damaged else self.blocker(values, key)):
            raise FeaturePaused(reason, manual=manual)

    @staticmethod
    def disabled_error(key: str) -> AppError:
        return AppError("feature_disabled", f"{FEATURES[key].label}已暂停", 403, {"feature": key})

    def unavailable(self, session: Session) -> dict[str, str]:
        _, _, values, damaged = self.state(session)
        if damaged:
            return {key: key for key in FEATURES}
        return {key: reason for key in FEATURES if (reason := self.blocker(values, key))}

    def require(self, session: Session, *keys: str, business: bool = False) -> None:
        if not keys and not business:
            return
        _, _, values, damaged = self.state(session)
        scope = (BUSINESS, *keys) if business else keys
        for key in scope:
            if reason := (key if damaged else self.blocker(values, key)):
                raise self.disabled_error(reason)

    def describe(self, values: dict[str, bool]) -> list[dict]:
        return [{"key": item.key, "label": item.label, "package": item.package, "impact": item.impact,
                 "enabled": values.get(item.key, item.default_enabled), "blocked_by": self.availability_blocker(values, item.key)}
                for item in FEATURES.values()]

    def proposed(self, session: Session, revision: int, changes: dict[str, bool]) -> tuple[Setting | None, dict[str, bool], dict[str, bool]]:
        if unknown := changes.keys() - FEATURES.keys():
            raise AppError("invalid_feature", "存在未知功能开关", 422, {"keys": sorted(unknown)})
        row, current_revision, current, damaged = self.state(session)
        if revision != current_revision:
            raise AppError("feature_settings_changed", "功能开关已变更，请刷新后重试", 409)
        # 损坏恢复以全部暂停为起点，负责人只开启明确选择的项。
        before = dict.fromkeys(FEATURES, False) if damaged else current
        return row, before, {**before, **changes}

    def save(self, session: Session, actor: User, revision: int, changes: dict[str, bool], reason: str, host: str) -> None:
        row, before, values = self.proposed(session, revision, changes)
        delta = {key: state for key, state in changes.items() if state != before.get(key, True)}
        if not delta and revision != -1:
            return
        value = {"revision": max(0, revision) + 1, "flags": values, "updated_at": utcnow().isoformat()}
        if row is None:
            session.add(Setting(key=KEY, value=value, encrypted=False))
        else:
            row.value = value
        log = OplogService(session)
        log.write(actor.id, "admin", "修改功能开关", "settings", KEY,
            {"revision": revision, "flags": {key: before.get(key, True) for key in delta}},
            {"revision": value["revision"], "flags": delta, "reason": reason}, "成功", host)
        for key in DELETION_FEATURES:
            if delta.get(key) is not False:
                continue
            queued = select(Job).where(Job.status == "queued", job_rules()[key])
            for job in session.scalars(queued):
                job.status = "paused"
                job.error = f"{FEATURES[key].label}已暂停，重新开启后需由本轮终审确认"
                job.payload = {**job.payload, "waiting_feature": key}
                log.write(actor.id, "admin", "暂停物理删除任务", "job", str(job.id),
                          {"status": "queued"}, {"status": job.status}, "成功", host)
        session.flush()


def operation_keys(kind: str, params: dict) -> tuple[str, ...]:
    """同一批次类型可包含多个独立能力。"""
    if keys := deletion_keys(kind, params):
        return keys
    if kind == "rename":
        return tuple(key for key, changed in (
            ("postop.rename_project", params.get("project_name")),
            ("postop.rename_product", params.get("products")),
        ) if changed)
    if kind == "retag":
        products = params.get("products", [])
        return tuple(key for key, changed in (
            ("postop.retag", any(row.get("tags") or "free_text" in row for row in products)),
            ("postop.rename_product", any("name" in row for row in products)),
            ("postop.update_relations", any("item_ids" in row for row in products)),
        ) if changed)
    if kind == "supplement":
        replaces = (any(row.get("choice") == "replace" for row in params.get("files", []))
                    or any(row.get("existing_product_id") is not None for row in params.get("products", [])))
        return ("postop.supplement", "postop.replace") if replaces else ("postop.supplement",)
    key = {
        "void": "postop.void_project" if params.get("project") else "postop.void_item",
        "move": "postop.move", "restore": "postop.restore",
        "archive_repair": "ops.archive_repair",
    }.get(kind)
    return (key,) if key else ()
