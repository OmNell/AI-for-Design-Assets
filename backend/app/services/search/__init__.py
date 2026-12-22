"""精确编号、快速匹配和自然语言检索入口。模型只能接收脱敏查询。"""
from __future__ import annotations

from importlib.resources import files
from itertools import islice
import json
import re
import time
from typing import Iterable
from uuid import uuid4

from sqlalchemy import Select, delete, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.db.models import Product, ProductRelation, ProductTag, Project, QueryCache, SearchClick, SearchLog
from app.errors import AppError
from app.tag_values import concrete_value, split_terms
from app.schemas.catalog import ProjectFilters
from app.schemas.search import ClickRequest, Conditions, SearchConditions, SearchHit, SearchProjectHit, SearchRequest, SearchResult
from app.services.ai.client import AiCallError, AiResponseFormatError
from app.services.ai.field_catalog import FIXED_FIELDS, fixed_fields
from app.services.ai.orchestrator import AiService
from app.services.auth.service import LoginContext
from app.services.catalog import CatalogService
from app.services.ingest import vectors
from app.services.nas import NasNotFound, NasPermissionDenied, NasUnavailable
from app.services.oplog import OplogService
from app.services.usage import record_search
from . import quick
from .indexes import active_products
from .channels import Cache
from .intent import PAPER_SIZE
from .plan import Plan, build_plan, literal_groups, summarize
from .scoring import Candidate
from .store import VectorStore
from .privacy import Redactor, credentials, redactor_for

QUICK_DIAGNOSTIC_LIMIT = 60

CODE = re.compile(r"(?=.*\d)[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*", re.ASCII)


class SearchService:
    def __init__(self, ai: AiService, catalog: CatalogService, store: VectorStore) -> None:
        self.ai, self.auth, self.catalog, self.store = ai, ai.auth, catalog, store
        self.snapshots = Cache(32_768, ttl=600)
        self.embeddings = Cache(256, ttl=3600)
        self.comparisons = Cache(32_768)

    def _redactor(self, session: Session) -> Redactor:
        return redactor_for(self.ai, session)

    def _credentials(self, session: Session) -> Iterable[str]:
        return credentials(self.ai, session)

    @staticmethod
    def _scrub_conditions(conditions: Conditions, redactor: Redactor, warnings: list[str] | None = None,
                          original: str = "") -> Conditions:
        def scrub(values: list[str], field: str = "") -> list[str]:
            result = []
            for value in values:
                clean = redactor.clean(value).strip()
                if not clean or len(clean) > 50 or "[已省略]" in clean:
                    continue
                # A4 等纸张规格外形与编号相同。只允许它们作为已脱敏的尺寸字段值。
                if CODE.fullmatch(clean) and clean not in original and not (field == "size" and PAPER_SIZE.fullmatch(clean)):
                    continue
                if clean not in result:
                    result.append(clean)
            return result
        fields = {key: terms for key, values in conditions.fields.items() if (terms := scrub(values, key))}
        lost = [FIXED_FIELDS[key] for key in conditions.required_fields if key not in fields]
        if lost and warnings is not None:
            warnings.append("未能可靠解析必选条件「" + "、".join(lost) + "」，请核对原话或改写查询")
        return Conditions(fields=fields, required_fields=[key for key in conditions.required_fields if key in fields],
                          keywords=scrub(conditions.keywords), exclude=scrub(conditions.exclude))

    def _understand(self, query: str, redactor: Redactor, warnings: list[str],
                    categories: set[str], owner: tuple[int, int]) -> tuple[Plan, str | None]:
        # 完整、可见的品类原词已有唯一解释，避免模型将其误拆成主体与用途。
        # 带颜色、否定、偏好或类型的组合仍按完整语句解析。后续仍进行向量召回和本地评分。
        if query.casefold() in categories:
            literal = literal_groups(query, categories)
            if len(literal) == 1 and len(literal[0].rules) == 1 and literal[0].must:
                rule = literal[0].must[0]
                if rule.field == "category" and rule.span == query:
                    return summarize(literal, Conditions()), None
        with self.auth.database.session() as session:
            config = self.ai.settings._effective(session)
            fields = [{"key": row.key, "label": row.label, "hint": redactor.clean(row.hint), "version": row.version}
                      for row in fixed_fields(session)]
            prompts = [vectors.text_hash(files("app").joinpath("prompts", name).read_text(encoding="utf-8"))
                       for name in ("query_understanding.txt",)]
            signature = ["search-plan-v21", owner, sorted(categories), self.auth.config.ai_mode, query, config.search_query_model,
                         config.base_url, config.model_text_version, fields, prompts]
            key = vectors.text_hash(json.dumps(signature, ensure_ascii=False, sort_keys=True))
            cached = session.get(QueryCache, key)
            cached_conditions = cached.conditions if cached else None
        try:
            if cached_conditions is not None:
                parsed = Plan.model_validate(cached_conditions)
            else:
                client = self.ai.client()
                if (client.config.search_query_model, client.config.model_text_version, client.config.base_url) != (
                    config.search_query_model, config.model_text_version, config.base_url
                ):
                    raise AiCallError("查询模型配置已变化")
                parsed = Plan.model_validate_json(client.search_chat("query", {"query": query, "fields": fields}))
            # 旧响应的必选项被脱敏移除时，不能默默转换成只含其他条件的分组。
            if not parsed.groups and parsed.required_fields:
                self._scrub_conditions(parsed.summary(), redactor, warnings)
                if warnings:
                    return Plan(), None
            plan, _ = build_plan(query, parsed, categories)
            if any(redactor.clean(r.span) != r.span for g in plan.groups for r in g.rules):
                warnings.append("部分原文无法安全核验，请单独使用编号查询或改写条件")
                return Plan(), None
            safe = self._scrub_conditions(plan.summary(), redactor, warnings, query)
            plan = plan.model_copy(update=safe.model_dump())
            if warnings or not plan.groups or parsed.unresolved_spans:
                # 仅缓存通过校验的规范化计划，按会话与可用原词隔离。
                return plan, None
        except (AiCallError, ValueError) as exc:
            if cached_conditions is not None:
                self._invalidate(key)
            if isinstance(exc, (AiResponseFormatError, ValueError)):
                warnings.append("AI 返回的查询条件未通过校验，已按原话在本地解析")
            else:
                warnings.append("AI 查询解释未完成，已按原话在本地解析")
            plan, _ = build_plan(query, None, categories)
            safe = self._scrub_conditions(plan.summary(), redactor, warnings, query)
            return plan.model_copy(update=safe.model_dump()), None
        if cached_conditions is None:
            with self.auth.database.session() as session:
                session.execute(insert(QueryCache).values(key=key, conditions=plan.model_dump()).on_conflict_do_nothing())
        return plan, key

    def _invalidate(self, key: str) -> None:
        with self.auth.database.session() as session:
            session.execute(delete(QueryCache).where(QueryCache.key == key))

    def _scope(self, body: SearchRequest, query: str = "") -> Select[tuple[Project]]:
        filters = ProjectFilters(q=query, won=body.won, industry=body.industry, company=body.company)
        return self.catalog.selection_query(filters).where(Project.current_path != "")

    @staticmethod
    def _exact_ids(session: Session, code: str) -> tuple[int | None, int | None]:
        return (
            session.scalar(select(Project.id).where(Project.project_code.collate("NOCASE") == code)),
            session.scalar(select(Product.id).where(Product.product_code.collate("NOCASE") == code)),
        )

    @staticmethod
    def _candidates(session: Session, products: dict[int, Product]) -> dict[int, Candidate]:
        candidates = {row.id: Candidate(row.id, row.display_name, row.free_text, {}, {}) for row in products.values()}
        ids = list(products)
        for offset in range(0, len(ids), 400):
            for tag in session.scalars(select(ProductTag).where(ProductTag.product_id.in_(ids[offset:offset + 400]),
                    ProductTag.confirmation_status == "confirmed_value")):
                if tag.field_key in FIXED_FIELDS and (value := concrete_value(tag.value).strip()):
                    candidates[tag.product_id].tags[tag.field_key] = value
                    candidates[tag.product_id].terms[tag.field_key] = split_terms(value)
        return candidates

    def _authorized(self, product: Product, login: LoginContext) -> bool:
        try:
            if self.catalog.media.main_image_id(product.id) != product.file_id:
                return False
            self.catalog.media.authorize_main_image(product.file_id, login)
            return True
        except (NasPermissionDenied, NasNotFound, NasUnavailable):
            return False
        except AppError as error:
            if error.status_code == 401:
                raise
            return False

    def _project_hits(self, rows: Iterable[tuple[Project, str | None, bool]], login: LoginContext, host: str,
                      candidate_codes: list[str] | None = None) -> tuple[list[SearchProjectHit], bool]:
        visible: list[SearchProjectHit] = []
        denied = False
        selected = candidate_codes if candidate_codes is not None else visible
        limit = QUICK_DIAGNOSTIC_LIMIT if candidate_codes is not None else 5
        for row, reason, partial in rows:
            if len(selected) >= limit:
                break
            try:
                self.catalog.authorize_project(row, login, host)
            except (NasPermissionDenied, NasNotFound, NasUnavailable):
                denied = True
                continue
            with self.auth.database.session() as session:
                current = session.get(Project, row.id)
                if (current and current.status == "active"
                        and (row.current_path, row.asset_version) == (current.current_path, current.asset_version)):
                    if len(visible) < 5:
                        visible.append(SearchProjectHit(**self.catalog._row(session, current).model_dump(), reason=reason, partial=partial))
                    if candidate_codes is not None:
                        candidate_codes.append(current.project_code)
        return visible, denied

    def _quick_hits(self, ids: list[int], products: dict[int, Product], candidates: dict[int, Candidate],
              lexical_scores: dict[int, tuple[float, list[str], float]],
              reasons: dict[int, str], projects: dict[int, Project], login: LoginContext, limit: int,
              candidate_codes: list[str] | None = None) -> tuple[list[SearchHit], set[int]]:
        results: list[SearchHit] = []
        denied: set[int] = set()
        selected = candidate_codes if candidate_codes is not None else results
        target = QUICK_DIAGNOSTIC_LIMIT if candidate_codes is not None else limit
        with self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN")
            for pid in ids:
                if len(selected) >= target:
                    break
                product, candidate = products[pid], candidates[pid]
                if not self._authorized(product, login):
                    denied.add(pid)
                    continue
                project = session.get(Project, product.project_id)
                before = projects[product.project_id]
                # 这一行的标签、向量和关系必须来自同一资产版本。
                if (project is None or project.status != "active"
                        or (project.asset_version, project.current_path) != (before.asset_version, before.current_path)):
                    denied.add(pid)
                    continue
                if candidate_codes is not None:
                    candidate_codes.append(product.product_code)
                if len(results) >= limit:
                    continue
                left, right = ((ProductRelation.set_product_id, ProductRelation.item_product_id) if product.kind == "set"
                               else (ProductRelation.item_product_id, ProductRelation.set_product_id))
                related = list(session.scalars(active_products().where(
                    Product.project_id == project.id, Product.id.in_(select(right).where(left == pid,
                        ProductRelation.status == "active"))).order_by(Product.product_code)))
                visible = {row.id: row.display_name for row in related if self._authorized(row, login)}
                reason = reasons.get(pid)
                score, fields, relaxed = lexical_scores.get(pid, (0.0, [], 0.0))
                results.append(SearchHit(id=pid, file_id=product.file_id, project_id=project.id, product_code=product.product_code,
                    name=product.display_name, kind=product.kind, project_name=project.project_name,
                    project_code=project.project_code, company_name=project.company_name, won=project.won,
                    project_url=self.catalog.url(self.catalog.link_id(session, "project", project.id)),
                    url=self.catalog.url(self.catalog.link_id(session, "product", pid)), tags=candidate.tags,
                    related=list(visible.values()),
                    matches=fields, keyword_score=score or relaxed, similarity=None,
                    reason=reason or ("关键词匹配" if score or relaxed else "编号精确匹配")))
        return results, denied

    def search(self, body: SearchRequest, login: LoginContext, host: str) -> SearchResult:
        intent_id = body.intent_id or uuid4().hex
        with self.auth.database.session() as session:
            self.catalog.media._check_login(session, login)
            self.auth.features.require(session, f"search.{body.mode}", business=True)
            record_search(session, login.user.id, intent_id, body.mode, "pending")
        try:
            return self._execute_search(body, login, host, intent_id)
        except Exception:
            with self.auth.database.session() as session:
                record_search(session, login.user.id, intent_id, body.mode, "failed")
            raise

    def _execute_search(self, body: SearchRequest, login: LoginContext, host: str, intent_id: str) -> SearchResult:
        start = time.perf_counter()
        result, redactor = (self._quick_search(body, login, host) if body.mode == "quick"
                            else self._semantic_search(body, login, host))
        elapsed = round((time.perf_counter() - start) * 1000)
        with self.auth.database.session() as session:
            self.catalog.media._check_login(session, login)
            query = redactor.clean(body.query)
            parsed = result.conditions.model_dump()
            if body.mode == "quick" and query != body.query:
                # 先对原句脱敏，以免拆词时将凭据的值与前缀分离。
                _, sanitized = quick.parse(body.model_copy(update={"query": query.replace("[已省略]", " ")}))
                parsed = sanitized.model_dump()
            if body.mode == "semantic":
                parsed["v21"] = {
                    "intent_id": intent_id, "intent": result.intent, "mode": "manual" if body.focus else "auto",
                    "focus": [dict(field=i.field, required=i.required, value=redactor.clean(i.value)) for i in body.focus],
                    "weights": result.weights, "base_weights": result.base_weights,
                    "tiers": result.tiers, "channels": result.channels, "shown": len(result.products),
                    "candidates": sum(result.tiers.values()), "threshold": result.threshold,
                    "degraded": result.degraded, "core": redactor.clean(result.core), "version": result.scoring_version, "field_generation": result.field_generation,
                }
                parsed["groups"] = [g.model_dump() for g in result.groups]
            else:
                # 用同一检索意图关联已脱敏的词和看板回执，重试不重复计数。
                parsed["intent_id"] = intent_id
            log = SearchLog(user_id=login.user.id, query=query, parsed=parsed,
                            mode=result.mode, result_count=len(result.products) + len(result.projects),
                            duration_ms=elapsed, index_generation=result.index_generation,
                            ai_usage=[call.model_dump() for call in result.usage], warnings=result.warnings,
                            targets={"product": [row.id for row in result.products],
                                     "project": list(dict.fromkeys([*(row.id for row in result.projects),
                                                                   *(row.project_id for row in result.products)]))})
            record_search(session, login.user.id, intent_id, body.mode, "results" if log.result_count else "zero")
            session.add(log)
            session.flush()
            OplogService(session).write(login.user.id, ",".join(login.user.roles), "智能检索", "search", str(log.id),
                None, {"mode": log.mode, "results": log.result_count, "degraded": result.degraded,
                       "generation": result.index_generation}, "成功", host)
            log_id = log.id
        if result.snapshot and (snapshot := self.snapshots.get(result.snapshot)):
            snapshot.header.search_id = log_id
            snapshot.header.elapsed_ms = elapsed
        return result.model_copy(update={"search_id": log_id, "elapsed_ms": elapsed})

    def _quick_search(self, body: SearchRequest, login: LoginContext, host: str) -> tuple[SearchResult, Redactor]:
        query, conditions = quick.parse(body)
        words = conditions.keywords
        nas = self.auth.config.nas
        hits: list[SearchHit] = []
        project_hits: list[SearchProjectHit] = []
        exact = denied = False
        product_codes: list[str] | None = [] if body.include_candidates else None
        project_codes: list[str] | None = [] if body.include_candidates else None
        with self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN")
            self.catalog.media._check_login(session, login)
            redactor = Redactor([nas.host, nas.share, nas.root_path.strip("/"), nas.temp_path.strip("/"),
                                 nas.backup_path.strip("/"), nas.system_user, login.user.username,
                                 *self._credentials(session)])
            if words:
                projects = self._scope(body)
                scope = active_products().where(Product.project_id.in_(projects.with_only_columns(Project.id).order_by(None)))
                project_id, product_id = self._exact_ids(session, query)
                direct = project_id is not None or product_id is not None
                if direct:
                    project_rows = ((row, "编号精确匹配", False) for row in session.scalars(projects.where(Project.id == project_id)))
                    product_rows = [(row, 0, None) for row in session.scalars(scope.where(Product.id == product_id))]
                else:
                    project_rows = ((row, quick.explain(count, evidence, words)[0], count < len(words)) for row, count, evidence in
                        session.execute(quick.ranked_projects(projects, query, words).execution_options(yield_per=32)))
                    product_rows = session.execute(quick.ranked_products(scope, query, words).execution_options(yield_per=32))
                project_hits, denied = self._project_hits(project_rows, login, host, project_codes)
                # 分批补齐已匹配记录的卡片字段，避免为全库商品读取标签和 NAS 文件。
                ordered = iter(product_rows)
                selected = product_codes if product_codes is not None else hits
                target = QUICK_DIAGNOSTIC_LIMIT if product_codes is not None else body.limit
                while len(selected) < target and (page := list(islice(ordered, 32))):
                    products = {row.id: row for row, _, _ in page}
                    project_map = {row.id: row for row in session.scalars(select(Project).where(
                        Project.id.in_({item.project_id for item in products.values()})))}
                    candidates = self._candidates(session, products)
                    details = {row.id: quick.explain(count, evidence, words) if evidence is not None
                               else ("编号精确匹配", []) for row, count, evidence in page}
                    scores = {row.id: (float(count), details[row.id][1], 0.0) for row, count, _ in page}
                    visible, filtered = self._quick_hits(list(products), products, candidates, scores,
                        {pid: evidence[0] for pid, evidence in details.items()}, project_map, login,
                        body.limit - len(hits), product_codes)
                    for hit in visible:
                        hit.partial = not direct and scores[hit.id][0] < len(words)
                    hits.extend(visible)
                    denied = denied or bool(filtered)
                exact = direct and bool(hits or project_hits)
        if product_codes is None:
            product_codes = [row.product_code for row in hits]
        return SearchResult(search_id=0, mode="quick", products=hits, projects=project_hits, conditions=conditions,
            warnings=[], degraded=False, exact=exact, permission_filtered=denied, index_generation=None,
            candidate_codes=product_codes, keyword_candidates=0 if exact else len(product_codes),
            project_candidate_codes=project_codes if project_codes is not None else [row.project_code for row in project_hits],
            vector_candidates=0, keyword_candidate_codes=([] if exact else product_codes) if body.include_candidates else None,
            vector_candidate_codes=[] if body.include_candidates else None,
            field_labels=FIXED_FIELDS, usage=[], elapsed_ms=0), redactor

    def _semantic_search(self, body: SearchRequest, login: LoginContext, host: str):
        from .pipeline import run
        return run(self, body, login, host)

    def page(self, body, login, host):
        from .pages import read_page
        return read_page(self, body, login, host)

    def suggestions(self, login, field, q):
        from .pipeline import suggestions
        return suggestions(self, login, field, q)

    def click(self, body: ClickRequest, login: LoginContext, host: str) -> None:
        with self.auth.database.session() as session:
            self.catalog.media._check_login(session, login)
            log = session.get(SearchLog, body.search_id)
            if log is None or log.user_id != login.user.id or body.id not in log.targets.get(body.kind, []):
                raise AppError("search_target_missing", "找不到当前用户的检索结果", 404)
            session.add(SearchClick(search_id=log.id, user_id=login.user.id, target_kind=body.kind, target_id=body.id))
            OplogService(session).write(login.user.id, ",".join(login.user.roles), "打开检索结果", body.kind,
                                        str(body.id), None, {"search_id": log.id}, "成功", host)
