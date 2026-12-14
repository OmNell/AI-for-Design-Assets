"""AI 查询只产生检索计划。按批读取正式资料，本地评分后冻结当前会话的可见顺序。"""
from __future__ import annotations

from collections import Counter, defaultdict
from itertools import batched
from uuid import uuid4

from sqlalchemy import func, or_, select

from app.db.models import Product, ProductRelation, ProductTag, Project
from app.errors import AppError
from app.schemas.search import SEARCH_FIELDS, Conditions, SearchResult, SearchSuggestions
from app.services.ai.client import collect_search_usage
from app.services.ingest import vectors
from app.tag_values import concrete_value, split_terms

from . import CODE, engine, field_index, policy
from .channels import BATCH, Channels, sources
from .evidence import expandable
from .indexes import active_products
from .intent import PAPER_SIZE, STRICT_SCOPE
from .pages import BANDS, Row, Snapshot, band, readable, stale, version
from .plan import Plan, summarize
from .scoring import category_terms


def suggestions(service, login, field, q):
    if field not in SEARCH_FIELDS:
        raise AppError("invalid_field", "请选择有效的商品字段", 422)
    found = {}
    with service.auth.database.session() as session:
        session.connection().exec_driver_sql("BEGIN")
        service.catalog.media._check_login(session, login)
        service.auth.features.require(session, "search.semantic", business=True)
        statement = active_products().where(Project.current_path != "")
        if field in ("display_name", "free_text"):
            column = getattr(Product, field)
        else:
            column = ProductTag.value
            statement = statement.join(ProductTag, ProductTag.product_id == Product.id).where(
                ProductTag.confirmation_status == "confirmed_value", ProductTag.field_key == field)
        query = statement.with_only_columns(Product.id, column).where(column.contains(q, autoescape=True)).order_by(
            column, Product.id)
        for pid, text in session.execute(query.execution_options(yield_per=BATCH)):
            text = concrete_value(text).strip()
            terms = [text] if field in ("display_name", "free_text") else split_terms(text)
            fresh = [v for v in terms if v and v not in found and len(v) <= 120
                     and v.lower() not in field_index.UNKNOWN and q.casefold() in v.casefold()]
            if fresh and service._authorized(session.get(Product, pid), login):
                found.update(dict.fromkeys(fresh))
                if len(found) >= 20:
                    break
    return SearchSuggestions(values=list(found)[:20])


def _categories(service, session, login, scope, query):
    known = set()
    statement = scope.join(ProductTag, Product.id == ProductTag.product_id).where(
        ProductTag.confirmation_status == "confirmed_value", ProductTag.field_key == "category")
    for pid, kind, tag in session.execute(statement.with_only_columns(
            Product.id, Product.kind, ProductTag.value).execution_options(yield_per=BATCH)):
        terms = category_terms(concrete_value(tag))
        if kind == "set":
            terms |= {term[:-2] for term in terms if term.endswith("套装") and len(term) > 2}
        matches = {term for term in terms if term and term in query and term not in known}
        if matches and readable(service, session, login, [pid]):
            known.update(matches)
    return known


def _edit(plan, body, redactor):
    if any(redactor.clean(i.value) != i.value for i in [*body.focus, *body.edits]):
        raise AppError("unsafe_search", "重点字段或修改内容含敏感信息，请移除后再检索", 422)
    plan = plan.edited(body.remove)
    if not body.edits:
        return plan
    groups = [g.model_copy(deep=True) for g in plan.groups]
    rules = {(g.id, r.id): r for g in groups for r in g.rules}
    for edit in body.edits:
        rule = rules.get((edit.group_id, edit.rule_id))
        if not rule:
            raise AppError("invalid_edit", "待编辑条件已变化，请重新查询", 422)
        rule.span = edit.value
    return summarize(groups, Conditions())


def _members(service, session, login, products):
    sets = [p.id for p in products.values() if p.kind == "set"]
    edges = defaultdict(list)
    denied = False
    if sets:
        pairs = list(session.execute(select(ProductRelation.set_product_id, ProductRelation.item_product_id).where(
            ProductRelation.status == "active", ProductRelation.set_product_id.in_(sets)).order_by(
            ProductRelation.item_product_id)))
        ids = {mid for _, mid in pairs}
        allowed = readable(service, session, login, ids)
        denied = len(allowed) != len(ids)
        for batch in batched(sorted(allowed - products.keys()), BATCH):
            products.update((p.id, p) for p in session.scalars(active_products().where(Product.id.in_(batch))))
        for sid, mid in pairs:
            if mid in allowed and mid in products and products[mid].kind == "item" and (
                    products[mid].project_id == products[sid].project_id):
                edges[sid].append(mid)
    return edges, denied


def _add_sets(service, session, login, scope, rows, items):
    # 只展开正式关系一层。关系分独立于单品分，关联展示不证明套装本体就是单品。
    groups = defaultdict(list)
    parents = {}
    for batch in batched(items, BATCH):
        statement = scope.join(ProductRelation, ProductRelation.set_product_id == Product.id).where(
            Product.kind == "set", ProductRelation.status == "active", ProductRelation.item_product_id.in_(batch))
        for p, mid in session.execute(statement.add_columns(ProductRelation.item_product_id)):
            if p.project_id == items[mid] and p.id not in rows:
                groups[p.id].append(mid)
                parents[p.id] = p.product_code
    allowed = readable(service, session, login, groups)
    for pid in allowed:
        mids = sorted(groups[pid], key=lambda mid: rows[mid].order())
        best = rows[mids[0]].match.score
        points = min(best - 1, policy.RELATION_SCORE)
        note = "正式套装关系，仅说明包含命中单品"
        match = engine.Match(points, note, 0, "containing_set", [
            dict(field="kind", term="包含匹配商品", score=points, weight=100, target="product", evidence=note)
        ], [note], (0, 0, len(mids), 0), mids)
        rows[pid] = Row(pid, parents[pid], match, ["relation"], None)
    return len(groups) != len(allowed)


def _collect(service, session, login, scope, profile, plan, channels, revision, exact, body):
    denied = False
    rows, items, incomplete = {}, {}, set()
    explicit_members = any(len(b.targets) > 1 for b in profile.branches)
    expand = {g.id for g in plan.groups if expandable(g)} if not (
        STRICT_SCOPE.search(body.query) or any(f.required for f in body.focus)) else set()
    cursor = session.scalars(scope.order_by(Product.id).execution_options(yield_per=BATCH))
    for batch in batched(cursor, BATCH):
        products = {p.id: p for p in batch}
        members, blocked = _members(service, session, login, products) if explicit_members else ({}, False)
        denied |= blocked
        candidates = service._candidates(session, products)
        sims = channels.compare(session, products, revision)
        pending = {}
        for p in batch:
            if exact:
                m = engine.Match(100, "编号精确匹配", 0, "direct", [], [], (0, 0, 1, 0), [])
            else:
                m = engine.score(profile, candidates[p.id], p.kind,
                                 [candidates[mid] for mid in members.get(p.id, [])], sims)
            if not m or m.score < policy.MIN_SCORE:
                # 只将主体已有证据、明确要求的字段尚缺资料的商品计入资料不足。
                if not exact and not rows and not incomplete and not explicit_members:
                    from .grounding import Facts
                    facts = Facts.of(candidates[p.id], p.kind, {})
                    for branch in profile.branches:
                        required = [d for d in branch.targets["product"] if d.required or d.role == "must"]
                        checks = [facts.check(d) for d in required]
                        if (any(c.confirmed for c in checks) and any(c.status == "missing" for c in checks)
                                and not any(c.status == "conflict" for c in checks)
                                and readable(service, session, login, [p.id])):
                            incomplete.add(p.id)
                            break
                continue
            values = sims.get(p.id, {})
            matched = ["code"] if exact else sources(candidates[p.id], profile, values, m)
            pending[p.id] = Row(p.id, p.product_code, m, matched, values.get("combined"))
        visible = readable(service, session, login, pending)
        denied |= len(visible) != len(pending)
        for pid in visible:
            row = rows[pid] = pending[pid]
            if (products[pid].kind == "item" and row.match.match_type == "direct"
                    and row.match.group_id in expand and row.match.score >= policy.RELATION_MIN):
                items[pid] = products[pid].project_id
    if items:
        denied |= _add_sets(service, session, login, scope, rows, items)
    return sorted(rows.values(), key=Row.order), denied, incomplete


def run(service, body, login, host):
    owner = login.user.id, login.session_id
    warnings = []
    with service.auth.database.session() as session:
        session.connection().exec_driver_sql("BEGIN")
        service.catalog.media._check_login(session, login)
        redactor = service._redactor(session)
        query = redactor.clean(body.query).replace("[已省略]", " ").strip()
        project_id, product_id = service._exact_ids(session, body.query)
        exact = bool(project_id or product_id or (CODE.fullmatch(body.query) and not PAPER_SIZE.fullmatch(body.query)))
        scope = active_products().where(Product.project_id.in_(service._scope(body).with_only_columns(
            Project.id).order_by(None)))
        if exact:
            scope = scope.where(Product.id == (product_id or -1))
        elif codes := [c.lower() for c in redactor.codes.findall(body.query)]:
            scope = scope.where(or_(func.lower(Product.product_code).in_(codes), func.lower(Project.project_code).in_(codes)))
        categories = _categories(service, session, login, scope, query.casefold()) if query and not exact else set()
        start_version = version(service, session)
        model, generation = start_version[1:3]
        dimension = vectors.dimension_for(session, model) if model else None
    channels = Channels(service, owner, model, dimension, generation, start_version[3:], warnings)
    with collect_search_usage(service.auth.config.ai.search.timeout_s) as usage:
        plan = Plan()
        if query and not exact:
            plan, _ = service._understand(query, redactor, warnings, categories, owner)
            plan = _edit(plan, body, redactor)
        effective = plan.effective_query() if body.edits or body.remove else query
        try:
            profile = engine.prepare(effective, plan, body.focus if not exact else [])
        except ValueError as exc:
            raise AppError("invalid_focus", str(exc), 422) from exc
        warnings.extend(profile.warnings)
        if plan.groups:
            channels.prepare(effective, profile, redactor)
        elif not exact:
            warnings.append("没有可用的搜索条件，请补充商品或属性")
        project_codes = [] if body.include_candidates else None
        with service.auth.database.session() as session:
            session.connection().exec_driver_sql("BEGIN")
            revision = version(service, session)
            if revision[1:] != start_version[1:]:
                raise stale()
            if exact:
                matched = service._scope(body).where(Project.id == project_id)
            elif len(body.query) <= 120:
                matched = service._scope(body, body.query)
            else:
                matched = None
            projects, denied = service._project_hits(((p, "编号精确匹配" if exact else "项目信息匹配", False)
                for p in session.scalars(matched)) if matched is not None else (), login, host, project_codes)
            rows, incomplete = [], set()
            if plan.groups or exact:
                rows, hidden, incomplete = _collect(service, session, login, scope, profile, plan, channels, revision, exact, body)
                denied |= hidden
    tiers = {str(n): 0 for n in BANDS}
    counts = Counter()
    dependencies = set()
    words, vectors_used = [], []
    for row in rows:
        tiers[str(band(row.match.score))] += 1
        dependencies.update([row.pid, *row.match.member_ids])
        counts.update(row.sources)
        if set(row.sources) - {"combined", "core", "field", "relation"}:
            words.append(row.code)
        if set(row.sources) & {"combined", "core", "field"}:
            vectors_used.append(row.code)
    threshold = next((n for n in BANDS if tiers[str(n)]), 90)
    header = SearchResult(search_id=0, mode="semantic", products=[], projects=projects,
        conditions=plan.summary().model_dump(), groups=plan.groups, warnings=warnings,
        degraded=any(w not in profile.warnings for w in warnings),
        verification_status="not_applicable" if exact else "local",
        verification_counts={"unknown": 1} if not rows and incomplete else dict(Counter(r.match.match_type for r in rows)),
        exact=exact and bool(rows or projects), permission_filtered=denied, index_generation=model.generation if model and not exact else None,
        candidate_codes=[r.code for r in rows] if body.include_candidates else [],
        project_candidate_codes=project_codes if project_codes is not None else [row.project_code for row in projects],
        keyword_candidates=len(words), vector_candidates=len(vectors_used),
        keyword_candidate_codes=words if body.include_candidates else None,
        vector_candidate_codes=vectors_used if body.include_candidates else None,
        field_labels={**SEARCH_FIELDS, "kind": "商品类型"}, usage=usage, elapsed_ms=0,
        intent="code" if exact else profile.intent, core=profile.core, weights=profile.weights,
        base_weights=profile.base_weights, terms=profile.inferred, tiers=tiers, threshold=threshold,
        field_generation=generation if not exact else None, channels=dict(counts), scoring_version=engine.VERSION,
        snapshot=uuid4().hex if rows else None)
    snap = Snapshot(owner, revision, rows, header, dependencies)
    result = snap.render(service, login, threshold, 0, body.limit, initial=True)
    if header.snapshot:
        service.snapshots.put(header.snapshot, snap, max(128, len(rows)))
    return result, redactor
