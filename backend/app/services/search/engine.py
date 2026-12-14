"""可复算的本地匹配度。只处理调用方已经核准访问的当前商品及其有效成员。"""
from __future__ import annotations

from dataclasses import dataclass, replace
import math

from .grounding import Facts, Finding, _SET
from .policy import CAP, EVIDENCE, MIN_SCORE, VERSION
from .profile import Branch, Demand, Profile, prepare
from .scoring import Candidate, _FIELD_SEPARATOR

__all__ = ["VERSION", "Profile", "Match", "prepare", "score"]


@dataclass(slots=True)
class Match:
    score: int
    reason: str
    group_id: int
    match_type: str
    details: list[dict]
    caps: list[str]
    tie: tuple
    member_ids: list[int]


@dataclass(frozen=True, slots=True)
class _Checked:
    demand: Demand
    hit: Finding
    cosine: float


def _check(facts: Facts, d: Demand, related: bool) -> Finding:
    if d.role == "manual":
        # 同一字段中的多个备选值按一个条件取最佳证据，不能重复加分。
        options = [s.strip() for s in _FIELD_SEPARATOR.split(d.term) if s.strip()]
        return max((facts.check(replace(d, term=s)) for s in options), key=lambda hit: hit.points)
    return facts.check(d, related)


def _assess(facts: Facts, demands: list[Demand], *, related: bool = False) -> list[_Checked] | None:
    checks = []
    for d in demands:
        hit = _check(facts, d, related)
        if d.role == "exclude":
            # 排除条件也要求有可判断资料。不能因字段为空就断言“没有”。
            if hit.status == "missing" and not facts.values.get(d.dimension):
                return None
            if hit.status not in {"conflict", "missing", "semantic"}:
                return None
            if hit.status == "missing" and d.dimension in {"color", "size"}:
                return None
            continue
        if d.required and not hit.confirmed:
            return None
        if d.role == "must":
            if hit.status == "conflict":
                return None
            if d.field == "category" and hit.status == "missing":
                return None
            # 明确查成员时同一个成员的全部必要条件必须同时具备足够依据。
            if d.target != "product" and not hit.confirmed and not (
                d.field == "category" and hit.status == "partial" and hit.points >= EVIDENCE["subtype"]
            ):
                return None
        cosine = facts.similarities.get(d.dimension, 0.)
        checks.append(_Checked(d, hit, cosine if math.isfinite(cosine) else 0.))
    return checks


def _tie(checks: list[_Checked]) -> tuple:
    return (sum(c.hit.points for c in checks if c.demand.manual),
            sum(c.hit.points for c in checks if c.demand.role == "prefer"),
            sum(c.hit.confirmed for c in checks),
            sum(c.cosine * c.demand.weight for c in checks))


def _weighted(checks: list[_Checked]) -> float:
    return sum(c.hit.points * c.demand.weight for c in checks) / 100.


def _bind(branch: Branch, members: list[Candidate], sims: dict[int, dict[str, float]]) -> tuple[list[int], list[_Checked]] | None:
    """按真实成员的 ID 做互斥分配。状态数取决于需求数 (≤8)，不枚举商品排列。"""
    targets = sorted(target for target in branch.targets if target != "product")
    if len(members) < len(targets):
        return None
    # 相同 ID 只考虑一次。每次只从前一轮转移，杜绝一件商品满足两个独立成员。
    states = {0: ((), {})}
    for pid, member in sorted({m.id: m for m in members}.items()):
        facts = Facts.of(member, "item", sims.get(pid, {}))
        before = list(states.items())
        for idx, target in enumerate(targets):
            checks = _assess(facts, branch.targets[target])
            if not checks:
                continue
            bit = 1 << idx
            for mask, (_, bound) in before:
                if mask & bit:
                    continue
                assignment = {**bound, target: (pid, checks)}
                selected = [c for _, checked in assignment.values() for c in checked]
                rank = (sum(c.hit.confirmed for c in selected if c.demand.role == "must"),
                        _weighted(selected), *_tie(selected))
                if mask | bit not in states or rank > states[mask | bit][0]:
                    states[mask | bit] = (rank, assignment)
    complete = states.get((1 << len(targets)) - 1)
    if not complete:
        return None
    assigned = complete[1]
    return [assigned[t][0] for t in targets], [c for t in targets for c in assigned[t][1]]


def _result(branch: Branch, checks: list[_Checked], ids: list[int], incidental: bool) -> Match | None:
    must = [c for c in checks if c.demand.role == "must" or c.demand.required]
    related = any(c.hit.status == "related" for c in must)
    caps = {}

    def cap(key: str, label: str) -> None:
        caps[key] = f"{label}，最高 {CAP[key]} 分"

    if related:
        cap("related", "配套设计")
    if incidental:
        cap("incidental", "仅有辅助角色关联")
    if any(c.hit.status == "missing" for c in must):
        cap("attribute_missing", "必要属性资料缺失")
    if any(c.demand.field == "category" and c.hit.status == "semantic" for c in must):
        cap("subject_missing", "主体仅由扩展词关联")
    if any(c.hit.status == "semantic" for c in must) or not any(
        c.hit.status in {"direct", "confirmed", "partial"} for c in checks
    ):
        cap("semantic", "仅有语义线索")
    # 套装类型是范围条件，不可使缺少其他证据的开放查询自动满分。
    if must and all(c.hit.confirmed for c in must) and not related:
        points = EVIDENCE["confirmed"] if ids or any(c.hit.status == "confirmed" for c in must) else EVIDENCE["direct"]
    else:
        points = min(CAP["partial"], round(_weighted(checks)))
    if caps:
        points = min(points, *(CAP[k] for k in caps))
    if points < MIN_SCORE:
        return None
    details = [{"field": c.demand.field, "term": c.demand.term, "score": c.hit.points,
                "evidence": c.hit.evidence, "weight": c.demand.weight, "target": c.demand.target} for c in checks]
    reasons = list(dict.fromkeys(c.hit.evidence for c in checks
                                 if c.hit.points > 0 and c.demand.role != "context"))
    reason = "，".join(reasons[:5]) or "按主题与商品资料的语义关联排序"
    if ids:
        reason = "正式套装成员分别匹配 · " + reason
    if incidental:
        reason = "辅助设计参考 · " + reason
    return Match(points, reason, branch.group_id, "related" if related or incidental else "direct",
                 details, list(caps.values()), _tie(checks), ids)


def score(profile: Profile, candidate: Candidate, kind: str, members: list[Candidate],
          similarities: dict[int, dict[str, float]]) -> Match | None:
    facts = Facts.of(candidate, kind, similarities.get(candidate.id, {}))
    results = []
    for branch in profile.branches:
        product = branch.targets["product"]
        member_query = len(branch.targets) > 1
        if member_query and kind != "set":
            continue
        subjects = [d.term for d in product if d.field == "category" and d.role == "must"]
        if (kind == "set" and not member_query and subjects and not any(_SET.search(t) for t in subjects)
                and any(d.field not in {"category", "kind"} and (d.role == "must" or d.required) for d in product)):
            # 套装汇总色或材质不证明某个成员具备对应的属性。单品命中的父级另行反查。
            continue
        checks = _assess(facts, product, related=branch.related)
        if checks is None:
            continue
        ids = []
        if member_query:
            binding = _bind(branch, members, similarities)
            if binding is None:
                continue
            ids, bound = binding
            checks.extend(bound)
        # 已正式登记的套装可能带有“礼盒”字样，不应按单独的包装设计限分。
        incidental = (kind == "item" and not subjects and not member_query and profile.intent in {"scene", "audience", "festival"}
                      and facts.role in {"auxiliary", "incidental", "packaging"})
        if incidental:
            # 例如“骑行头盔包装”只能证明所包物品，不能证明包装本身适合骑行。
            # 开放主题至少要有完整主题词或互补标签，手动强调的风格也不能替代主题。
            themes = [c for c in checks if c.demand.role in {"must", "prefer"}
                      and c.demand.field in {"usage_scene", "festival", "audience"}]
            if themes and not any(c.hit.status != "semantic" and c.hit.points >= EVIDENCE["contains"]
                                  for c in themes):
                continue
        result = _result(branch, checks, ids, incidental)
        if result:
            results.append(result)
    # 每件商品只取最佳完整分组，禁止跨“或”组取最大颜色和最大品类后拼接。
    return max(results, key=lambda m: (m.score, m.tie, -m.group_id), default=None)
