"""部署级机器人凭据只以密文持久化。时钟与业务配置分开保存。"""
from __future__ import annotations

from hashlib import sha256

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import AiCall, Oplog, Setting, User, utcnow
from app.errors import AppError
from app.schemas.briefings import Preferences, SavePreferences, Target
from app.services.crypto import CryptoError
from app.services.oplog import OplogService

PERIODS = ("daily", "weekly", "monthly")


def target_key(target: Target) -> str:
    return sha256(f"{target.type}:{target.id}".encode()).hexdigest()


def read(session: Session, key: str = "briefings") -> dict:
    return session.scalar(select(Setting.value).where(Setting.key == key)) or {}


def store(session: Session, key: str, value: dict) -> None:
    row = session.scalar(select(Setting).where(Setting.key == key))
    if row is None:
        row = Setting(key=key)
        session.add(row)
    row.value = value
    row.encrypted = bool(value.get("secret_enc"))
    session.flush()


def load(session: Session, revision: int | None = None) -> tuple[Preferences, dict]:
    saved = read(session)
    cfg = Preferences.model_validate(saved.get("options", {"revision": 0}))
    if revision is not None and revision != cfg.revision:
        raise AppError("briefing_changed", "简报设置已变更，请刷新页面后重试", 409)
    return cfg, saved


def writable(auth) -> None:
    if auth.config.recovery.read_only:
        raise AppError("read_only", "恢复只读模式下已暂停生成和投递", 403)


def authorize(auth, session: Session, actor: int) -> None:
    writable(auth)
    user = session.get(User, actor)
    if not user or not user.enabled or "admin" not in user.roles:
        raise AppError("forbidden", "仅管理员可管理运营简报", 403)
    auth.features.require(session, "ops.usage_dashboard", business=True)


class Configuration:
    def __init__(self, auth, ai, cipher):
        self.auth, self.ai, self.cipher = auth, ai, cipher

    @property
    def allow_external(self) -> bool:
        return self.auth.config.mode == "prod" and not self.auth.config.recovery.read_only

    def model(self, session: Session):
        config = self.ai.settings._effective(session)
        mock = self.auth.config.ai_mode == "dev"
        ready = mock or bool(config.model_text.strip() and config.api_key_enc.get_secret_value())
        return config, ready, "本地模拟模型" if mock else config.model_text

    def public(self, session: Session) -> dict:
        cfg, saved = load(session)
        _, ready, model = self.model(session)
        return {**cfg.model_dump(), "has_secret": bool(saved.get("secret_enc")),
                "ai_ready": ready, "ai_model": model, "allow_external": self.allow_external}

    def save(self, session: Session, body: SavePreferences, actor: int, host: str) -> dict:
        old, saved = load(session, body.revision)
        raw = body.client_secret.get_secret_value()
        if raw and (body.clear_secret or not raw.isprintable() or any(c.isspace() for c in raw)):
            raise AppError("bad_secret", "请检查密钥，不能同时清除并填写", 422)
        secret = "" if body.clear_secret else saved.get("secret_enc", "")
        if raw:
            secret = self.cipher.encrypt(raw)
        elif secret and old.client_id != body.client_id:
            raise AppError("client_changed", "更换 Client ID 时请重新填写或清除密钥", 422)
        if body.ding_enabled and (not self.allow_external or not all((body.client_id, secret, body.robot_code, body.targets))):
            raise AppError("ding_incomplete", "请在生产环境配置企业应用、机器人和接收目标后开启钉钉", 422)
        if body.auto_send and (not body.ding_enabled or not any(t.reports for t in body.targets)):
            raise AppError("missing_recipient", "请先开启钉钉并指定接收定时简报的目标", 422)

        options = body.model_dump(exclude={"clear_secret", "client_secret"})
        options["revision"] += 1
        clock = read(session, "briefing_clock").copy()
        now = utcnow().isoformat()
        for name in PERIODS:
            if getattr(body, name) != getattr(old, name):
                clock[name] = now
        if body.alerts_enabled != old.alerts_enabled:
            clock["alerts"] = {"op": session.scalar(select(func.max(Oplog.id))) or 0,
                               "ai": session.scalar(select(func.max(AiCall.id))) or 0,
                               "since": now}
        store(session, "briefing_clock", clock)
        store(session, "briefings", {"options": options, "secret_enc": secret, "owner": actor})
        OplogService(session).write(actor, "admin", "修改简报设置", "briefing", None,
            {"revision": old.revision}, {"revision": options["revision"], "targets": len(body.targets),
            "ding_enabled": body.ding_enabled, "ding_people": body.ding_people,
            "auto_send": body.auto_send, "alerts_enabled": body.alerts_enabled,
            "secret_changed": bool(raw or body.clear_secret)}, "成功", host)
        return self.public(session)

    def credentials(self, cfg: Preferences, saved: dict) -> dict:
        if not self.allow_external:
            raise AppError("ding_disabled", "当前环境不允许连接钉钉", 403)
        if not cfg.client_id or not saved.get("secret_enc"):
            raise AppError("ding_incomplete", "请先保存应用凭据", 422)
        try:
            return {"client_id": cfg.client_id, "client_secret": self.cipher.decrypt(saved["secret_enc"])}
        except CryptoError:
            raise AppError("ding_secret", "无法解密机器人凭据，请重新保存密钥", 422) from None
