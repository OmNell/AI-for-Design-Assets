"""企业→行业对照表与目录树；序号只增不重排，不扫描 NAS。"""
from __future__ import annotations

from hashlib import sha256

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.project_category import CATEGORY_FOLDERS, ProjectCategory
from app.db.models import Batch, CompanyIndustryMap, Industry, User, UserSession
from app.errors import AppError
from app.schemas.audit import CompanyItem, CompanyMap, CompanyMapUpdate, IndustryItem, TreeCompany, TreeIndustry, TreeRoot
from app.services.auth.service import AuthService, LoginContext, is_expired
from app.services.nas import NasPermissionDenied, safe_join
from app.services.oplog import OplogService
from app.services.project_folder import parse_folder

WON_FOLDERS = CATEGORY_FOLDERS
# 位置仍可能变化的状态：对照表更新后重新计算这些批次的推荐位置。
OPEN_STATUSES = ("上传中", "上传中断", "已暂存", "AI 处理失败", "AI 处理中", "待核对", "已驳回", "待初审", "待终审")


def folder(seq: int, name: str) -> str:
    return f"{seq:02d}{name}"


def company_path(won: ProjectCategory, row: CompanyIndustryMap) -> str:
    if any("/" in name or "\\" in name for name in (row.industry_name, row.company_name)):
        raise NasPermissionDenied("企业对照表中目录名包含路径分隔符")
    return safe_join(WON_FOLDERS[won], folder(row.industry_seq, row.industry_name), folder(row.company_seq, row.company_name))


def folder_company(name: str) -> str:
    parts = parse_folder(name)
    return parts.company if parts else ""


def batch_company(batch: Batch) -> str:
    return folder_company(str(batch.payload.get("folder_name", "")))


def active_company(session: Session, company_id: int | None) -> CompanyIndustryMap | None:
    row = session.get(CompanyIndustryMap, company_id) if company_id is not None else None
    return row if row and not row.retired else None


def match_company(session: Session, name: str) -> CompanyIndustryMap | None:
    """标准名或别名唯一命中才算识别；歧义按查不到处理。"""
    if not name:
        return None
    active = select(CompanyIndustryMap).where(CompanyIndustryMap.retired.is_(False))
    matches = [row for row in session.scalars(active)
               if name.casefold() in {value.casefold() for value in (row.company_name, *row.aliases)}]
    return matches[0] if len(matches) == 1 else None


def batch_affiliation(session: Session, batch: Batch) -> CompanyIndustryMap | None:
    if "upload_company_id" in batch.payload:
        selected = batch.payload["upload_company_id"]
        return active_company(session, selected)
    return match_company(session, batch_company(batch))


def recommend(session: Session, batch: Batch) -> str | None:
    return recommended_path(batch_affiliation(session, batch), batch.won)


def reviewed_path(session: Session, batch: Batch) -> str | None:
    selection = batch.payload.get("review_location")
    if selection:
        company = active_company(session, selection["company_id"])
        path = recommended_path(company, selection["won"])
        if path == selection["path"]:
            return path
    return None


def recommended_path(row: CompanyIndustryMap | None, won: ProjectCategory) -> str | None:
    if row is None:
        return None
    try:
        return company_path(won, row)
    except NasPermissionDenied:
        return None


def _segment(value: str, what: str) -> str:
    name = value.strip()
    try:
        if not name or "/" in name or "\\" in name or "_" in name or safe_join(name) != name:
            raise NasPermissionDenied("名称非法")
    except NasPermissionDenied:
        raise AppError("invalid_name", f"{what}名称含非法字符", 422, {"name": value}) from None
    return name


class CompanyMapService:
    def __init__(self, auth: AuthService) -> None:
        self.auth = auth

    @staticmethod
    def _actor(session: Session, login: LoginContext) -> User:
        user = session.get(User, login.user.id)
        token = session.get(UserSession, login.session_id)
        if (not user or not user.enabled or not token or token.user_id != user.id
                or token.revoked_at is not None or is_expired(token.expires_at)):
            raise AppError("session_expired", "登录已失效，请重新登录", 401)
        return user

    @staticmethod
    def _read(session: Session) -> CompanyMap:
        industries = list(session.scalars(select(Industry).where(Industry.retired.is_(False)).order_by(Industry.seq)))
        ids = {row.name: row.id for row in industries}
        companies = session.scalars(select(CompanyIndustryMap).where(CompanyIndustryMap.retired.is_(False))
                                    .order_by(CompanyIndustryMap.industry_seq, CompanyIndustryMap.company_seq))
        result = CompanyMap(industries=[IndustryItem(id=row.id, name=row.name, seq=row.seq) for row in industries],
            companies=[CompanyItem(id=row.id, name=row.company_name, aliases=list(row.aliases), seq=row.company_seq,
                                   industry_id=ids.get(row.industry_name), industry_name=row.industry_name) for row in companies])
        result.revision = sha256(result.model_dump_json(exclude={"revision"}).encode()).hexdigest()
        return result

    def read(self, login: LoginContext) -> CompanyMap:
        with self.auth.lock, self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN")
            self._actor(session, login)
            self.auth.features.require(session, business=True)
            return self._read(session)

    @staticmethod
    def _retire(rows: dict[int, Industry] | dict[int, CompanyIndustryMap], deleted: list[int], edited: set[int | None], label: str) -> None:
        ids = set(deleted)
        if ids & edited:
            raise AppError("conflicting_map_changes", f"同一{label}不能同时修改和删除", 422)
        if ids.difference(rows):
            raise AppError("company_map_changed", f"要删除的{label}已变化，请刷新对照表", 409)
        for identity in ids:
            rows.pop(identity).retired = True

    def save(self, login: LoginContext, body: CompanyMapUpdate, host: str, *, legacy_admin: bool = False) -> CompanyMap:
        """仅处理明示的增改删；删除保留原编号和历史引用。"""
        with self.auth.lock, self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            actor = self._actor(session, login)
            if legacy_admin and "admin" not in actor.roles:
                raise AppError("forbidden", "当前账号没有此操作权限", 403)
            self.auth.features.require(session, "ops.company_map_edit", business=True)
            if self.auth.config.recovery.read_only:
                raise AppError("recovery_read_only", "恢复只读期间无法修改企业对照表", 403)
            before = self._read(session)
            # 仅旧管理接口保留未传版本的增改请求，删除始终校验版本。
            unversioned = legacy_admin and not (body.revision or body.deleted_company_ids or body.deleted_industry_ids)
            if not unversioned and body.revision != before.revision:
                raise AppError("company_map_changed", "对照表已变化，请刷新后重新核对修改", 409)
            industries = {row.id: row for row in session.scalars(select(Industry).where(Industry.retired.is_(False)))}
            companies = {row.id: row for row in session.scalars(select(CompanyIndustryMap).where(CompanyIndustryMap.retired.is_(False)))}
            removed_industries = [row for row in industries.values() if row.id in body.deleted_industry_ids]
            self._retire(companies, body.deleted_company_ids, {item.id for item in body.companies}, "企业")
            self._retire(industries, body.deleted_industry_ids, {item.id for item in body.industries}, "行业")
            session.flush()
            last_industry_seq = session.scalar(select(func.max(Industry.seq))) or 0
            for item in body.industries:
                name = _segment(item.name, "行业")
                if any(value.name.casefold() == name.casefold() and value.id != item.id for value in industries.values()):
                    raise AppError("duplicate_name", f"行业「{name}」已存在", 409)
                if item.id is None:
                    if last_industry_seq >= 99:
                        raise AppError("sequence_exhausted", "行业两位序号已用完", 409)
                    last_industry_seq += 1
                    row = Industry(name=name, seq=last_industry_seq)
                    session.add(row)
                    session.flush()
                    industries[row.id] = row
                else:
                    row = industries.get(item.id)
                    if row is None:
                        raise AppError("industry_not_found", "行业不存在", 404)
                    if row.name != name:
                        for company in companies.values():
                            if company.industry_seq == row.seq:
                                company.industry_name = name
                        row.name = name
            session.flush()
            by_name = {row.name: row for row in industries.values()}
            for item in body.companies:
                name = _segment(item.name, "企业")
                if len(name) < 2:
                    raise AppError("invalid_name", "企业标准名需要 2 至 10 个字", 422)
                aliases = list(dict.fromkeys(alias.strip() for alias in item.aliases if alias.strip() and alias.strip() != name))
                industry = industries.get(item.industry_id) if item.industry_id is not None else by_name.get((item.industry_name or "").strip())
                if industry is None:
                    removed = next((row for row in removed_industries if row.id == item.industry_id
                                    or item.industry_id is None and row.name == item.industry_name), None)
                    if removed:
                        self._industry_in_use(removed, [name])
                    raise AppError("industry_not_found", f"企业「{name}」所属的行业不存在，请先录入行业", 422)
                row = companies.get(item.id) if item.id is not None else None
                if item.id is not None and row is None:
                    raise AppError("company_not_found", "企业不存在", 404)
                taken = {value.casefold() for other in companies.values() if other is not row for value in (other.company_name, *other.aliases)}
                clash = sorted(taken & {v.casefold() for v in [name, *aliases]})
                if clash:
                    raise AppError("duplicate_name", f"「{clash[0]}」已是其他企业的标准名或别名", 409)
                if row is None or row.industry_seq != industry.seq:
                    # 序号在行业内独立编；新录入或换行业时接在该行业末尾，原有序号不重排。
                    seq = industry.last_company_seq + 1
                    if seq > 99:
                        raise AppError("sequence_exhausted", "本行业企业两位序号已用完", 409)
                    industry.last_company_seq = seq
                else:
                    seq = row.company_seq
                if row is None:
                    row = CompanyIndustryMap(company_name=name, aliases=aliases, company_seq=seq,
                                             industry_name=industry.name, industry_seq=industry.seq)
                    session.add(row)
                    session.flush()
                    companies[row.id] = row
                else:
                    row.company_name, row.aliases, row.company_seq = name, aliases, seq
                    row.industry_name, row.industry_seq = industry.name, industry.seq
            for industry in removed_industries:
                remaining = [company.company_name for company in companies.values() if company.industry_seq == industry.seq]
                if remaining:
                    self._industry_in_use(industry, remaining)
            session.flush()
            after = self._read(session)
            refreshed = []
            for batch in session.scalars(select(Batch).where(Batch.kind == "ingest", Batch.status.in_(OPEN_STATUSES))):
                path = recommend(session, batch)
                if batch.payload.get("review_location") and not reviewed_path(session, batch):
                    batch.final_path = None
                if path != batch.recommended_path:
                    refreshed.append({"batch_id": batch.id, "before": batch.recommended_path, "after": path})
                    batch.recommended_path = path
            changes = {**after.model_dump(), "recommended_paths": refreshed}
            if body.deleted_company_ids or body.deleted_industry_ids:
                changes.update(deleted_company_ids=body.deleted_company_ids, deleted_industry_ids=body.deleted_industry_ids)
            OplogService(session).write(actor.id, ",".join(actor.roles), "修改企业行业对照表", "company_map", None,
                                       before.model_dump(), changes, "成功", host)
            return after

    @staticmethod
    def _industry_in_use(industry: Industry, companies: list[str]) -> None:
        raise AppError("industry_in_use", f"请先移走或删除「{industry.name}」下的企业，再删除行业", 409,
                       {"industry_id": industry.id, "companies": companies})

    def tree(self, actor: User) -> list[TreeRoot]:
        with self.auth.lock, self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN")
            user = session.get(User, actor.id)
            if user is None or not user.enabled:
                raise AppError("forbidden", "当前账号没有此操作权限", 403)
            data = self._read(session)
            industries = [TreeIndustry(id=industry.id, name=industry.name, folder=folder(industry.seq, industry.name),
                companies=[TreeCompany(id=company.id, name=company.name, folder=folder(company.seq, company.name),
                                       aliases=company.aliases)
                           for company in data.companies if company.industry_name == industry.name]) for industry in data.industries]
            return [TreeRoot(won=won, folder=WON_FOLDERS[won], industries=industries) for won in CATEGORY_FOLDERS]
