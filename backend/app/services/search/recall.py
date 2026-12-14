"""两路召回共享确定性冲突检查。候选分数不参与最终放行。"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from app.schemas.search import SearchGroup
from .evidence import conflict, exact
from .plan import Plan
from .scoring import Candidate, _has, fuse, spoken_category

Score = tuple[float, list[str], float]


@dataclass
class Pool:
    scores: dict[int, Score] = field(default_factory=dict)
    best_group: dict[int, int] = field(default_factory=dict)
    keywords: list[int] = field(default_factory=list)
    vectors: list[int] = field(default_factory=list)
    shortlist: list[int] = field(default_factory=list)

    def select(self, similarities: dict[int, float], accessible: Callable[[int], bool], limit: int) -> None:
        # 先让每个分组保留一个强命中名额，再按总分补齐。
        ranked = sorted((p for p, s in self.scores.items() if s[0] or s[2]),
                        key=lambda p: (-self.scores[p][0], -self.scores[p][2], p))
        self.keywords = self.protect(ranked, accessible, 50)
        self.vectors = self.protect(list(similarities), accessible, 50)
        fused = fuse(self.keywords, self.vectors, limit=100)
        self.shortlist = self.protect(fused, lambda _: True, limit)
        self.shortlist.sort(key=lambda p: (-self.scores[p][0], -self.scores[p][2], -similarities.get(p, -1), p))

    def protect(self, ranked: list[int], accessible: Callable[[int], bool], limit: int) -> list[int]:
        needed = {self.best_group[p] for p in ranked}
        chosen, seen = [], set()
        for pid in ranked:
            group = self.best_group[pid]
            if group not in seen and accessible(pid):
                seen.add(group)
                chosen.append(pid)
                if seen == needed:
                    break
        for pid in ranked:
            if len(chosen) == limit:
                break
            if pid not in chosen and accessible(pid):
                chosen.append(pid)
        return chosen

    def compress(self, ranked: list[int]) -> list[int]:
        """专用重排保留前 14 件，余位优先照顾缺失组、强关键词和纯向量。"""
        kept = ranked[:14]
        missing = set(self.best_group[p] for p in ranked) - {self.best_group[p] for p in kept}
        for pid in ranked[14:]:
            if self.best_group[pid] in missing:
                kept.append(pid)
                missing.remove(self.best_group[pid])
        if len(kept) > 20:
            return ranked
        for lane in (self.keywords, [p for p in self.vectors if p not in self.keywords], ranked):
            quota = 2 if lane is not ranked else 20
            for pid in lane:
                if len(kept) >= 20 or not quota:
                    break
                if pid in ranked and pid not in kept:
                    kept.append(pid)
                    quota -= 1
        return kept

    def missing_subject(self, plan: Plan) -> SearchGroup | None:
        if len(plan.groups) < 2:
            return None
        covered = {self.best_group[p] for p in self.shortlist if "category" in self.scores[p][1]}
        return next((g for g in plan.groups if g.id not in covered
                     and any(r.field == "category" and r.target == "product" for r in g.must)), None)


def _score(group: SearchGroup, candidate: Candidate, kind: str, members: list[Candidate], plan: Plan) -> Score | None:
    facts = {**candidate.tags, "kind": "套装" if kind == "set" else "单品"}
    if any(r.target == "product" and conflict(r, facts, r in group.exclude)
           for r in group.must + group.exclude):
        return None
    targets = {r.target for r in group.must + group.exclude if r.target != "product"}
    if targets and (kind != "set" or len(members) < len(targets)):
        return None
    score = relaxed = 0
    matched = []
    corpus = " ".join([candidate.name, candidate.description, *candidate.tags.values()])
    for rule in group.must + group.prefer:
        # 明确的单品或套装范围已经用于过滤，不让全库同类型商品仅凭类型挤进核验名单。
        if rule.field == "kind" and rule in group.must and any(r.field != "kind" for r in group.must):
            continue
        weight = 8 if rule.field == "category" else 4
        if rule in group.prefer:
            weight = 1
        if rule.target == "product":
            value = facts.get(rule.field, "")
            if exact(rule.field, rule.span, value):
                score += weight
                matched.append(rule.field)
            elif rule.field == "category" and spoken_category(rule.span, value, candidate.name):
                # 只有召回加分，口语线索本身不算已命中。
                score += weight / 2
            elif _has([rule.span], value) or _has([rule.span], candidate.name):
                score += weight / 2
            elif _has([rule.span], corpus):
                relaxed += 1
            elif _has(plan.fields.get(rule.field, []), value):
                score += weight / 3
        elif any(_has([rule.span], row.tags.get(rule.field, "") + " " + row.name)
                 or (rule.field == "category" and spoken_category(
                     rule.span, row.tags.get("category", ""), row.name)) for row in members):
            score += weight / 2
    relaxed += sum(1 for term in plan.keywords if _has([term], corpus))
    return float(score), matched, float(relaxed)


def collect(plan: Plan, candidates: dict[int, Candidate], kinds: dict[int, str], relations: dict[int, list[int]]) -> Pool:
    pool = Pool()
    for pid, candidate in candidates.items():
        members = [candidates[mid] for mid in relations.get(pid, [])]
        for group in plan.groups:
            score = _score(group, candidate, kinds[pid], members, plan)
            if score is None:
                continue
            previous = pool.scores.get(pid)
            if previous is None or (score[0], score[2]) > (previous[0], previous[2]):
                pool.scores[pid] = score
                pool.best_group[pid] = group.id
    return pool
