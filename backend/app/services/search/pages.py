"""当前会话的排序快照。分页只核对版本、访问权限和卡片，不运行检索或模型。"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from itertools import batched
from .engine import Match

from sqlalchemy import or_, select

from app.db.models import (CatalogFile, HistoryVersion, Link, Product, ProductRelation, Project,
                           SearchLog, SearchRevision)
from app.errors import AppError
from app.schemas.search import SearchHit, SearchResult
from app.services.ingest import vectors
from app.services.nas import NasNotFound, NasPermissionDenied, NasUnavailable, Region
from app.services.oplog import OplogService
from .channels import BATCH
from . import field_index, policy
from .indexes import active_products

BANDS = (90, 70, 50, 30)


def band(score):
    return next((n for n in BANDS if score >= n), None)


def stale():
    return AppError("search_expired", "检索结果已过期或权限已变化，请重新搜索", 409)


def version(service, session):
    model = vectors.formal_model(service.ai, session)
    config = service.ai.settings._effective(session)
    return (session.scalar(select(SearchRevision.revision)), model, field_index.active_generation(session, model),
            config.search_query_model, config.model_text_version, config.base_url, policy.VERSION)


def readable(service, session, login, ids):
    """与正式主图授权相同的路径规则。批量取文件和历史位置，每个主图都用当前 NAS 会话验证。"""
    if not ids:
        return set()
    media = service.catalog.media
    media._check_login(session, login)
    fs = service.auth.pool.get(login.session_id)
    allowed = set()
    for batch in batched(sorted(set(ids)), BATCH):
        files = session.execute(active_products().where(Product.id.in_(batch)).with_only_columns(
            Product.id, Project.current_path, CatalogFile.id, CatalogFile.physical_rel_path, CatalogFile.rel_path)).all()
        history = {row.file_id: row for row in session.scalars(select(HistoryVersion).where(
            HistoryVersion.file_id.in_([row[2] for row in files])).order_by(HistoryVersion.id))}
        for pid, path, fid, physical, relative in files:
            old = history.get(fid)
            if not path or old and old.expected_missing:
                continue
            try:
                location = media.locator.paths.join(Region.FORMAL, path, physical or (old.new_rel_path if old else relative))
                with fs.open_read(location) as stream:
                    stream.read(1)
                allowed.add(pid)
            except (NasPermissionDenied, NasNotFound, NasUnavailable):
                continue
    return allowed


@dataclass(slots=True)
class Row:
    pid: int
    code: str
    match: Match
    sources: list[str]
    similarity: float | None

    def order(self):
        return (-self.match.score, *(-v for v in self.match.tie), self.code, self.pid)


@dataclass(slots=True)
class Snapshot:
    owner: tuple[int, int]
    revision: tuple
    rows: list[Row]
    header: SearchResult
    dependencies: set[int]

    def render(self, service, login, threshold, offset, limit, *, initial=False):
        total = sum(self.header.tiers[str(b)] for b in BANDS if b >= threshold)
        selected = self.rows[offset:min(offset + limit, total)]
        ids = [r.pid for r in selected]
        with service.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN")
            service.catalog.media._check_login(session, login)
            service.auth.features.require(session, "search.semantic", business=True)
            if self.revision != version(service, session):
                raise stale()
            check = self.dependencies if not initial else {pid for row in selected for pid in (row.pid, *row.match.member_ids)}
            if check != readable(service, session, login, check):
                raise stale()
            products = {p.id: p for p in session.scalars(active_products().where(Product.id.in_(ids)))}
            project_ids = {p.project_id for p in products.values()}
            projects = {p.id: p for p in session.scalars(select(Project).where(Project.id.in_(project_ids)))}
            if len(products) != len(ids):
                raise stale()
            candidates = service._candidates(session, products)
            links = {(x.kind, x.target_id): service.catalog.url(x.link_id) for x in session.scalars(
                select(Link).where(or_((Link.kind == "project") & Link.target_id.in_(project_ids),
                                       (Link.kind == "product") & Link.target_id.in_(ids))))}
            edges = defaultdict(list)
            for sid, mid in session.execute(select(ProductRelation.set_product_id, ProductRelation.item_product_id)
                    .where(ProductRelation.status == "active", or_(ProductRelation.set_product_id.in_(ids),
                                                                    ProductRelation.item_product_id.in_(ids)))):
                if sid in products and products[sid].kind == "set":
                    edges[sid].append(mid)
                if mid in products and products[mid].kind == "item":
                    edges[mid].append(sid)
            neighbors = {pid for related in edges.values() for pid in related}
            visible = readable(service, session, login, neighbors - self.dependencies) | (neighbors & self.dependencies)
            # 卡片上的关联名称也属于快照依赖。下次追加前需复核之前已经展示的关联。
            self.dependencies.update(visible)
            related = {p.id: p for p in session.scalars(active_products().where(Product.id.in_(visible)))}
            hits = []
            for row in selected:
                p, m = products[row.pid], row.match
                project = projects[p.project_id]
                names = {mid: related[mid].display_name for mid in sorted(edges[p.id]) if mid in related
                         and related[mid].kind != p.kind and related[mid].project_id == p.project_id}
                if not set(m.member_ids).issubset(names):
                    raise stale()
                reason = m.reason
                if m.match_type == "containing_set":
                    reason = "包含已匹配的" + "、".join(f"「{names[mid]}」" for mid in m.member_ids)
                hits.append(SearchHit(id=p.id, file_id=p.file_id, project_id=project.id, product_code=p.product_code,
                    name=p.display_name, kind=p.kind, project_name=project.project_name,
                    project_code=project.project_code, company_name=project.company_name, won=project.won,
                    project_url=links.get(("project", project.id)), url=links.get(("product", p.id)),
                    tags=candidates[p.id].tags, related=list(names.values()), match_type=m.match_type,
                    matches=list(dict.fromkeys(d["field"] for d in m.details if d["evidence"] and d["score"] > 0)),
                    keyword_score=0, similarity=row.similarity, reason=reason,
                    score=m.score, details=m.details, caps=m.caps, sources=row.sources))
            if not initial:
                for item in self.header.projects:
                    project = session.get(Project, item.id)
                    if not project or project.status != "active":
                        raise stale()
                    try:
                        service.catalog.authorize_project(project, login, "")
                    except (NasPermissionDenied, NasNotFound, NasUnavailable):
                        raise stale() from None
        # 不传播未在此页展示的诊断编号。
        extra = {} if initial else dict(project_candidate_codes=[], candidate_codes=[],
                                        keyword_candidate_codes=None, vector_candidate_codes=None, usage=[])
        return self.header.model_copy(update=dict(products=hits, total=total, threshold=threshold,
                                                  has_more=offset + len(hits) < total, **extra))


def read_page(service, body, login, host):
    snap = service.snapshots.get(body.snapshot)
    if snap is None or snap.owner != (login.user.id, login.session_id) or not snap.header.search_id:
        raise stale()
    result = snap.render(service, login, body.threshold, body.offset, body.limit)
    with service.auth.database.session() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        service.catalog.media._check_login(session, login)
        if version(service, session) != snap.revision:
            raise stale()
        log = session.get(SearchLog, result.search_id)
        if not log or log.user_id != login.user.id:
            raise stale()
        targets = log.targets
        log.targets = {key: list(dict.fromkeys([*targets.get(key, []), *values])) for key, values in (
            ("product", [r.id for r in result.products]), ("project", [r.project_id for r in result.products]))}
        info = dict(log.parsed["v21"])
        info["expanded"] = sorted(set(info.get("expanded", [])) | {body.threshold}, reverse=True)
        info["shown"] = len(log.targets["product"])
        log.parsed = {**log.parsed, "v21": info}
        OplogService(session).write(login.user.id, ",".join(login.user.roles), "查看检索分档", "search",
            str(log.id), None, {"threshold": body.threshold, "offset": body.offset, "count": len(result.products)},
            "成功", host)
    return result
