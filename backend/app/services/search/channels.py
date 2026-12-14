"""查询向量与分批召回。局部通道失效不会阻断结构化评分。"""
from __future__ import annotations

from collections import OrderedDict
from threading import Lock
from time import monotonic
from typing import Any

from sqlalchemy.exc import DBAPIError

from app.services.ai.client import AiCallError
from app.services.ingest import vectors
from app.services.jobs import JobFailure
from . import field_index, policy
from .indexes import inputs_for

UNAVAILABLE = (AiCallError, JobFailure, DBAPIError, KeyError, ValueError, TypeError, OverflowError)
BATCH = 256


class Cache:
    """按条目成本和存活时间限量，调用者只存不可变或只读的中间结果。"""
    def __init__(self, capacity: int, ttl: int = 900):
        self.capacity, self.ttl = capacity, ttl
        self.lock = Lock()
        self.data = OrderedDict()
        self.size = 0

    def get(self, key):
        with self.lock:
            if item := self.data.get(key):
                if item[0] > monotonic():
                    self.data.move_to_end(key)
                    return item[1]
                self.size -= self.data.pop(key)[2]
        return None

    def put(self, key, value: Any, cost: int = 1):
        with self.lock:
            if key in self.data:
                self.size -= self.data.pop(key)[2]
            while self.data and self.size + cost > self.capacity:
                self.size -= self.data.popitem(last=False)[1][2]
            self.size += cost
            self.data[key] = (monotonic() + self.ttl, value, cost)


class Channels:
    def __init__(self, service, owner, model, dimension, generation, signature, warnings):
        self.service = service
        self.model, self.dimension, self.generation = model, dimension, generation
        self.owner, self.signature, self.warnings = owner, signature, warnings
        self.queries = {}
        self.keys = {}

    def warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def prepare(self, query, profile, redactor):
        if not self.model or not self.dimension:
            self.warn("综合向量索引尚未就绪，已使用商品名称、标签和关键词检索")
            return
        # 相同核心词用于多列独立比对时只向量化一次；商品侧向量保留字段前缀。
        texts = {"combined": query, "core": profile.core or query}
        if self.generation is None:
            self.warn("独立字段索引尚未就绪，已保留综合向量和本地匹配")
        else:
            for key in sorted(profile.terms, key=lambda k: (-profile.weights.get(k, 0), k)):
                if profile.weights.get(key, 0) and key in field_index.LABELS:
                    texts[key] = profile.terms[key]
        seen = {}
        for field, raw in texts.items():
            text = redactor.clean(raw).replace("[已省略]", " ").strip()
            if not text:
                continue
            key = (self.owner, self.model, self.dimension, self.signature, vectors.text_hash(text))
            vec = self.service.embeddings.get(key)
            if vec is None and key not in seen and len(seen) < 6:
                try:
                    vec = vectors.client_for(self.service.ai, self.model).embed(text, None)
                    vectors.validate_vector(vec, self.dimension)
                    self.service.embeddings.put(key, vec)
                except UNAVAILABLE:
                    vec = None
                seen[key] = vec
            if vec is None:
                self.warn("部分查询向量暂不可用，已使用其余检索通道")
                continue
            self.queries[field], self.keys[field] = vec, key

    def compare(self, session, products, revision):
        if not self.queries:
            return {}
        # 每批只缓存哈希和分数，不缓存标签、NAS 权限或可见范围。
        cache = self.service.comparisons
        key = (revision, self.generation, tuple(self.keys.items()), tuple(products))
        if (cached := cache.get(key)) is not None:
            return cached
        digests = {pid: vectors.text_hash(text) for pid, text in
                   inputs_for(self.service.ai, session, list(products.values())).items()}
        scores = {pid: {} for pid in digests}
        ready = True
        for field in ("combined", "core"):
            if field not in self.queries:
                continue
            if field == "core" and self.keys.get("combined") == self.keys["core"]:
                for row in scores.values():
                    if "combined" in row:
                        row["core"] = row["combined"]
                continue
            try:
                matches, _ = self.service.store.top(session, self.model, self.dimension,
                    self.queries[field], digests, len(digests))
                for pid, cosine in matches:
                    scores[pid][field] = cosine
                if len(matches) < len(digests):
                    ready = False
                    self.warn("部分综合向量尚未就绪，已保留其他匹配依据")
            except UNAVAILABLE:
                ready = False
                self.warn("综合向量检索暂不可用，已保留本地匹配")
        selected = {k: v for k, v in self.queries.items() if k in field_index.LABELS}
        if self.generation and selected:
            try:
                values, status = field_index.field_matches(session, self.model, self.dimension, digests, selected)
                for pid, row in values.items():
                    scores[pid].update(row)
                if status != "ready":
                    ready = False
                    self.warn("部分字段索引尚未完成，已使用可用字段")
            except UNAVAILABLE:
                ready = False
                self.warn("独立字段向量暂不可用，已保留其他匹配依据")
        if ready:
            cache.put(key, scores, len(products))
        return scores


def sources(candidate, profile, similarities, match):
    """仅统计有实际命中的通道，不能按向量是否存在计算。"""
    fields = {k for k, v in similarities.items() if policy.calibrate(k, v) > 0}
    raw = {s.casefold() for s in [profile.core, *profile.terms.values()] if s}
    result = []
    if candidate.name.casefold() in raw:
        result.append("display_name")
    if any(word.casefold() in raw for word in candidate.terms.get("category", [])):
        result.append("category")
    if any(d["evidence"] and d["score"] > 0 and d["field"] in candidate.tags for d in match.details):
        result.append("tag")
    if any(value in (candidate.name + " " + candidate.description).casefold() for value in raw):
        result.append("keyword")
    if match.member_ids or match.match_type != "direct":
        result.append("relation")
    if any(d["score"] == 99 for d in match.details):
        result.append("equivalent")
    return result + sorted(fields & {"core", "combined"}) + (["field"] if fields - {"core", "combined"} else [])
