"""用人工标注考卷对比工作台的快速匹配和 AI 检索。"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from getpass import getpass
import json
import math
from pathlib import Path
import statistics
from time import perf_counter
from typing import Any, Literal

import httpx
import yaml

DEFAULT_EXAM = Path(__file__).resolve().parents[1] / "backend" / "tests" / "search_exam.yaml"
SearchMode = Literal["quick", "semantic"]


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _codes(values: Any) -> set[str]:
    if not isinstance(values, list) or any(not isinstance(code, str) or not code.strip() for code in values):
        raise ValueError("编号须为非空字符串组成的列表")
    return set(values)


def _usage(rows: list[dict]) -> dict[tuple[str, str], Counter]:
    """保留模型与任务两种维度。失败调用也可能已经产生模型用量。"""
    totals = defaultdict(Counter)
    for row in rows:
        if not isinstance(row, dict) or any(type(row[key]) is not int or row[key] < 0
                                            for key in ("input_tokens", "output_tokens")):
            raise ValueError("模型用量无效")
        model = str(row.get("model", "unknown"))
        kind = str(row.get("kind", "unknown"))
        totals[model, kind].update(calls=1, failures=int(row.get("success") is False),
                                   input_tokens=row["input_tokens"], output_tokens=row["output_tokens"])
    return totals


@dataclass
class _Labels:
    expected: set[str]
    allowed: set[str]
    forbidden: set[str]
    complete: bool

    @classmethod
    def read(cls, case: dict, key: str) -> _Labels:
        expected = _codes(case.get(key, []))
        allowed = _codes(case.get("allowed_" + key, []))
        forbidden = _codes(case.get("forbidden_" + key, []))
        complete = case.get("complete", True)
        if not isinstance(complete, bool) or (expected | allowed) & forbidden or (allowed and not expected):
            raise ValueError(f"{key} 的标注冲突，请核对应返、可返、禁返及 complete 标志")
        return cls(expected, allowed, forbidden, complete)


@dataclass
class _Metrics:
    """每种实体单独核算，防止相关项目掩盖商品误返。"""
    totals: Counter = field(default_factory=Counter)
    precisions: list[float] = field(default_factory=list)
    recall_by_category: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))

    def add(self, labels: _Labels, displayed: list[str], candidates: set[str], *,
            finished: bool, failed: bool = False, category: str = "") -> dict[str, list[str]]:
        totals = self.totals
        visible = set(displayed)
        forbidden = visible & labels.forbidden
        totals["forbidden_queries"] += int(bool(forbidden))
        totals["forbidden_results"] += len(forbidden)
        details = {"forbidden": sorted(forbidden)} if forbidden else {}
        if not labels.expected:
            return details

        totals["cases"] += 1
        totals["expected"] += len(labels.expected)
        totals["recalled"] += len(labels.expected & candidates)
        if category:
            self.recall_by_category[category].update(expected=len(labels.expected),
                                                     recalled=len(labels.expected & candidates))
        totals["displayed_expected"] += len(labels.expected & visible)
        # 可返项不要求召回，也不能替代必须找到的正例。精度按每题实际展示条数计算。
        if labels.complete and displayed:
            relevant = labels.expected | labels.allowed
            correct = len(visible & relevant)
            totals["displayed"] += len(displayed)
            totals["relevant"] += correct
            self.precisions.append(correct / len(displayed))
            if unexpected := visible - relevant:
                details["unexpected"] = sorted(unexpected)
        if failed:
            totals["errors"] += 1
        elif not finished:
            totals["incomplete"] += 1
        elif not displayed:
            totals["empty"] += 1
        elif not labels.expected & visible:
            totals["wrong_only"] += 1
        else:
            totals["hits"] += 1
            totals["top3"] += int(bool(labels.expected.intersection(displayed[:3])))
            totals["top10"] += int(bool(labels.expected.intersection(displayed[:10])))
        if not failed:
            if lost := labels.expected - candidates:
                details["not_recalled"] = sorted(lost)
            if omitted := (labels.expected & candidates) - visible:
                details["recalled_not_shown"] = sorted(omitted)
        return details

    def summary(self) -> dict[str, Any]:
        t = self.totals
        return {
            "cases": t["cases"], "expected": t["expected"], "recalled": t["recalled"],
            "candidate_recall": _ratio(t["recalled"], t["expected"]),
            "candidate_recall_by_category": {
                name: {**counts, "candidate_recall": counts["recalled"] / counts["expected"]}
                for name, counts in self.recall_by_category.items()
            },
            "displayed_expected": t["displayed_expected"],
            "display_recall": _ratio(t["displayed_expected"], t["expected"]),
            "displayed": t["displayed"], "relevant": t["relevant"], "precision_cases": len(self.precisions),
            "display_precision": statistics.mean(self.precisions) if self.precisions else None,
            "forbidden_queries": t["forbidden_queries"], "forbidden_results": t["forbidden_results"],
            "hits": t["hits"], "miss_rate": _ratio(t["cases"] - t["hits"], t["cases"]),
            "top3_hit_rate": _ratio(t["top3"], t["cases"]), "top10_hit_rate": _ratio(t["top10"], t["cases"]),
            "empty": t["empty"], "wrong_only": t["wrong_only"], "incomplete": t["incomplete"],
            "errors": t["errors"],
        }


def evaluate(cases: list[dict[str, Any]], search: Callable[[str], dict[str, Any]], *,
             mode: SearchMode | None = None, input_price: float | None = None,
             output_price: float | None = None) -> dict[str, Any]:
    elapsed, misses = [], []
    correct = covered = measured = top3 = top10 = empty_ok = empty_total = errors = degraded = 0
    keyword = vector = 0
    usage_totals = defaultdict(Counter)
    lanes = dict.fromkeys(("keyword_only", "vector_only", "both", "neither", "direct_match"), 0)
    lane_details = []
    product_metrics, project_metrics = _Metrics(), _Metrics()
    statuses, decisions = Counter(), Counter()
    quality = Counter()
    scoring_errors = []
    retained = retention_total = lost_only = single_positive = 0
    group_hits = groups_total = 0
    diagnostics = []
    for case in cases:
        query = case["query"]
        category = case.get("category", "")
        if not isinstance(category, str):
            raise ValueError("考卷 category 须为品类名称")
        is_empty = bool(case.get("empty"))
        product_labels, project_labels = _Labels.read(case, "products"), _Labels.read(case, "projects")
        expected_products, expected_projects = product_labels.expected, project_labels.expected
        groups = [_codes(values) for values in case.get("product_groups", [])]
        if any(not group or not group <= expected_products for group in groups):
            raise ValueError("product_groups 的每组都须包含应返商品，且只能填写 products 中的编号")
        groups_total += len(groups)
        truth = {*(("product", code) for code in expected_products), *(("project", code) for code in expected_projects)}
        if is_empty == bool(truth):
            raise ValueError("每道题须填写正确编号，或明确 empty")
        empty_total += int(is_empty)
        measured += int(not is_empty)
        correct += len(truth)

        begin = perf_counter()
        try:
            result = search(query)
            timing = (perf_counter() - begin) * 1000
            if mode is not None and (result["mode"] != mode or "project_candidate_codes" not in result):
                raise ValueError("检索模式或候选统计不匹配")
            products = [row["product_code"] for row in result["products"]]
            projects = [row["project_code"] for row in result["projects"]]
            if len(_codes(products)) != len(products) or len(_codes(projects)) != len(projects):
                raise ValueError("展示编号重复")
            product_candidates = _codes(result["candidate_codes"])
            project_candidates = _codes(result.get("project_candidate_codes", projects))
            candidates = {*(("product", code) for code in product_candidates),
                          *(("project", code) for code in project_candidates)}
            status = result.get("verification_status", "legacy")
            if not isinstance(status, str):
                raise ValueError("核验状态无效")
            counts = result.get("verification_counts", {})
            if not isinstance(counts, dict) or any(type(value) is not int or value < 0 for value in counts.values()):
                raise ValueError("核验计数无效")
            finished = status in {"legacy", "not_applicable", "verified", "no_candidates"} or (
                status == "local" and bool(result.get("scoring_version")))
            verified = result.get("verification_candidate_codes")
            if verified is not None:
                verified = _codes(verified)
                if not verified <= product_candidates:
                    raise ValueError("核验名单超出候选范围")
            keyword_codes = _codes(result["keyword_candidate_codes"]) if mode is not None else set()
            vector_codes = _codes(result["vector_candidate_codes"]) if mode is not None else set()
            usage = _usage(result.get("usage", []))
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            errors += 1
            product_metrics.add(product_labels, [], set(), finished=False, failed=True, category=category)
            project_metrics.add(project_labels, [], set(), finished=False, failed=True)
            misses.append({"query": query, "reason": "接口错误或返回结构无效"})
            continue
        quality["zero"] += int(not products and not projects)
        if result.get("scoring_version"):
            scores = {p["product_code"]: p["score"] for p in result["products"]}
            for code, score in scores.items():
                labelled = product_labels.complete or code in (
                    product_labels.expected | product_labels.allowed | product_labels.forbidden)
                if score >= 90 and labelled:
                    quality["high"] += 1
                    quality["wrong_high"] += int(code not in product_labels.expected | product_labels.allowed)
            levels = case.get("levels", {})
            if not isinstance(levels, dict) or any(v not in [30, 50, 70, 90] for v in levels.values()):
                raise ValueError("levels 应为商品编号到分档起点的映射")
            for code, target in levels.items():
                actual = next((t for t in [90, 70, 50, 30] if scores.get(code, 0) >= t), None)
                if actual != target:
                    scoring_errors.append(dict(query=query, code=code, expected=target, actual=actual))
            for first, second in case.get("before", []):
                if first not in products or second not in products or products.index(first) >= products.index(second):
                    scoring_errors.append(dict(query=query, order=[first, second]))
        elapsed.append(timing)
        degraded += int(bool(result.get("degraded")))
        for pair, totals in usage.items():
            usage_totals[pair].update(totals)
        keyword += result.get("keyword_candidates", 0)
        vector += result.get("vector_candidates", 0)
        statuses[status] += 1
        decisions.update(counts)
        product_detail = product_metrics.add(product_labels, products, product_candidates, finished=finished, category=category)
        project_detail = project_metrics.add(project_labels, projects, project_candidates, finished=True)
        # 快速模式、编号直达及旧服务均没有可比较的核验名单。空列表和缺失名单含义不同。
        if verified is not None and status != "not_applicable" and not result.get("exact") and mode != "quick":
            recalled = expected_products & product_candidates
            if product_labels.complete:
                retention_total += len(recalled)
                retained += len(recalled & verified)
                if len(expected_products) == len(recalled) == 1:
                    single_positive += 1
                    lost_only += int(not recalled & verified)
            if lost := recalled - verified:
                product_detail["lost_before_verification"] = sorted(lost)
            if missed := (recalled & verified) - set(products):
                product_detail["verification_not_shown"] = sorted(missed)
        group_hits += sum(bool(group.intersection(products)) for group in groups) if finished else 0
        if product_detail or project_detail or not finished:
            diagnostics.append({"query": query, "verification_status": status,
                                "products": product_detail, "projects": project_detail})

        if is_empty:
            empty_ok += int(finished and not products and not projects)
            if not finished:
                misses.append({"query": query, "reason": "未完成核验", "verification_status": status})
            elif products or projects:
                misses.append({"query": query, "reason": "预期无匹配，实际返回结果"})
            continue
        covered += len(truth & candidates)
        if mode is not None and expected_products:
            keyword_hits = expected_products & keyword_codes
            vector_hits = expected_products & vector_codes
            direct_hits = expected_products & product_candidates if result.get("exact") else set()
            outcome = {
                "keyword_only": keyword_hits - vector_hits,
                "vector_only": vector_hits - keyword_hits,
                "both": keyword_hits & vector_hits,
                "neither": expected_products - keyword_hits - vector_hits - direct_hits,
                "direct_match": direct_hits,
            }
            lane_details.append({"query": query, **{key: sorted(values) for key, values in outcome.items()}})
            for key, values in outcome.items():
                lanes[key] += len(values)

        def hit(limit: int) -> bool:
            return bool((finished and expected_products & set(products[:limit])) or expected_projects & set(projects[:limit]))

        top3 += int(hit(3))
        top10 += int(hit(10))
        if not finished and expected_products:
            misses.append({"query": query, "reason": "未完成核验", "verification_status": status})
        elif not hit(10):
            stage = "未进入候选" if not truth & candidates else "进入候选但未进入前十"
            misses.append({"query": query, "reason": stage, "warnings": result.get("warnings", [])})
        elif truth - candidates:
            misses.append({"query": query, "reason": "部分正确答案未进入候选",
                           "missing_codes": sorted(code for _, code in truth - candidates)})
    timings = sorted(elapsed)
    calls = sum(t["calls"] for t in usage_totals.values())
    prompt = sum(t["input_tokens"] for t in usage_totals.values())
    completion = sum(t["output_tokens"] for t in usage_totals.values())
    return {"cases": len(cases), "errors": errors, "degraded_queries": degraded,
            "zero_rate": _ratio(quality["zero"], len(elapsed)),
            "false_high_rate": _ratio(quality["wrong_high"], quality["high"]),
            "high_results": quality["high"], "wrong_high": quality["wrong_high"], "scoring_errors": scoring_errors,
            "candidate_recall": covered / correct if correct else None,
            "top3_hit_rate": top3 / measured if measured else None, "top10_hit_rate": top10 / measured if measured else None,
            "empty_correct": empty_ok, "empty_cases": empty_total, "empty_accuracy": empty_ok / empty_total if empty_total else None,
            "mean_ms": round(statistics.mean(timings), 2) if timings else None,
            "p50_ms": round(statistics.median(timings), 2) if timings else None,
            "p95_ms": round(timings[math.ceil(len(timings) * 0.95) - 1], 2) if timings else None,
            "keyword_candidates": keyword, "vector_candidates": vector,
            "product_recall_by_lane": {"totals": lanes, "cases": lane_details} if mode is not None else None,
            "product_metrics": product_metrics.summary(), "project_metrics": project_metrics.summary(),
            "product_groups": {"hits": group_hits, "total": groups_total, "coverage": _ratio(group_hits, groups_total)},
            "verification": {"statuses": dict(statuses), "counts": dict(decisions),
                             "recalled": retention_total, "retained": retained,
                             "retention": _ratio(retained, retention_total), "single_positive": single_positive,
                             "lost_only_positive": lost_only},
            "diagnostics": diagnostics,
            "ai_calls": calls, "input_tokens": prompt, "output_tokens": completion,
            "usage_by_model": [{"model": model, "kind": kind, **counts}
                               for (model, kind), counts in sorted(usage_totals.items())],
            "estimated_cost": ((prompt * input_price + completion * output_price) / 1_000_000
                               if input_price is not None and output_price is not None else None),
            "misses": misses}


def main() -> int:
    parser = argparse.ArgumentParser(description="运行设计资产双模式搜索考卷")
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--user", required=True)
    parser.add_argument("--exam", type=Path, default=DEFAULT_EXAM)
    parser.add_argument("--mode", choices=("both", "quick", "semantic"), default="both", help="双模式对比、仅快速匹配或仅 AI 搜索")
    parser.add_argument("--input-price", type=float, help="每百万输入 token 的统一估算单价")
    parser.add_argument("--output-price", type=float, help="每百万输出 token 的统一估算单价")
    options = parser.parse_args()
    document = yaml.safe_load(options.exam.read_text(encoding="utf-8"))
    modes: tuple[SearchMode, ...] = ("quick", "semantic") if options.mode == "both" else (options.mode,)
    summaries: dict[SearchMode, dict[str, Any]] = {}
    with httpx.Client(base_url=options.url, timeout=120, trust_env=False) as client:
        response = client.post("/api/auth/login", json={"username": options.user, "password": getpass("登录密码：")})
        if response.status_code != 200:
            parser.exit(1, "登录失败，请核对账号和服务地址\n")

        def search(query: str, mode: SearchMode) -> dict:
            result = client.post("/api/search", json={"query": query, "mode": mode, "include_candidates": True})
            result.raise_for_status()
            data = result.json()
            # 用同一个可见快照覆盖全部档位，不能把折叠状态统计成漏搜。
            if mode == "semantic" and data.get("snapshot"):
                total = sum(data["tiers"].values())
                while len(data["products"]) < total:
                    page = client.post("/api/search/page", json={"snapshot": data["snapshot"], "threshold": 30,
                                       "offset": len(data["products"]), "limit": 100})
                    page.raise_for_status()
                    extra = page.json()
                    if extra.get("usage") or not extra["products"] or extra["snapshot"] != data["snapshot"]:
                        raise ValueError("相同检索快照的分档返回异常")
                    data["products"].extend(extra["products"])
            return data

        for mode in modes:
            summaries[mode] = evaluate(document["cases"], lambda query: search(query, mode), mode=mode,
                                       input_price=options.input_price, output_price=options.output_price)
    print(json.dumps({"dataset": document.get("dataset", "未命名考卷"), "modes": summaries}, ensure_ascii=False, indent=2))
    invalid = any(summary["errors"] or (mode == "quick" and summary["ai_calls"]) for mode, summary in summaries.items())
    return int(invalid)


if __name__ == "__main__":
    raise SystemExit(main())
