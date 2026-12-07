"""库内二创：受约束的对话补丁、固定方案的有限生成与独立评审。"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
import hashlib
from importlib.resources import files
import re
import time
from typing import Annotated, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from app.config import RemixConfig
from app.services.ai.client import AiCallError, AiClient
from .plan import Plan, confirmation_problem

Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1800)]
PromptText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10000)]
Sanitize = Callable[[dict], dict]


class ModelReply(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Dialogue(ModelReply):
    assistant_message: Short
    proposed_changes: dict[str, str]
    options: list[Short] = Field(max_length=3)
    questions: list[Short] = Field(max_length=2)
    observation: str = ""


class DialogueReply(ModelReply):
    assistant_message: Short
    proposed_changes: dict[str, str]
    evidence: dict[str, Short]
    options: list[Short] = Field(max_length=3)
    questions: list[Short] = Field(max_length=2)


class Observation(ModelReply):
    observation: Short


class Candidate(ModelReply):
    prompt: PromptText


class Issue(ModelReply):
    field: Short
    problem: Short
    fix: Short


class Review(ModelReply):
    decision: Literal["pass", "revise", "needs_user"]
    issues: list[Issue] = Field(max_length=36)
    evidence: dict[str, Short] = Field(default_factory=dict)

    @model_validator(mode="after")
    def coherent(self) -> Review:
        if (self.decision == "pass") != (not self.issues):
            raise ValueError("评审结论与问题不一致")
        if any(i.field not in Plan.model_fields and i.field != "source" for i in self.issues):
            raise ValueError("评审问题必须指向具体字段")
        return self


Result = TypeVar("Result", bound=BaseModel)
Guard = Callable[[], None]
TASKS = ("observe", "dialogue", "generate", "review", "revise")


@lru_cache(maxsize=len(TASKS))
def _template(task: str) -> str:
    if task not in TASKS:
        raise ValueError("未知的二创模板")
    return files("app").joinpath("prompts", f"remix_{task}.txt").read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def template_id() -> str:
    digest = hashlib.sha256("\0".join(_template(t) for t in TASKS).encode()).hexdigest()
    return "remix-" + digest[:16]


@dataclass
class Step:
    status: str = "generating"
    candidate: str = ""
    issues: list[dict] = field(default_factory=list)
    calls: int = 0
    revisions: int = 0
    error: str = ""
    model: str = ""
    templates: str = field(default_factory=template_id)


class _Budget:
    def __init__(self, config: RemixConfig, before: Callable[[int], None]):
        self.config = config
        self.calls = 0
        self.before = before
        self.deadline = time.monotonic() + config.total_timeout_s

    def check(self) -> None:
        if time.monotonic() >= self.deadline:
            raise AiCallError("本次二创任务已超时，可重试。")

    def begin(self) -> None:
        self.check()
        if self.calls >= self.config.max_calls:
            raise AiCallError("本次二创任务已达到模型请求上限。")
        self.calls += 1
        self.before(self.calls)


def _structured(client: AiClient, budget: _Budget, task: str, data: dict, schema: type[Result],
                clean: Sanitize, *, image: bytes | None = None,
                check: Callable[[Result, dict], None] | None = None) -> Result:
    payload = clean(data)
    instruction = _template(task)
    repairs = 0
    network_retries = 0
    while True:
        budget.check()
        if budget.calls >= budget.config.max_calls:
            raise AiCallError("本次二创任务已达到模型请求上限。")
        deadline = min(budget.deadline, time.monotonic() + budget.config.call_timeout_s)
        try:
            raw = client.remix_once(task, instruction, payload, image=image,
                                    deadline=deadline, before_request=budget.begin)
        except AiCallError as exc:
            if not exc.retryable or network_retries >= min(2, client.config.retries):
                raise
            # 小幅退避、清晰计次，且不延长整项任务的截止时间。
            network_retries += 1
            time.sleep(min(0.2 * network_retries, max(0.0, budget.deadline - time.monotonic())))
            continue
        budget.check()
        if time.monotonic() >= deadline:
            raise AiCallError("单次二创模型请求已超时。")
        try:
            text = raw.strip()
            fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.S | re.I)
            result = schema.model_validate_json(fenced.group(1) if fenced else text)
            if check:
                check(result, payload)
            return result
        except (ValueError, ValidationError):
            if repairs:
                raise AiCallError("模型连续返回无效结构或缺少核对依据，可重试。") from None
            repairs += 1
            instruction = _template(task) + "\n上次回答未通过结构或依据校验。请按约定返回完整且有依据的 JSON。"


def _facts(facts: dict) -> dict:
    return {k: facts[k] for k in ("product_name", "description", "description_source", "confirmed_tags") if k in facts}


def dialogue(client: AiClient, config: RemixConfig, *, facts: dict, draft: dict, history: list,
             message: str, guard: Guard, clean: Sanitize, image: bytes | None = None,
             observation: str = "") -> Dialogue:
    guard()
    budget = _Budget(config, lambda _: guard())
    if not config.allow_images:
        image = None
        observation = ""
    if image is not None:
        observation = _structured(client, budget, "observe", {}, Observation, clean, image=image).observation
    turns = []
    for turn in history[-16:]:
        if turn.get("role") not in ("assistant", "user") or not isinstance(turn.get("content"), str):
            continue
        entry = {"role": turn["role"], "content": turn["content"][:3000]}
        if turn["role"] == "assistant":
            for name, limit in (("options", 3), ("questions", 2)):
                values = turn.get(name)
                if isinstance(values, list):
                    entry[name] = [text[:1800] for text in values[:limit] if isinstance(text, str)]
        turns.append(entry)
    payload = {"source_facts": _facts(facts), "visual_observation": observation, "draft": Plan.model_validate(draft).model_dump(),
               "previous_turns": turns, "user_message": message}

    def grounded(reply: DialogueReply, sent: dict) -> None:
        Plan.model_validate(reply.proposed_changes)
        if (set(reply.evidence) != set(reply.proposed_changes)
                or any(quote not in sent["user_message"] for quote in reply.evidence.values())):
            raise ValueError("变更缺少本轮用户话语的依据")

    answer = _structured(client, budget, "dialogue", payload, DialogueReply, clean, check=grounded)
    guard()
    return Dialogue(**answer.model_dump(exclude={"evidence"}), observation=observation)


def run_loop(client: AiClient, config: RemixConfig, *, plan: dict, facts: dict, observation: str,
             on_step: Callable[[Step], None], clean: Sanitize) -> Step:
    state = Step(model=client.config.model_text)
    frozen = Plan.model_validate(plan).model_dump()

    def before(calls: int) -> None:
        state.calls = calls
        on_step(state)

    budget = _Budget(config, before)
    fixed = {"fixed_plan": frozen, "source_facts": _facts(facts),
             "visual_observation": observation if config.allow_images else ""}
    problem = confirmation_problem(frozen)
    if problem:
        state.status = "needs_user"
        state.issues = [{"field": "questions", "problem": problem, "fix": "请处理后重新确认方案。"}]
        on_step(state)
        return state

    def review_evidence(result: Review, sent: dict) -> None:
        if result.decision != "pass":
            return
        required = {key for key, value in sent["fixed_plan"].items() if value and key != "questions"}
        if set(result.evidence) != required or any(q not in sent["candidate"] for q in result.evidence.values()):
            raise ValueError("通过结论须附各字段在候选文本中的对应原文")

    def check_candidate(result: Candidate, sent: dict) -> None:
        if not re.search(r"[\u3400-\u9fff]", result.prompt):
            raise ValueError("候选应为中文自然语言指令")
        if clean({"candidate": result.prompt})["candidate"] != result.prompt:
            raise ValueError("候选包含不允许对外传输的信息")

    try:
        if clean({"plan": frozen})["plan"] != frozen:
            state.status = "needs_user"
            state.issues = [{"field": "goal", "problem": "方案含有仅限内网使用的信息。",
                             "fix": "请把相关内容改为允许发送给模型的设计描述，再次确认。"}]
            on_step(state)
            return state
        for index in range(3):
            state.status = "revising" if index else "generating"
            state.revisions = index
            query = {**fixed, "candidate": state.candidate, "issues": state.issues} if index else fixed
            state.candidate = _structured(client, budget, "revise" if index else "generate", query,
                                          Candidate, clean, check=check_candidate).prompt
            state.status = "checking"
            on_step(state)
            review = _structured(client, budget, "review", {**fixed, "candidate": state.candidate},
                                 Review, clean, check=review_evidence)
            state.issues = [issue.model_dump() for issue in review.issues]
            if review.decision == "pass":
                state.status = "ready"
                break
            if review.decision == "needs_user":
                state.status = "needs_user"
                break
            state.status = "unapproved"
    except AiCallError as exc:
        state.status = "failed"
        state.error = exc.message
    on_step(state)
    return state
