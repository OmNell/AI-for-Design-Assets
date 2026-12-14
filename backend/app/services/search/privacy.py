"""查询、模型条件和独立字段入库共用的脱敏规则。"""
from __future__ import annotations

from collections.abc import Iterable
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import CompanyIndustryMap, Project, Setting, User
from app.services.ai.orchestrator import AiService

CONTACT = re.compile(r"(?i)(?:[\w.+-]+@[\w.-]+\.[a-z]+|(?<!\d)1[3-9]\d{9}(?!\d)|"
                     r"(?:账号|用户名|联系人|负责人|电话|手机号|地址|项目名称|口令)\s*[=:：]\s*\S+|"
                     r"(?<![\w])/(?:[^/\s]+/)+\S+)")
PRIVATE_PATTERN = re.compile(
    r"(?i)(?:https?://\S+|\\\\[^\s]+|[A-Z]:[\\/][^\s]+|(?:[\w.\-\u3400-\u9fff]+[/\\]){2,}[^\s]+"
    r"|(?:password|passwd|cookie|authorization|api[_ -]?key|密码|密钥)\s*[=:：]\s*(?:Bearer\s+)?\S+"
    r"|(?<![A-Za-z0-9_])(?:sk[-_][A-Za-z0-9_-]{8,}|[A-Za-z0-9_-]{28,}|Bearer\s+[A-Za-z0-9._-]+)(?![A-Za-z0-9_]))")


class Redactor:
    def __init__(self, values: Iterable[str], project_codes: Iterable[str] = ()) -> None:
        literals = sorted(set(filter(None, values)), key=len, reverse=True)
        self.pattern = re.compile("|".join(re.escape(value) for value in literals), re.IGNORECASE) if literals else None
        # 区分开放的规格词（如 IP68）与正式编号。自定义项目编号也要连同商品后缀一起处理。
        codes = [re.escape(code) for code in sorted(set(filter(None, project_codes)), key=len, reverse=True)]
        codes.append(r"[PH]\d{3,}(?:-\d+)?")
        self.codes = re.compile(r"(?<![A-Za-z0-9_])(?:" + "|".join(codes)
                                + r")(?:-\d{3,})?(?![A-Za-z0-9_])", re.I)

    def clean(self, text: str) -> str:
        cleaned = CONTACT.sub("[已省略]", PRIVATE_PATTERN.sub("[已省略]", text))
        cleaned = self.codes.sub("[已省略]", cleaned)
        return self.pattern.sub("[已省略]", cleaned) if self.pattern else cleaned


def redactor_for(ai: AiService, session: Session) -> Redactor:
    nas = ai.auth.config.nas
    words = [nas.host, nas.share, nas.root_path.strip("/"), nas.temp_path.strip("/"), nas.backup_path.strip("/"), nas.system_user]
    for username, display_name in session.execute(select(User.username, User.display_name)):
        words.extend([username, display_name or ""])
    codes = []
    for code, name, title, source in session.execute(
        select(Project.project_code, Project.company_name, Project.project_name, Project.archive_review["source_company"].as_string())
    ):
        codes.append(code)
        words.extend([name, source or ""])
        if title and len(title.strip()) >= 4:
            words.append(title)
    for row in session.scalars(select(CompanyIndustryMap)):
        words.extend([row.company_name, *row.aliases])
    # 当前外部密钥若被粘贴到查询输入，也不进入日志或其它请求体。
    return Redactor([*words, *credentials(ai, session)], codes)


def credentials(ai: AiService, session: Session) -> Iterable[str]:
    from app.services.crypto import CryptoError
    config = ai.auth.config.ai
    yield config.search.rerank_env_secret()
    setting = session.scalar(select(Setting.value).where(Setting.key == "ai"))
    stored = setting.get("api_key_enc") if isinstance(setting, dict) else None
    for encrypted in (stored, config.api_key_enc.get_secret_value()):
        if isinstance(encrypted, str) and encrypted:
            yield encrypted
            try:
                yield ai.cipher.decrypt(encrypted)
            except CryptoError:
                pass
    for user in ai.auth.config.dev_users if ai.auth.config.mode == "dev" else []:
        yield user.password.get_secret_value()
