"""正式卡片柜的只读项目、商品和资料列表。"""
from __future__ import annotations

from collections.abc import Iterable, Iterator
from hashlib import sha256
from itertools import islice

from sqlalchemy import ColumnElement, Select, and_, case, func, or_, select
from sqlalchemy.orm import Session, load_only

from app.db.models import (Batch, CatalogFile, CompanyIndustryMap, HistoryVersion, Industry, InspectionFinding, Link,
                           Oplog, Product, ProductRelation, ProductTag, Project, User)
from app.errors import AppError
from app.schemas.catalog import (AssetFinding, CatalogRevision, FileRow, FolderCount, HistoryRow, LogRow, ProductBrief, ProductDetail,
                                 ProjectDetail, ProjectFilters, ProjectLogPage, ProjectPage, ProjectRow, TagRow)
from app.services.ai.field_catalog import FIXED_FIELDS, fixed_fields
from app.services.auth.service import AuthService, LoginContext
from app.services.file_preview import can_preview
from app.services.nas import NasNotFound, NasPermissionDenied, Region
from app.services.oplog import OplogService
from app.services.preflight import FINAL_FOLDER, LEGACY_FINAL_FOLDER, PROCESS_FOLDER, REQUIRED, standard_folders
from app.services.thumbs.images import is_preview_image
from .bundles import DownloadBundles
from .locator import AssetLocator
from .media import MediaService, is_image


SHARED_IMAGE_CATEGORIES = ("03拍摄照片及视频", "05 详情页")


def shared_remix_image() -> ColumnElement[bool]:
    # 曾归属其他商品的主图也不能作为项目共享图使用。
    return CatalogFile.category.in_(SHARED_IMAGE_CATEGORIES) & CatalogFile.id.not_in(select(Product.file_id))


def _folder_category() -> ColumnElement[str]:
    # 旧版允许上传新名目录，但当时会将其中的资料记为 other。
    return case(
        (CatalogFile.rel_path.startswith(FINAL_FOLDER + "/"), FINAL_FOLDER),
        (CatalogFile.rel_path.startswith(PROCESS_FOLDER + "/"), PROCESS_FOLDER),
        else_=CatalogFile.category,
    )


class CatalogService:
    def __init__(self, auth: AuthService) -> None:
        self.auth = auth
        self.locator = AssetLocator(auth)
        self.media = MediaService(auth, self.locator)
        self.bundles = DownloadBundles(self)

    def url(self, link_id: str | None) -> str | None:
        return f"{self.auth.config.server.public_base_url.rstrip('/')}/l/{link_id}" if link_id else None

    @staticmethod
    def link_id(session: Session, kind: str, target_id: int) -> str | None:
        return session.scalar(select(Link.link_id).where(Link.kind == kind, Link.target_id == target_id))

    def authorize_project(self, project: Project, login: LoginContext, host: str, *, relocate: bool = False) -> list[str]:
        fs = self.auth.pool.get(login.session_id)
        paths = self.locator.paths
        try:
            return fs.list(paths.join(Region.FORMAL, project.current_path))
        except NasNotFound:
            if not relocate:
                raise
            with self.auth.database.session() as session:
                file_id = session.scalar(select(CatalogFile.id).where(CatalogFile.project_id == project.id,
                    CatalogFile.status.in_(("active", "voided", "replaced")),
                    CatalogFile.id.not_in(select(HistoryVersion.file_id).where(
                        HistoryVersion.project_id == project.id, HistoryVersion.expected_missing.is_(True)))
                ).order_by(CatalogFile.id).limit(1))
            if file_id is None:
                raise AppError("project_not_found", "项目位置不存在", 404) from None
            with self.media.open(file_id, login, host):
                pass
            with self.auth.database.session() as session:
                current = session.get(Project, project.id)
                return fs.list(paths.join(Region.FORMAL, current.current_path))

    @staticmethod
    def load_project(session: Session, project_id: int) -> Project:
        project = session.get(Project, project_id)
        if project is None or project.status != "active":
            raise AppError("project_not_found", "项目不存在或已移出正式列表", 404)
        return project

    @staticmethod
    def _industry(session: Session, project: Project) -> str:
        archived = (project.archive_review or {}).get("industry")
        row = session.get(Industry, project.industry_id) if project.industry_id is not None else None
        return str(archived or (row.name if row else ""))

    def _row(self, session: Session, project: Project) -> ProjectRow:
        return ProjectRow(id=project.id, project_code=project.project_code, project_name=project.project_name,
            company_name=project.company_name, source_company=(project.archive_review or {}).get("source_company"),
            industry_name=self._industry(session, project), won=project.won,
            status=project.status, ingested_at=project.ingested_at, link_url=self.url(self.link_id(session, "project", project.id)),
            products=session.scalar(select(func.count()).select_from(Product).where(
                Product.project_id == project.id, Product.status == "active")),
            files=session.scalar(select(func.count()).select_from(CatalogFile).where(
                CatalogFile.project_id == project.id, CatalogFile.status == "active")))

    @staticmethod
    def industry_name():
        registered = select(Industry.name).where(Industry.id == Project.industry_id).scalar_subquery()
        return func.coalesce(func.nullif(func.json_extract(Project.archive_review, "$.industry"), ""), registered, "")

    @staticmethod
    def company_matches(term):
        company = CompanyIndustryMap
        aliases = func.json_each(company.aliases).table_valued("value")
        alias_of_project = select(1).select_from(aliases).where(
            func.lower(aliases.c.value) == func.lower(Project.company_name)).correlate(company, Project).exists()
        alias_hit = select(1).select_from(aliases).where(
            func.instr(func.lower(aliases.c.value), term) > 0).correlate_except(aliases).exists()
        # 已归属的项目按原企业查别名。同名企业重新登记后，只对缺少企业 ID 的旧项目按名称匹配。
        legacy_match = and_(Project.company_id.is_(None), company.retired.is_(False),
                            or_(company.company_name.collate("NOCASE") == Project.company_name, alias_of_project))
        mapped = select(1).select_from(company).where(
            or_(company.id == Project.company_id, legacy_match),
            or_(func.instr(func.lower(company.company_name), term) > 0, alias_hit)).correlate_except(company).exists()
        source_company = func.json_extract(Project.archive_review, "$.source_company")
        return or_(func.instr(func.lower(Project.company_name), term) > 0, func.instr(func.lower(source_company), term) > 0, mapped)

    @classmethod
    def selection_query(cls, filters: ProjectFilters) -> Select[tuple[Project]]:
        sort = {"newest": Project.ingested_at.desc(), "oldest": Project.ingested_at.asc(),
                "name": Project.project_name.asc(), "code": Project.project_code.asc()}
        query = select(Project).where(Project.status == "active")
        if filters.only_with_products:
            query = query.where(select(Product.id).where(
                Product.project_id == Project.id, Product.status == "active").exists())
        if filters.won is not None:
            query = query.where(Project.won == filters.won)
        if term := filters.q.strip().lower():
            query = query.where(or_(func.instr(func.lower(Project.project_code), term) > 0,
                                    func.instr(func.lower(Project.project_name), term) > 0, cls.company_matches(term)))
        if company := filters.company.strip().lower():
            query = query.where(Project.company_id == company if company.isdecimal() else cls.company_matches(company))
        if industry := filters.industry.strip().lower():
            query = query.where(Project.industry_id == industry if industry.isdecimal()
                                else func.instr(func.lower(cls.industry_name()), industry) > 0)
        return query.order_by(sort[filters.sort], Project.id)

    def selection(self, session: Session, filters: ProjectFilters) -> list[Project]:
        return list(session.scalars(self.selection_query(filters)))

    def _visible_paths(self, projects: Iterable[Project], login: LoginContext, host: str) -> Iterator[tuple[int, str]]:
        for project in projects:
            try:
                self.authorize_project(project, login, host)
            except (NasNotFound, NasPermissionDenied):
                continue
            yield project.id, project.current_path

    def _rows_at_paths(self, session: Session, paths: list[tuple[int, str]]) -> list[ProjectRow]:
        return [self._row(session, row) for pid, path in paths
                if (row := session.get(Project, pid)) and row.status == "active" and row.current_path == path]

    def revision(self, login: LoginContext) -> CatalogRevision:
        with self.auth.database.session() as session:
            self.media._check_login(session, login)
            count, updated = session.execute(select(func.count(Project.id), func.max(Project.updated_at))
                                              .where(Project.status == "active")).one()
            token = sha256(f"{count}:{updated}".encode()).hexdigest()
            return CatalogRevision(revision=token)

    def recent(self, login: LoginContext, host: str) -> list[ProjectRow]:
        with self.auth.database.session() as session:
            self.media._check_login(session, login)
            query = self.selection_query(ProjectFilters()).options(load_only(Project.id, Project.current_path))
            candidates = session.scalars(query.execution_options(yield_per=32))
            visible = list(islice(self._visible_paths(candidates, login, host), 5))
        with self.auth.database.session() as session:
            self.media._check_login(session, login)
            return self._rows_at_paths(session, visible)

    def list(self, filters: ProjectFilters, login: LoginContext, host: str) -> ProjectPage:
        with self.auth.database.session() as session:
            self.media._check_login(session, login)
            matching = self.selection(session, filters)
        visible = list(self._visible_paths(matching, login, host))
        offset = (filters.page - 1) * filters.page_size
        with self.auth.database.session() as session:
            self.media._check_login(session, login)
            rows = self._rows_at_paths(session, visible[offset:offset + filters.page_size])
            OplogService(session).write(login.user.id, ",".join(login.user.roles), "查找项目", "project", None, None,
                                        {"filters": filters.model_dump(), "matches": len(visible)}, "成功", host)
            return ProjectPage(items=rows, total=len(visible), page=filters.page, page_size=filters.page_size)

    def _brief(self, session: Session, product: Product, related: list[int]) -> ProductBrief:
        link = self.link_id(session, "product", product.id)
        tags = list(session.scalars(select(ProductTag.value).where(ProductTag.product_id == product.id,
            ProductTag.confirmation_status == "confirmed_value", ProductTag.field_key.in_(("category", "color", "material", "style")),
            ProductTag.value != "").order_by(ProductTag.id)))
        return ProductBrief(id=product.id, file_id=product.file_id, product_code=product.product_code, display_name=product.display_name,
                            kind=product.kind, status=product.status, link_id=link, link_url=self.url(link),
                            related=related, tags=tags)

    def _project_read(self, project_id: int, login: LoginContext, host: str) -> tuple[Project, list[str]]:
        with self.auth.database.session() as session:
            self.media._check_login(session, login)
            project = self.load_project(session, project_id)
        return project, self.authorize_project(project, login, host, relocate=True)

    def _current_project(self, session: Session, authorized: Project, login: LoginContext, host: str) -> Project:
        project = self.load_project(session, authorized.id)
        if project.current_path != authorized.current_path:
            # 发布可能在两次读取之间切换到权限不同的 NAS 位置。
            self.authorize_project(project, login, host)
        return project

    @staticmethod
    def _log_page(session: Session, project_id: int, before_id: int | None = None) -> ProjectLogPage:
        batch_ids = select(Batch.id.cast(Oplog.object_id.type)).where(Batch.project_id == project_id)
        matches = or_((Oplog.object_type == "project") & (Oplog.object_id == str(project_id)),
                      (Oplog.object_type == "batch") & Oplog.object_id.in_(batch_ids))
        total = session.scalar(select(func.count()).select_from(Oplog).where(matches))
        query = select(Oplog, func.coalesce(User.display_name, User.username)).outerjoin(
            User, User.id == Oplog.user_id).where(matches)
        if before_id is not None:
            query = query.where(Oplog.id < before_id)
        rows = session.execute(query.order_by(Oplog.id.desc()).limit(101)).all()
        items = [LogRow(id=row.id, ts=row.ts, user=name or "系统", action=row.action, result=row.result)
                 for row, name in rows[:100]]
        return ProjectLogPage(total=total, items=items, next_before_id=items[-1].id if len(rows) > 100 else None)

    def project_logs(self, project_id: int, login: LoginContext, host: str, before_id: int) -> ProjectLogPage:
        authorized, _ = self._project_read(project_id, login, host)
        with self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN")
            self._current_project(session, authorized, login, host)
            self.auth.features.require(session, "catalog.browse", business=True)
            return self._log_page(session, project_id, before_id)

    def project(self, project_id: int, login: LoginContext, host: str) -> ProjectDetail:
        authorized, roots = self._project_read(project_id, login, host)
        with self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN")
            project = self.load_project(session, project_id)
            if project.current_path != authorized.current_path:
                roots = self.authorize_project(project, login, host)
            self.auth.features.require(session, "catalog.browse", business=True)
            products = list(session.scalars(select(Product).where(Product.project_id == project.id,
                Product.status == "active").order_by(Product.product_code)))
            ids = {row.id for row in products}
            relations: dict[int, list[int]] = {pid: [] for pid in ids}
            for row in session.scalars(select(ProductRelation).where(ProductRelation.set_product_id.in_(ids),
                    ProductRelation.item_product_id.in_(ids), ProductRelation.status == "active")):
                relations[row.set_product_id].append(row.item_product_id)
                relations[row.item_product_id].append(row.set_product_id)
            category = _folder_category()
            counts = dict(session.execute(select(category, func.count()).where(
                CatalogFile.project_id == project.id, CatalogFile.status == "active").group_by(category)).all())
            log_page = self._log_page(session, project.id)
            history = session.execute(select(HistoryVersion, CatalogFile.rel_path, CatalogFile.status)
                .join(CatalogFile, CatalogFile.id == HistoryVersion.file_id)
                .where(HistoryVersion.project_id == project.id).order_by(HistoryVersion.id.desc()))
            return ProjectDetail(project=self._row(session, project), folder_name=project.folder_name, code_source=project.code_source,
                link_id=self.link_id(session, "project", project.id),
                products_list=[self._brief(session, row, relations[row.id]) for row in products],
                folders=[FolderCount(name=name, count=counts.get(name, 0)) for name in standard_folders(roots)],
                history=[HistoryRow(id=row.id, file_id=row.file_id, old_rel_path=row.old_rel_path, new_rel_path=row.new_rel_path,
                                    can_preview=can_preview(path) and status in ("active", "replaced", "voided") and not row.expected_missing,
                                    reason=row.reason, created_at=row.created_at) for row, path, status in history],
                logs=log_page.items, log_total=log_page.total, log_next_before_id=log_page.next_before_id)

    def files(self, project_id: int, category: str | None, login: LoginContext, host: str) -> list[FileRow]:
        if category is not None and category not in [*REQUIRED, LEGACY_FINAL_FOLDER, "套装", "单品", "other"]:
            raise AppError("invalid_category", "资料夹不存在", 422)
        authorized, _ = self._project_read(project_id, login, host)
        with self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN")
            self._current_project(session, authorized, login, host)
            self.auth.features.require(session, "catalog.browse", business=True)
            folder_category = _folder_category()
            query = select(CatalogFile, shared_remix_image(), folder_category).where(CatalogFile.project_id == project_id, CatalogFile.status == "active")
            if category is not None:
                query = query.where(folder_category == category)
            result = []
            for row, shared, folder in session.execute(query.order_by(CatalogFile.rel_path)):
                name = row.rel_path.rsplit("/", 1)[-1]
                link = self.link_id(session, "file", row.id)
                result.append(FileRow(id=row.id, name=name, rel_path=row.rel_path, size=row.size, mtime=row.mtime,
                    status=row.status, category=folder, link_id=link, link_url=self.url(link), is_image=is_preview_image(name),
                    can_preview=can_preview(name),
                    remix_shared=bool(shared and row.fingerprint_kind == "full" and is_image(name))))
            return result

    def product(self, product_id: int, login: LoginContext, host: str) -> ProductDetail:
        file_id = self.media.main_image_id(product_id)
        with self.auth.database.session() as session:
            product = session.get(Product, product_id)
        authorized, _ = self._project_read(product.project_id, login, host)
        with self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN")
            project = self._current_project(session, authorized, login, host)
            self.auth.features.require(session, "catalog.browse", business=True)
            product = session.get(Product, product_id)
            if product is None or product.status != "active" or product.file_id != file_id:
                raise AppError("product_not_found", "商品不存在或已作废", 404)
            related = ProductRelation.item_product_id if product.kind == "set" else ProductRelation.set_product_id
            own = ProductRelation.set_product_id if product.kind == "set" else ProductRelation.item_product_id
            related_rows = list(session.scalars(select(Product).where(Product.project_id == project.id,
                Product.status == "active", Product.id.in_(select(related).where(own == product.id,
                    ProductRelation.status == "active"))).order_by(Product.product_code)))
            tags = {row.field_key: row for row in session.scalars(select(ProductTag).where(ProductTag.product_id == product_id))}
            order = [row.key for row in fixed_fields(session)]
            order.extend(key for key in FIXED_FIELDS if key not in order)
            tag_rows = []
            for key in order:
                tag = tags.get(key)
                confirmed = tag is not None and tag.confirmation_status == "confirmed_value"
                tag_rows.append(TagRow(key=key, label=FIXED_FIELDS[key], value=tag.value if confirmed else "",
                    terms=tag.terms if confirmed else [], source=tag.source if tag else "",
                    confirmation_status=tag.confirmation_status if tag else "pending"))
            link = self.link_id(session, "product", product_id)
            return ProductDetail(id=product.id, product_code=product.product_code, display_name=product.display_name,
                kind=product.kind, status=product.status, free_text=product.free_text, file_id=file_id, tags=tag_rows,
                related=[self._brief(session, row, []) for row in related_rows], project=self._row(session, project),
                product_link=link, project_link=self.link_id(session, "project", project.id),
                product_url=self.url(link), ingested_at=product.ingested_at)

    def findings(self, login: LoginContext) -> list[AssetFinding]:
        with self.auth.database.session() as session:
            self.media._check_login(session, login)
            if "admin" not in session.get(User, login.user.id).roles:
                raise AppError("forbidden", "只有管理员可以查看文件巡检记录", 403)
            rows = session.scalars(select(InspectionFinding).where(InspectionFinding.run_id.is_(None))
                                   .order_by(InspectionFinding.id.desc()).limit(100))
            return [AssetFinding(id=row.id, project_id=row.project_id, file_id=row.file_id, kind=row.kind,
                                  detail=row.detail, created_at=row.created_at) for row in rows]
