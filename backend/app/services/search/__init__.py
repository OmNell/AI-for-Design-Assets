"""精确编号、关键词与向量混合检索。仅向模型发送授权的脱敏候选。"""
from __future__ import annotations

from collections.abc import Callable
from importlib.resources import files
from itertools import islice
import json
import re
import time
from typing import Iterable
from uuid import uuid4

from sqlalchemy import Select, delete, func, or_, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.db.models import CompanyIndustryMap, Product, ProductRelation, ProductTag, Project, QueryCache, SearchClick, SearchLog, Setting, User
from app.errors import AppError
from app.tag_values import concrete_value, split_terms
from app.schemas.catalog import ProjectFilters
from app.schemas.search import ClickRequest, Conditions, SearchConditions, SearchGroup, SearchHit, SearchProjectHit, SearchRequest, SearchResult
from app.services.ai.client import AiCallError, AiResponseFormatError, collect_search_usage
from app.services.ai.field_catalog import FIXED_FIELDS, fixed_fields
from app.services.ai.orchestrator import AiService
from app.services.auth.service import LoginContext
from app.services.catalog import CatalogService
from app.services.ingest import vectors
from app.services.jobs import JobFailure
from app.services.nas import NasNotFound, NasPermissionDenied, NasUnavailable
from app.services.oplog import OplogService
from app.services.usage import record_search
from . import quick
from .indexes import active_products, inputs_for
from .evidence import Review, direct_check, evaluate, evidence, expandable, proof, related_group, related_refs
from .intent import PAPER_SIZE, STRICT_SCOPE
from .plan import Plan, build_plan, literal_groups, summarize
from .recall import Pool, collect
from .scoring import Candidate, category_terms
from .store import VectorStore

CANDIDATE_LIMIT = 60

CODE = re.compile(r"(?=.*\d)[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*", re.ASCII)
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
        cleaned = PRIVATE_PATTERN.sub("[已省略]", text)
        cleaned = self.codes.sub("[已省略]", cleaned)
        return self.pattern.sub("[已省略]", cleaned) if self.pattern else cleaned


class SearchService:
    def __init__(self, ai: AiService, catalog: CatalogService, store: VectorStore) -> None:
        self.ai, self.auth, self.catalog, self.store = ai, ai.auth, catalog, store

    def _redactor(self, session: Session) -> Redactor:
        nas = self.auth.config.nas
        words = [nas.host, nas.share, nas.root_path.strip("/"), nas.temp_path.strip("/"), nas.backup_path.strip("/"), nas.system_user]
        words.extend(session.scalars(select(User.username)))
        codes = []
        for code, name, source in session.execute(
            select(Project.project_code, Project.company_name, Project.archive_review["source_company"].as_string())
        ):
            codes.append(code)
            words.extend([name, source or ""])
        for row in session.scalars(select(CompanyIndustryMap)):
            words.extend([row.company_name, *row.aliases])
        # 当前外部密钥若被粘贴到查询输入，也不进入日志或其它请求体。
        return Redactor([*words, *self._credentials(session)], codes)

    def _credentials(self, session: Session) -> Iterable[str]:
        from app.services.crypto import CryptoError
        config = self.auth.config.ai
        yield config.search.rerank_env_secret()
        setting = session.scalar(select(Setting.value).where(Setting.key == "ai"))
        stored = setting.get("api_key_enc") if isinstance(setting, dict) else None
        for encrypted in (stored, config.api_key_enc.get_secret_value()):
            if isinstance(encrypted, str) and encrypted:
                yield encrypted
                try:
                    yield self.ai.cipher.decrypt(encrypted)
                except CryptoError:
                    pass
        for user in self.auth.config.dev_users if self.auth.config.mode == "dev" else []:
            yield user.password.get_secret_value()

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
                    categories: set[str]) -> tuple[Plan, str | None]:
        # 完整、可见的品类原词已有唯一解释，避免模型将其误拆成主体与用途。
        # 带颜色、否定、偏好或类型的组合仍按完整语句解析。后续向量召回和模型核验不变。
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
                       for name in ("query_understanding.txt", "ranking.txt")]
            signature = ["evidence-groups-v3", self.auth.config.ai_mode, query, config.search_query_model,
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
            plan, complete = build_plan(query, parsed, categories)
            if any(redactor.clean(r.span) != r.span for g in plan.groups for r in g.rules):
                warnings.append("部分原文无法安全核验，请单独使用编号查询或改写条件")
                return Plan(), None
            safe = self._scrub_conditions(plan.summary(), redactor, warnings, query)
            plan = Plan(**safe.model_dump(), groups=plan.groups)
            if warnings or not complete or not plan.same_requirements(parsed):
                # 缓存不包含推断的库内品类、删减过的解释或未验证的旧版响应。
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
            return Plan(**safe.model_dump(), groups=plan.groups), None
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

    def _semantic_snapshot(self, body: SearchRequest, login: LoginContext):
        with self.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN")
            self.catalog.media._check_login(session, login)
            redactor = self._redactor(session)
            exact_project, exact_product = self._exact_ids(session, body.query)
            exact = bool(exact_project or exact_product or (CODE.fullmatch(body.query) and not PAPER_SIZE.fullmatch(body.query)))
            scope = self._scope(body)
            if exact:
                matched_projects = list(session.scalars(scope.where(Project.id == exact_project)))
            elif len(body.query) <= 120:
                matched_projects = list(session.scalars(self._scope(body, body.query)))
            else:
                matched_projects = []
            project_map = {row.id: row for row in session.scalars(scope)}
            statement = active_products().where(Product.project_id.in_(scope.with_only_columns(Project.id).order_by(None)))
            if exact:
                statement = statement.where(Product.id == (exact_product or -1))
            elif codes := [c.lower() for c in redactor.codes.findall(body.query)]:
                # 混合编号只作为本地范围。编号不存在时不扩大到全库。
                statement = statement.where(or_(func.lower(Product.product_code).in_(codes),
                                                func.lower(Project.project_code).in_(codes)))
            products = {row.id: row for row in session.scalars(statement)}
            candidates = self._candidates(session, products)
            model = vectors.formal_model(self.ai, session) if not exact else None
            dimension = vectors.dimension_for(session, model) if model else None
            digests = {pid: vectors.text_hash(text) for pid, text in
                       inputs_for(self.ai, session, list(products.values())).items()} if model else {}
            return exact, matched_projects, project_map, products, candidates, redactor, model, dimension, digests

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
        limit = CANDIDATE_LIMIT if candidate_codes is not None else 5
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

    def _vectors(self, query: str, model: vectors.Model | None, dimension: int | None,
                 digests: dict[int, str], warnings: list[str]):
        if model is None:
            warnings.append("正式向量索引尚未建立，已使用关键词检索")
            return {}, None
        try:
            if dimension is None:
                raise ValueError("正式向量维度未登记")
            embedding = vectors.client_for(self.ai, model).embed(query, None)
            with self.auth.database.session() as session:
                session.connection().exec_driver_sql("BEGIN")
                if vectors.formal_model(self.ai, session) != model:
                    warnings.append("检索期间正式索引已切换，已使用关键词检索")
                    return {}, None
                matches, _ = self.store.top(session, model, dimension, embedding, digests, len(digests))
            return {pid: score for pid, score in matches if score >= 0.45}, model.generation
        except (AiCallError, JobFailure, DBAPIError, KeyError, ValueError, TypeError, OverflowError):
            warnings.append("正式向量模型暂不可用或维度错误，已使用关键词检索")
            return {}, model.generation

    def _relations(self, products: dict[int, Product], plan: Plan, accessible: Callable[[int], bool]) -> dict[int, list[int]]:
        if not any(r.target != "product" for g in plan.groups for r in g.rules):
            return {}
        sets = [p.id for p in products.values() if p.kind == "set"]
        members: dict[int, list[int]] = {}
        with self.auth.database.session() as session:
            for offset in range(0, len(sets), 400):
                statement = select(ProductRelation.set_product_id, ProductRelation.item_product_id).where(
                    ProductRelation.set_product_id.in_(sets[offset:offset+400]), ProductRelation.status == "active"
                ).order_by(ProductRelation.item_product_id)
                for pid, mid in session.execute(statement):
                    if (mid in products and products[mid].kind == "item"
                            and products[mid].project_id == products[pid].project_id
                            and accessible(pid) and accessible(mid)):
                        members.setdefault(pid, []).append(mid)
        return members

    def _containing_sets(self, items: list[int], products: dict[int, Product]) -> dict[int, list[int]]:
        """只反查已核验单品的上级。先限制在本次快照，展示前再核对关系与两端权限。"""
        if not items:
            return {}
        statement = select(ProductRelation.item_product_id, ProductRelation.set_product_id).where(
            ProductRelation.item_product_id.in_(items), ProductRelation.status == "active"
        ).order_by(ProductRelation.set_product_id)
        parents: dict[int, list[int]] = {}
        with self.auth.database.session() as session:
            for mid, pid in session.execute(statement):
                if (pid in products and products[pid].kind == "set"
                        and products[pid].project_id == products[mid].project_id):
                    parents.setdefault(mid, []).append(pid)
        # 跟随已匹配单品的排序。同一套装最多出现一次，可列出多个已匹配的成员。
        containing: dict[int, list[int]] = {}
        for mid in items:
            for pid in parents.get(mid, []):
                containing.setdefault(pid, []).append(mid)
        return containing

    def _current(self, ids: list[int], products: dict[int, Product], projects: dict[int, Project],
                 members: dict[int, list[int]], login: LoginContext) -> list[int]:
        """在每次向外发送以及响应用户前，复核候选和证据依赖的权限与版本。"""
        if not ids:
            return []
        visible = []
        with self.auth.database.session() as session:
            self.catalog.media._check_login(session, login)
            dependencies = {mid for pid in ids for mid in members.get(pid, [])}
            live = {}
            for pid in set(ids) | dependencies:
                row = products[pid]
                before = projects[row.project_id]
                current = session.get(Project, row.project_id)
                live[pid] = (current is not None and current.status == "active"
                             and (before.asset_version, before.current_path) == (current.asset_version, current.current_path)
                             and self._authorized(row, login))
            pairs = set()
            if dependencies:
                pairs = set(session.execute(select(ProductRelation.set_product_id, ProductRelation.item_product_id)
                            .where(ProductRelation.set_product_id.in_(ids), ProductRelation.status == "active")).tuples())
            for pid in ids:
                if live[pid] and all(live[mid] and (pid, mid) in pairs for mid in members.get(pid, [])):
                    visible.append(pid)
        return visible

    def _rank(self, pool: Pool, candidates: dict[int, Candidate], products: dict[int, Product],
              members: dict[int, list[int]], query: str, effective: str, plan: Plan,
              local_groups: list[SearchGroup], redactor: Redactor, warnings: list[str],
              current: Callable[[list[int]], list[int]]) -> tuple[list[int], Review]:
        client = self.ai.client()
        ids = current(pool.shortlist)
        rows = {}
        for pid in ids:
            lines = evidence(candidates[pid], products[pid].kind, redactor.clean)
            for i, mid in enumerate(members.get(pid, []), 1):
                lines.extend(evidence(candidates[mid], products[mid].kind, redactor.clean, i))
            rows[pid] = lines
        if len(ids) > 24 and client.rerank_available:
            documents = ["\n".join(f"{owner} {key} {value}" for owner, key, value in rows[pid]) for pid in ids]
            try:
                ranking = client.search_rerank(effective, documents)
                ids = pool.compress([ids[i-1] for i in ranking])
            except AiCallError:
                warnings.append("专用重排不可用，已跳过压缩并继续核验")
            ids = current(ids)
        # 只保留完整证据，不截取半个条件或半件商品。
        selected, remaining = [], 48_000
        for pid in ids:
            length = len(json.dumps(rows[pid], ensure_ascii=False))
            if length <= remaining:
                selected.append(pid)
                remaining -= length
        if len(selected) < len(ids):
            warnings.append("部分候选资料超过本次核验上限，未直接展示")
        if not selected:
            return [], Review(status="partial" if ids else "no_candidates", outcomes=dict.fromkeys(ids, "unreviewed"))

        def verify(task: str, batch: list[int]) -> Review:
            payload = [{"index": i, "evidence": dict(enumerate(rows[pid], 1))}
                       for i, pid in enumerate(batch, 1)]
            compact = len(batch) > 20
            request = {"query": query, "groups": [g.model_dump() for g in plan.groups],
                       "candidates": payload, "compact": compact}
            if effective != query:
                request["edited_query"] = effective
            allow_related = related_group(plan.groups, effective)
            if allow_related is not None:
                request["related_group"] = allow_related
                subject = plan.groups[0].must[0]
                request["related_refs"] = {i: refs for i, pid in enumerate(batch, 1)
                                           if (refs := related_refs(subject, rows[pid]))}
            return evaluate(client.search_chat(task, request), payload, plan.groups, compact, batch, allow_related,
                            category_hints=tuple(plan.fields.get("category", [])))

        try:
            review = verify("rank", selected)
        except (ValueError, AiCallError) as exc:
            if isinstance(exc, (AiResponseFormatError, ValueError)):
                warnings.append("AI 返回的商品核验结果无效，仅展示本地能确认全部要求的商品")
            else:
                warnings.append("AI 核验未完成，仅展示本地能确认全部要求的商品")
            review = Review(status="local")
            by_id = {g.id: g for g in local_groups}
            for pid in selected:
                check = direct_check(1, rows[pid], local_groups)
                if check.decision == "pass" and (reason := proof(check, by_id[check.group], rows[pid])):
                    review.reasons[pid] = reason
                    review.groups[pid] = check.group
            review.outcomes = {pid: "local" if pid in review.reasons else "unreviewed" for pid in ids}
            return selected, review
        if review.intent_issue:
            warnings.append("两次理解存在分歧，已暂停展示商品，请核对搜索条件后重试")
        if review.disputed and client.review_available and (batch := current(review.disputed)):
            try:
                extra = verify("review", batch)
                if extra.intent_issue:
                    warnings.append("复核发现条件理解存在分歧，请核对搜索条件后重试")
                    return selected, Review(status="uncertain", intent_issue=True, outcomes=dict.fromkeys(ids, "unreviewed"))
                review.reasons.update(extra.reasons)
                review.groups.update(extra.groups)
                review.outcomes.update(extra.outcomes)
                if not review.counts["unreviewed"]:
                    review.status = "uncertain" if review.counts["unknown"] and not review.reasons else "verified"
            except (ValueError, AiCallError):
                warnings.append("额外复核未完成，已保留通过首次核验的结果")
        elif review.questions and client.category_check_available and (batch := current(list(review.questions))):
            # 只发送脱敏后的品类对。模型无法补造颜色、成员、证据行号或重新选入已拒绝的商品。
            pairs = [{"index": i, "requested": review.questions[pid].subject,
                      "actual": review.questions[pid].category} for i, pid in enumerate(batch, 1)]
            try:
                review.apply_categories(batch, client.search_chat("category", {"pairs": pairs}))
            except (ValueError, AiCallError):
                warnings.append("部分品类关系未能核实，已保留其他通过核验的结果")
        if len(selected) < len(ids):
            for pid in ids:
                review.outcomes.setdefault(pid, "unreviewed")
            review.status = "partial"
        return selected, review

    def _hits(self, ids: list[int], products: dict[int, Product], candidates: dict[int, Candidate],
              lexical_scores: dict[int, tuple[float, list[str], float]], similarities: dict[int, float],
              reasons: dict[int, str], projects: dict[int, Project], login: LoginContext, limit: int,
              candidate_codes: list[str] | None = None, *, containing: dict[int, list[int]] | None = None,
              related_ids: set[int] | None = None,
              members: dict[int, list[int]] | None = None) -> tuple[list[SearchHit], set[int]]:
        results: list[SearchHit] = []
        denied: set[int] = set()
        selected = candidate_codes if candidate_codes is not None else results
        target = CANDIDATE_LIMIT if candidate_codes is not None else limit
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
                # 显式成员查询的理由可能包含成员资料，最终组装时也要复核所有送审依赖。
                if members and any(mid not in visible for mid in members.get(pid, [])):
                    denied.add(pid)
                    continue
                match_type = "related" if related_ids and pid in related_ids else "direct"
                reason = reasons.get(pid)
                if containing and pid in containing:
                    names = [visible[mid] for mid in containing[pid] if mid in visible]
                    if not names:
                        denied.add(pid)
                        continue
                    match_type = "containing_set"
                    reason = "包含已匹配的" + "、".join(f"「{name}」" for name in names)
                score, fields, relaxed = lexical_scores.get(pid, (0.0, [], 0.0))
                results.append(SearchHit(id=pid, file_id=product.file_id, project_id=project.id, product_code=product.product_code,
                    name=product.display_name, kind=product.kind, project_name=project.project_name,
                    project_code=project.project_code, company_name=project.company_name, won=project.won,
                    project_url=self.catalog.url(self.catalog.link_id(session, "project", project.id)),
                    url=self.catalog.url(self.catalog.link_id(session, "product", pid)), tags=candidate.tags,
                    related=list(visible.values()), match_type=match_type,
                    matches=fields, keyword_score=score or relaxed, similarity=similarities.get(pid),
                    reason=reason or ("关键词匹配" if score or relaxed else "语义相近" if pid in similarities else "编号精确匹配")))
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
                parsed["groups"] = [g.model_dump() for g in result.groups]
                parsed["verification"] = {"status": result.verification_status, "counts": result.verification_counts,
                                          "keywords": result.keyword_candidates, "vectors": result.vector_candidates,
                                          "candidates": len(result.candidate_codes), "products": len(result.products),
                                          "projects": len(result.projects)}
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
            return result.model_copy(update={"search_id": log.id, "elapsed_ms": elapsed})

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
                target = CANDIDATE_LIMIT if product_codes is not None else body.limit
                while len(selected) < target and (page := list(islice(ordered, 32))):
                    products = {row.id: row for row, _, _ in page}
                    project_map = {row.id: row for row in session.scalars(select(Project).where(
                        Project.id.in_({item.project_id for item in products.values()})))}
                    candidates = self._candidates(session, products)
                    details = {row.id: quick.explain(count, evidence, words) if evidence is not None
                               else ("编号精确匹配", []) for row, count, evidence in page}
                    scores = {row.id: (float(count), details[row.id][1], 0.0) for row, count, _ in page}
                    visible, filtered = self._hits(list(products), products, candidates, scores, {},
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

    def _semantic_search(self, body: SearchRequest, login: LoginContext, host: str) -> tuple[SearchResult, Redactor]:
        exact, projects, project_map, products, candidates, redactor, model, dimension, digests = self._semantic_snapshot(body, login)
        query = redactor.clean(body.query)
        project_codes: list[str] | None = [] if body.include_candidates else None
        denied = False
        warnings: list[str] = []
        plan, pool, similarities = Plan(), Pool(), {}
        generation = None
        review = Review(status="not_applicable")
        verified_ids = []
        containing: dict[int, list[int]] = {}
        related_ids: set[int] = set()
        members: dict[int, list[int]] = {}
        allowed: dict[int, bool] = {}

        def accessible(pid: int) -> bool:
            nonlocal denied
            if pid not in allowed:
                allowed[pid] = self._authorized(products[pid], login)
                denied = denied or not allowed[pid]
            return allowed[pid]

        def current(ids: list[int]) -> list[int]:
            nonlocal denied
            visible = self._current(ids, products, project_map, members, login)
            denied = denied or len(visible) != len(ids)
            return visible

        with collect_search_usage(self.auth.config.ai.search.timeout_s) as usage:
            if exact:
                pool.shortlist = [pid for pid in products if accessible(pid)]
                order = pool.shortlist
            else:
                private_query = query.replace("[已省略]", " ").strip()
                review.status = "no_candidates"
                cache_key = None
                categories: set[str] = set()
                if private_query:
                    # 先按查询筛掉无关标签，只有主图可读的已确认品类才能影响条件解析。
                    folded = private_query.casefold()
                    for pid, row in candidates.items():
                        value = row.tags.get("category")
                        if not value:
                            continue
                        terms = category_terms(value)
                        if products[pid].kind == "set":
                            terms |= {term[:-2] for term in terms if term.endswith("套装") and len(term) > 2}
                        matches = {term for term in terms if term in folded and term not in categories}
                        if matches and accessible(pid):
                            categories.update(matches)
                    plan, cache_key = self._understand(private_query, redactor, warnings, categories)
                    plan = plan.edited(body.remove)
                if not plan.groups:
                    warnings.append("未保留可供核验的条件，请补充商品或属性")
                    review.status = "uncertain"
                effective = plan.effective_query() if body.remove else private_query
                members = self._relations(products, plan, accessible)
                pool = collect(plan, candidates, {p.id: p.kind for p in products.values()}, members)
                if effective and pool.scores:
                    vector_ids = set(pool.scores)
                    for pid in pool.scores:
                        vector_ids.update(members.get(pid, []))
                    similarities, generation = self._vectors(effective, model, dimension,
                        {p: digests[p] for p in vector_ids if p in digests}, warnings)
                    # 单品向量也可召回其所在的套装，不能用它直接证明套装符合要求。
                    for pid, mids in members.items():
                        if pid in pool.scores:
                            value = max((similarities.get(mid, -1) for mid in mids), default=-1)
                            if value > similarities.get(pid, -1):
                                similarities[pid] = value
                    similarities = {pid: score for pid, score in sorted(similarities.items(),
                                    key=lambda item: (-item[1], item[0])) if pid in pool.scores}
                pool.select(similarities, accessible, CANDIDATE_LIMIT)
                # 明确多组请求才允许补找一次。补充向量只改变候选次序，仍须完整核验。
                if (generation and not warnings and (missing := pool.missing_subject(plan))
                        and self.ai.client().group_vector_available):
                    supplement = Plan(groups=[missing]).effective_query()
                    extra_warnings: list[str] = []
                    extra, extra_generation = self._vectors(supplement, model, dimension,
                        {p: digests[p] for p in pool.scores if p in digests}, extra_warnings)
                    if extra_warnings or extra_generation != generation:
                        warnings.append("补充向量检索未完成，已使用首次召回结果")
                    else:
                        for pid, similarity in extra.items():
                            similarities[pid] = max(similarities.get(pid, -1), similarity)
                        rescued = list(islice((pid for pid in extra if accessible(pid)), 3))
                        ranked = sorted(similarities, key=lambda pid: (-similarities[pid], pid))
                        similarities = {p: similarities[p] for p in [*rescued, *ranked]}
                        pool.select(similarities, accessible, CANDIDATE_LIMIT)
                if pool.shortlist:
                    direct = Plan(groups=literal_groups(private_query, categories)).edited(body.remove)
                    verified_ids, review = self._rank(pool, candidates, products, members, private_query, effective,
                        plan, direct.groups if direct.groups == plan.groups else [], redactor, warnings, current)
                    if cache_key and review.intent_issue:
                        self._invalidate(cache_key)
                    live = set(current(list(dict.fromkeys([*pool.shortlist, *pool.keywords, *pool.vectors]))))
                    pool.shortlist = [p for p in pool.shortlist if p in live]
                    pool.keywords = [p for p in pool.keywords if p in live]
                    pool.vectors = [p for p in pool.vectors if p in live]
                    if any(p not in live for p in review.outcomes):
                        review.outcomes = {pid: value for pid, value in review.outcomes.items() if pid in live}
                        review.status = "partial"
                        verified_ids = [p for p in verified_ids if p in live]
                elif warnings and review.status == "no_candidates":
                    review.status = "local"
                ranked = [pid for pid in review.reasons if pid in pool.shortlist]
                related_ids = {pid for pid in ranked if review.outcomes[pid] == "related"}
                direct_ids = [pid for pid in ranked if pid not in related_ids]
                eligible = {g.id for g in plan.groups if expandable(g)}
                if STRICT_SCOPE.search(effective):
                    eligible.clear()
                sources = [pid for pid in direct_ids if products[pid].kind == "item"
                           and review.groups[pid] in eligible]
                containing = self._containing_sets(sources, products)
                for pid in direct_ids:
                    containing.pop(pid, None)
                # 结果较多时给包含套装保留一个位置，首位始终留给直接匹配。
                order = [*direct_ids, *containing, *(pid for pid in ranked if pid in related_ids and pid not in containing)]
                if containing and len(direct_ids) >= body.limit > 1:
                    order.insert(body.limit - 1, order.pop(len(direct_ids)))
        projects, denied_projects = self._project_hits(((row, None, False) for row in projects), login, host, project_codes)
        hits, filtered = self._hits(order, products, candidates, pool.scores, similarities, review.reasons,
                                    project_map, login, body.limit, containing=containing, related_ids=related_ids,
                                    members=members)
        if filtered:
            denied = True
            pool.shortlist = [p for p in pool.shortlist if p not in filtered]
            pool.keywords = [p for p in pool.keywords if p not in filtered]
            pool.vectors = [p for p in pool.vectors if p not in filtered]
            verified_ids = [p for p in verified_ids if p not in filtered]
            for pid in filtered:
                review.outcomes.pop(pid, None)
        for hit in hits:
            if hit.match_type == "containing_set":
                # 同一套装可能已按自身资料送审。以实际展示依据计一次，不重复计为资料不足。
                review.outcomes[hit.id] = "containing_set"
                if hit.id not in pool.shortlist:
                    pool.shortlist.append(hit.id)
                if hit.id not in verified_ids:
                    verified_ids.append(hit.id)
        if review.status == "partial" and not review.counts["unreviewed"] and not denied and not warnings:
            review.status = "verified"

        def codes(ids: list[int]) -> list[str]:
            return [products[pid].product_code for pid in ids]

        return SearchResult(search_id=0, mode="semantic", products=hits, projects=projects,
            conditions=SearchConditions.model_validate(plan.summary().model_dump()), groups=plan.groups,
            verification_status=review.status, verification_counts=dict(review.counts),
            verification_candidate_codes=codes(verified_ids) if body.include_candidates else None,
            warnings=warnings, degraded=bool(warnings), exact=exact, permission_filtered=denied or denied_projects,
            index_generation=generation,
            candidate_codes=codes(pool.shortlist), keyword_candidates=len(pool.keywords),
            project_candidate_codes=project_codes if project_codes is not None else [row.project_code for row in projects],
            vector_candidates=len(pool.vectors),
            keyword_candidate_codes=codes(pool.keywords) if body.include_candidates else None,
            vector_candidate_codes=codes(pool.vectors) if body.include_candidates else None,
            field_labels={**FIXED_FIELDS, "kind": "商品类型"}, usage=usage, elapsed_ms=0), redactor

    def click(self, body: ClickRequest, login: LoginContext, host: str) -> None:
        with self.auth.database.session() as session:
            self.catalog.media._check_login(session, login)
            log = session.get(SearchLog, body.search_id)
            if log is None or log.user_id != login.user.id or body.id not in log.targets.get(body.kind, []):
                raise AppError("search_target_missing", "找不到当前用户的检索结果", 404)
            session.add(SearchClick(search_id=log.id, user_id=login.user.id, target_kind=body.kind, target_id=body.id))
            OplogService(session).write(login.user.id, ",".join(login.user.roles), "打开检索结果", body.kind,
                                        str(body.id), None, {"search_id": log.id}, "成功", host)
