"""百炼 OpenAI 兼容调用；不记录提示词、图片、API Key 或 NAS 信息。"""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
from io import BytesIO
from importlib.resources import files
import json
import logging
import threading
import time

import httpx
from PIL import Image, UnidentifiedImageError

from app.config import AiConfig
from app.db.database import Database
from app.db.models import AiCall
from app.services.crypto import CryptoError, SecretCipher
from .parsing import FieldDefinition
from .prompts import build_prompt

logger = logging.getLogger("nas_workbench")

_TEST_TOKENS = 256
_SEARCH_TOKENS = {"query": 2048, "rank": 3072, "review": 3072, "category": 512}
_OMNI_TEXT_MODEL = "qwen3.8-omni-flash"
_PROVIDER_ERRORS = {
    "AccessDenied": "账号无调用权限",
    "InvalidApiKey": "API Key 无效",
    "invalid_api_key": "API Key 无效",
    "InvalidParameter": "请求参数不符合模型要求",
    "invalid_request_error": "请求参数不符合模型要求",
    "model_not_found": "模型不存在或未开通",
    "ModelNotFound": "模型不存在或未开通",
    "DataInspectionFailed": "请求未通过模型内容检查",
    "Arrearage": "服务账户欠费",
    "Throttling": "服务限流",
    "rate_limit_exceeded": "服务限流",
}


_search_usage: ContextVar[list[dict[str, object]] | None] = ContextVar("search_usage", default=None)
_query_vectors: ContextVar[dict[tuple[str, str, str], list[float]] | None] = ContextVar("query_vectors", default=None)
_search_deadline: ContextVar[float | None] = ContextVar("search_deadline", default=None)


@contextmanager
def collect_search_usage(timeout_s: float = 12) -> Iterator[list[dict[str, object]]]:
    """一次检索共用墙钟预算，包含排队、向量、可选排序、核验及其间的本地处理。"""
    calls: list[dict[str, object]] = []
    token = _search_usage.set(calls)
    cache_token = _query_vectors.set({})
    deadline_token = _search_deadline.set(time.monotonic() + timeout_s)
    try:
        yield calls
    finally:
        _query_vectors.reset(cache_token)
        _search_deadline.reset(deadline_token)
        _search_usage.reset(token)


@contextmanager
def collect_embedding_usage() -> Iterator[list[dict[str, object]]]:
    """只采集本线程的字段构建用量，沿用向量客户端原有超时和限流。"""
    calls: list[dict[str, object]] = []
    token = _search_usage.set(calls)
    try:
        yield calls
    finally:
        _search_usage.reset(token)


class AiCallError(Exception):
    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.retryable = retryable


class AiResponseFormatError(AiCallError):
    """模型已有回复，但无法按约定的格式读取。"""


class _AttemptError(Exception):
    def __init__(self, message: str, retryable: bool = False, usage: dict[str, object] | None = None,
                 *, error_type: type[AiCallError] = AiCallError) -> None:
        super().__init__(message)
        self.message = message
        self.retryable = retryable
        self.usage = usage or {}
        self.error_type = error_type


@dataclass(frozen=True)
class _Result:
    value: str
    usage: dict[str, object]


class _CallLimiter:
    """所有配置代际共享并发计数；设置变更只约束之后取得的名额。"""
    def __init__(self) -> None:
        self.condition = threading.Condition()
        self.limit = 3
        self.active = 0

    def configure(self, limit: int) -> None:
        with self.condition:
            self.limit = limit
            self.condition.notify_all()

    @contextmanager
    def slot(self, deadline: float | None = None) -> Iterator[None]:
        with self.condition:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            if not self.condition.wait_for(lambda: self.active < self.limit, timeout=remaining):
                raise AiCallError("等待模型调用名额超时")
            self.active += 1
        try:
            yield
        finally:
            with self.condition:
                self.active -= 1
                self.condition.notify_all()


_LIMITER = _CallLimiter()


def validate_review_image(image: bytes) -> None:
    try:
        with Image.open(BytesIO(image), formats=("JPEG",)) as decoded:
            if max(decoded.size) > 1024 or decoded.getexif():
                raise AiCallError("只允许发送长边不超过1024且无EXIF的JPEG送审图")
            decoded.verify()
    except AiCallError:
        raise
    except (OSError, UnidentifiedImageError, ValueError, SyntaxError):
        raise AiCallError("送审图不是可解码的JPEG") from None


def _test_image() -> bytes:
    stream = BytesIO()
    with Image.new("RGB", (128, 128), "blue") as image:
        image.save(stream, format="JPEG")
    return stream.getvalue()


def _usage(body: object) -> dict[str, object]:
    candidate = body.get("usage", {}) if isinstance(body, dict) else {}
    return candidate if isinstance(candidate, dict) else {}


def _text_budget(model: str, tokens: int) -> dict[str, object]:
    if model.strip().casefold() in ("qwen4-max", "qwen4-max-preview"):
        return {"enable_thinking": False, "max_completion_tokens": tokens}
    return {"max_tokens": tokens}


def _direct_answer_budget(model: str, tokens: int) -> dict[str, object]:
    options = _text_budget(model, tokens)
    if model.strip().casefold() == _OMNI_TEXT_MODEL:
        options["reasoning_effort"] = "none"
    return options


def _search_text_options(model: str, tokens: int) -> dict[str, object]:
    """只对已验证的型号启用 JSON Object。Qwen4-Max 在此模式下可能返回顶层数组。"""
    options = _direct_answer_budget(model, tokens)
    if model.strip().casefold() in {
        "qwen3.5-plus", "qwen3.5-flash", "qwen3.6-plus", "qwen3.6-flash",
        "qwen3.7-plus", "qwen3.7-flash", "qwen3.7-max", "qwen3.8-flash", "qwen3.8-max",
    }:
        options.update(enable_thinking=False, response_format={"type": "json_object"})
    return options


def _provider_hint(body: object) -> str:
    if not isinstance(body, dict):
        return ""
    error = body.get("error")
    fields = error if isinstance(error, dict) else body
    for field in ("code", "type"):
        code = fields.get(field)
        if isinstance(code, str) and code in _PROVIDER_ERRORS:
            return f"（{code}，{_PROVIDER_ERRORS[code]}）"
    return ""


def _check_model_error(body: dict[str, object], *, diagnostics: bool) -> None:
    if body.get("error") is not None or body.get("success") is False or body.get("code") not in (
        None, "", 0, "0", 200, "200", "OK", "Success"
    ):
        raise _AttemptError("AI模型返回错误" + (_provider_hint(body) if diagnostics else ""), usage=_usage(body))


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part["text"] for part in content
                       if isinstance(part, dict) and part.get("type", "text") in ("text", "output_text")
                       and isinstance(part.get("text"), str))
    return ""


def _finish(reason: object, usage: dict[str, object]) -> None:
    if reason == "length":
        raise _AttemptError("AI输出截断（length），请检查输出 Token 预算", usage=usage)
    if reason == "content_filter":
        raise _AttemptError("AI模型返回错误：回答未通过内容审核", usage=usage)
    if reason != "stop":
        raise _AttemptError("AI响应格式不兼容：缺少正常结束的文本回答", retryable=True, usage=usage)


def _final_answer(text: str, has_reasoning: bool, reason: object, usage: dict[str, object]) -> _Result:
    _finish(reason, usage)
    if text.strip() and not text.lstrip().lower().startswith("<think>"):
        return _Result(text, usage)
    message = "AI未返回最终回答：仅收到思考结果" if has_reasoning else "AI响应格式不兼容：未返回最终文本"
    raise _AttemptError(message, retryable=True, usage=usage)


def _sse_events(lines: Iterator[str]) -> Iterator[str]:
    parts: list[str] = []
    for line in lines:
        if line.startswith("data:"):
            parts.append(line[5:].removeprefix(" "))
        elif not line and parts:
            yield "\n".join(parts)
            parts.clear()
    if parts:
        yield "\n".join(parts)


def _stream_answer(response: httpx.Response, *, diagnostics: bool) -> _Result:
    chunks: list[str] = []
    has_reasoning = False
    reason: object = None
    usage: dict[str, object] = {}
    for event in _sse_events(response.iter_lines()):
        if event.strip() == "[DONE]":
            break
        try:
            frame = json.loads(event)
        except ValueError:
            raise _AttemptError("AI响应格式不兼容：流式事件不是有效 JSON", retryable=True, usage=usage) from None
        if not isinstance(frame, dict):
            raise _AttemptError("AI响应格式不兼容：流式事件需要 JSON 对象", retryable=True, usage=usage)
        _check_model_error(frame, diagnostics=diagnostics)
        usage = _usage(frame) or usage
        choices = frame.get("choices")
        if not isinstance(choices, list) or (choices and not isinstance(choices[0], dict)):
            raise _AttemptError("AI响应格式不兼容：缺少流式对话结果", retryable=True, usage=usage)
        if not choices:
            continue
        choice = choices[0]
        delta = choice.get("delta")
        if isinstance(delta, dict):
            if delta.get("refusal"):
                raise _AttemptError("AI模型返回错误：模型拒绝回答", usage=usage)
            chunks.append(_text(delta.get("content")))
            has_reasoning |= bool(delta.get("reasoning_content"))
        if choice.get("finish_reason") is not None:
            reason = choice["finish_reason"]
    return _final_answer("".join(chunks), has_reasoning, reason, usage)


def _embedding(body: dict[str, object]) -> list[float]:
    data = body.get("data")
    vector = data[0].get("embedding") if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict) else None
    if (not isinstance(vector, list) or not 1 <= len(vector) <= 8192
            or any(type(value) not in (float, int) or not (-1e30 < value < 1e30) for value in vector)
            or not any(vector)):
        raise _AttemptError("AI响应格式不兼容：向量模型未返回有效向量", retryable=True, usage=_usage(body))
    return vector


def _rerank_order(body: dict[str, object], model: str, count: int) -> list[int]:
    """只接收当前文档的完整排列。百炼从 0 编号，商品核验从 1 编号。"""
    rows = body.get("results")
    if body.get("model", model) != model or not isinstance(rows, list) or len(rows) != count:
        raise _AttemptError("排序模型或返回数量与请求不一致", usage=_usage(body))
    order: list[int] = []
    for row in rows:
        index = row.get("index") if isinstance(row, dict) else None
        score = row.get("relevance_score") if isinstance(row, dict) else None
        if (type(index) is not int or not 0 <= index < count or index + 1 in order
                or type(score) not in (int, float) or not 0 <= score <= 1):
            raise _AttemptError("排序模型返回无效的文档序号或得分", usage=_usage(body))
        order.append(index + 1)
    return order


class AiClient:
    def __init__(self, config: AiConfig, database: Database, cipher: SecretCipher,
                 transport: httpx.BaseTransport | None = None, retry_delay_seconds: float = 0.1) -> None:
        self.config = config.model_copy(deep=True)
        self.database = database
        self.cipher = cipher
        self.retry_delay_seconds = retry_delay_seconds
        self.http = httpx.Client(timeout=config.timeout_s, transport=transport, follow_redirects=False, trust_env=False)
        self._bounded_transport = transport
        self._secret = ""
        _LIMITER.configure(config.concurrency)

    def close(self) -> None:
        self.http.close()
        self._secret = ""

    def activate_limit(self) -> None:
        _LIMITER.configure(self.config.concurrency)

    def _key(self) -> str:
        encrypted = self.config.api_key_enc.get_secret_value()
        if not encrypted:
            raise _AttemptError("尚未设置API Key")
        try:
            key = self.cipher.decrypt(encrypted)
        except CryptoError:
            raise _AttemptError("API Key 解密失败，请重新设置") from None
        if not key:
            raise _AttemptError("尚未设置API Key")
        self._secret = key
        return key

    def _connection(self, endpoint: str, model: str) -> tuple[str, dict[str, str]]:
        if not model.strip():
            raise _AttemptError("模型名尚未配置")
        is_rerank = endpoint == "/reranks"
        search = self.config.search
        if is_rerank and search.rerank_credential == "environment":
            key = search.rerank_env_secret()
            if not key or not key.isascii() or not key.isprintable():
                raise _AttemptError("尚未设置有效的排序服务凭据")
        else:
            key = self._key()
        try:
            base = httpx.URL(search.rerank_base_url if is_rerank else self.config.base_url)
            if base.scheme != "https" or not base.host or base.username or base.password or base.query or base.fragment:
                raise ValueError("接口地址格式不正确")
        except (ValueError, httpx.InvalidURL):
            raise _AttemptError("AI接口地址格式不正确") from None
        return str(base).rstrip("/") + endpoint, {"Authorization": f"Bearer {key}"}

    @contextmanager
    def _request(self, endpoint: str, model: str, payload: dict[str, object],
                 deadline: float | None = None) -> Iterator[httpx.Response]:
        if deadline is not None:
            yield asyncio.run(self._bounded_response(endpoint, model, payload, deadline, "检索"))
            return
        url, headers = self._connection(endpoint, model)
        try:
            with self.http.stream("POST", url, json=payload, headers=headers) as response:
                yield response
        except httpx.ConnectTimeout:
            raise _AttemptError("AI连接超时，未能建立连接", retryable=True) from None
        except httpx.ConnectError:
            raise _AttemptError("无法建立AI连接，请检查网络或TLS证书", retryable=True) from None
        except httpx.TimeoutException:
            raise _AttemptError("AI请求超时", retryable=True) from None
        except httpx.DecodingError:
            raise _AttemptError("AI响应格式不兼容：无法解码响应", retryable=True) from None
        except httpx.HTTPError:
            raise _AttemptError("AI HTTP 请求失败：请求或响应传输中断", retryable=True) from None

    def _response_json(self, response: httpx.Response, *, diagnostics: bool = False) -> dict[str, object]:
        response.read()
        try:
            body: object = response.json()
        except ValueError:
            body = None
        if not response.is_success:
            message = f"AI接口返回HTTP {response.status_code}"
            if diagnostics:
                message += _provider_hint(body)
            raise _AttemptError(message, response.status_code in (408, 429) or response.status_code >= 500,
                                _usage(body))
        if not isinstance(body, dict):
            raise _AttemptError("AI响应格式不兼容：需要 JSON 对象", retryable=True)
        _check_model_error(body, diagnostics=diagnostics)
        return body

    def _post(self, endpoint: str, model: str, payload: dict[str, object], *, diagnostics: bool = False,
              deadline: float | None = None) -> dict[str, object]:
        with self._request(endpoint, model, payload, deadline) as response:
            return self._response_json(response, diagnostics=diagnostics)

    @staticmethod
    def _chat_payload(model: str, payload: dict[str, object]) -> dict[str, object]:
        if model.strip().casefold() == _OMNI_TEXT_MODEL:
            return {**payload, "stream": True, "modalities": ["text"], "stream_options": {"include_usage": True}}
        return payload

    def _chat(self, model: str, payload: dict[str, object], *, diagnostics: bool = False,
              deadline: float | None = None, expect_json_object: bool = False) -> _Result:
        payload = self._chat_payload(model, payload)
        with self._request("/chat/completions", model, payload, deadline) as response:
            result = self._chat_result(response, diagnostics=diagnostics, stream=bool(payload.get("stream")))
        if expect_json_object:
            # 在计量前识别格式错误。具体查询条件、候选序号与证据仍由检索服务严格校验。
            try:
                parsed = json.loads(result.value)
            except (ValueError, RecursionError):
                parsed = None
            if not isinstance(parsed, dict):
                raise _AttemptError("检索模型响应格式不兼容：需要 JSON 对象", usage=result.usage,
                                    error_type=AiResponseFormatError)
        return result

    def _chat_result(self, response: httpx.Response, *, diagnostics: bool, stream: bool) -> _Result:
        if response.is_success and stream and response.headers.get(
            "content-type", ""
        ).split(";", 1)[0].strip().lower() == "text/event-stream":
            return _stream_answer(response, diagnostics=diagnostics)
        body = self._response_json(response, diagnostics=diagnostics)
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise _AttemptError("AI响应格式不兼容：缺少对话结果", retryable=True, usage=_usage(body))
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, dict):
            _finish(choice.get("finish_reason"), _usage(body))
            raise _AttemptError("AI响应格式不兼容：缺少对话消息", retryable=True, usage=_usage(body))
        if message.get("refusal"):
            raise _AttemptError("AI模型返回错误：模型拒绝回答", usage=_usage(body))
        return _final_answer(_text(message.get("content")), bool(message.get("reasoning_content")),
                             choice.get("finish_reason", "stop"), _usage(body))

    def _embedding_test(self, model: str, payload: dict[str, object]) -> _Result:
        body = self._post("/embeddings", model, payload, diagnostics=True)
        _embedding(body)
        if "model" in body and body["model"] != model:
            raise _AttemptError("向量响应的模型与配置不一致", usage=_usage(body))
        return _Result("连接成功", _usage(body))

    def _record(self, model: str, kind: str, milliseconds: int, usage: dict[str, object], success: bool,
                error: str | None, batch_id: int | None, product_id: int | None) -> None:
        def count(name: str, fallback: str = "") -> int:
            value = usage.get(name, usage.get(fallback, 0))
            return value if type(value) is int and value >= 0 else 0
        prompt_tokens = count("prompt_tokens", "input_tokens")
        completion_tokens = count("completion_tokens", "output_tokens")
        total_tokens = count("total_tokens") or prompt_tokens + completion_tokens
        if kind in ("search_rerank", "search_rerank_test", "embed") and not prompt_tokens and not completion_tokens:
            # 百炼文本排序接口通常只返回 total_tokens，全部为输入。
            prompt_tokens = total_tokens
        with self.database.session() as session:
            session.add(AiCall(model=model, kind=kind, batch_id=batch_id, batch_product_id=product_id,
                duration_ms=milliseconds, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                total_tokens=total_tokens, success=success, error=error))
        calls = _search_usage.get()
        if calls is not None:
            calls.append({"kind": kind, "model": model, "input_tokens": prompt_tokens,
                          "output_tokens": completion_tokens, "success": success})
        logged_model = model.replace(self._secret, "[凭据已隐藏]") if self._secret else model
        logger.info("AI调用：模型=%s，用途=%s，耗时=%d毫秒，输入=%d，输出=%d，总计=%d，结果=%s",
                    logged_model, kind, milliseconds, prompt_tokens, completion_tokens, total_tokens, "成功" if success else "失败")

    def _run(self, model: str, kind: str, action: Callable[[], _Result], batch_id: int | None = None,
             product_id: int | None = None, *, retries: int | None = None, deadline: float | None = None) -> str:
        budget = self.config.retries if retries is None else retries
        # 字段索引按限速逐条计费，失败记录留给显式重试；避免透明重试越过限速和预算。
        if deadline is not None or (kind == "embed" and _search_usage.get() is not None):
            budget = 0
        for attempt in range(budget + 1):
            failure: _AttemptError | None = None
            outcome = _Result("", {})
            with _LIMITER.slot(deadline):
                if deadline is not None and time.monotonic() >= deadline:
                    raise AiCallError("检索模型调用预算已耗尽")
                start = time.perf_counter()
                try:
                    outcome = action()
                except _AttemptError as error:
                    failure = error
                elapsed = max(round((time.perf_counter() - start) * 1000), 0)
                self._record(model, kind, elapsed, failure.usage if failure else outcome.usage,
                             failure is None, failure.message if failure else None, batch_id, product_id)
            if failure is None:
                return outcome.value
            if not failure.retryable or attempt >= budget:
                raise failure.error_type(failure.message)
            if self.retry_delay_seconds:
                time.sleep(self.retry_delay_seconds * 2 ** attempt)
        raise AiCallError("AI调用失败")

    async def _bounded_response(self, endpoint: str, model: str, payload: dict, deadline: float,
                                purpose: str) -> httpx.Response:
        """二创和检索使用墙钟时限，涵盖连接、分段响应及流式输出。"""
        url, headers = self._connection(endpoint, model)
        if self._bounded_transport is not None and not isinstance(self._bounded_transport, httpx.AsyncBaseTransport):
            raise _AttemptError(f"当前连接适配器不支持带时限的{purpose}请求")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _AttemptError(f"{purpose}任务已超时")
        try:
            async with asyncio.timeout(remaining), httpx.AsyncClient(
                transport=self._bounded_transport, timeout=min(self.config.timeout_s, remaining),
                follow_redirects=False, trust_env=False,
            ) as http:
                async with http.stream("POST", url, headers=headers, json=payload) as response:
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(content) + len(chunk) > 2 * 1024 * 1024:
                            raise _AttemptError("模型响应过大")
                        content.extend(chunk)
                    if time.monotonic() >= deadline:
                        raise TimeoutError
                    return httpx.Response(response.status_code, content=bytes(content), headers={
                        "content-type": response.headers.get("content-type", "")
                    })
        except (TimeoutError, httpx.TimeoutException):
            raise _AttemptError(f"{purpose}模型请求超时", retryable=True) from None
        except httpx.HTTPError:
            raise _AttemptError(f"{purpose}模型连接失败", retryable=True) from None

    async def _bounded_chat(self, model: str, payload: dict, deadline: float) -> _Result:
        payload = self._chat_payload(model, payload)
        response = await self._bounded_response("/chat/completions", model, payload, deadline, "二创")
        return self._chat_result(response, stream=bool(payload.get("stream")), diagnostics=False)

    def remix_once(self, kind: str, instruction: str, data: dict, *, image: bytes | None,
                   deadline: float, before_request: Callable[[], None]) -> str:
        model = self.config.model_vision if image is not None else self.config.model_text
        if not model.strip() or not self.config.api_key_enc.get_secret_value():
            raise AiCallError("模型未配置，请在 AI 设置中填写所需模型和 API Key")
        content: object = json.dumps(data, ensure_ascii=False)
        if image is not None:
            validate_review_image(image)
            content = [{"type": "text", "text": content}, {"type": "image_url", "image_url": {
                "url": "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")}}]
        payload = {"model": model, **_direct_answer_budget(model, 4096), "messages": [
            {"role": "system", "content": instruction}, {"role": "user", "content": content}]}
        with _LIMITER.slot(deadline):
            before_request()
            start = time.monotonic()
            if start >= deadline:
                raise AiCallError("二创模型请求超时")
            try:
                result = asyncio.run(self._bounded_chat(model, payload, deadline))
            except _AttemptError as error:
                self._record(model, "remix_" + kind, round((time.monotonic() - start) * 1000),
                             error.usage, False, error.message, None, None)
                raise AiCallError(error.message, retryable=error.retryable) from None
            self._record(model, "remix_" + kind, round((time.monotonic() - start) * 1000),
                         result.usage, True, None, None, None)
            return result.value

    def generate(self, image: bytes, fields: list[FieldDefinition], items: list[dict[str, object]] | None = None,
                 filename: str = "", batch_id: int | None = None, product_id: int | None = None, *, pre_description: str) -> str:
        validate_review_image(image)
        prompt = build_prompt(fields, items)
        # filename 专用于假模型，不得进入真实请求。
        content = [{"type": "text", "text": json.dumps({"pre_description": pre_description}, ensure_ascii=False)},
                   {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")}}]
        model = self.config.model_vision
        payload: dict[str, object] = {"model": model, "messages": [
            {"role": "system", "content": prompt}, {"role": "user", "content": content}]}
        return self._run(model, "set" if items is not None else "item", lambda: self._chat(model, payload), batch_id, product_id)

    def embed(self, text: str, batch_id: int | None) -> list[float]:
        model = self.config.model_embed.strip()
        # 入库与建索引不在检索上下文中，继续使用原重试策略。
        deadline = _search_deadline.get()
        cache = _query_vectors.get()
        key = (model, self.config.model_embed_version, text.strip())
        if cache is not None and key in cache:
            return list(cache[key])
        if deadline and any(call["kind"] == "embed" for call in _search_usage.get() or []):
            if not self.group_vector_available:
                raise AiCallError("补充查询向量已达到上限或剩余时间不足")
            deadline = self._search_limit()
        elif deadline:
            deadline = self._recall_limit()

        def action() -> _Result:
            body = self._post("/embeddings", model, {"model": model, "input": text}, deadline=deadline)
            vector = _embedding(body)
            if body.get("model") != model:
                raise _AttemptError("向量响应的模型与配置不一致", usage=_usage(body))
            return _Result(json.dumps(vector), _usage(body))

        result = json.loads(self._run(model, "embed", action, batch_id, deadline=deadline))
        if cache is not None:
            cache[key] = list(result)
        return result

    def _search_limit(self, *, reserve_verification: bool = False) -> float:
        timeout = self.config.search.timeout_s
        deadline = _search_deadline.get() or (time.monotonic() + timeout)
        # 可选排序不能占用最后核验所需的时间。
        return deadline - min(4, timeout / 3) if reserve_verification else deadline

    def _recall_limit(self) -> float:
        # 查询理解和首次向量都有本地替代。各自给其他召回通道留出剩余时间的三分之一，
        # 最多留 4 秒。剩余不足 1.5 秒时不再切分，沿用原总时限。
        deadline = self._search_limit()
        remaining = deadline - time.monotonic()
        return deadline - min(4, remaining / 3) if remaining >= 1.5 else deadline

    def _optional_search(self, kind: str, deadline: float) -> bool:
        return (not isinstance(self, FakeAiClient) and deadline - time.monotonic() >= 0.5
                and not any(row["kind"] == kind for row in _search_usage.get() or []))

    @property
    def group_vector_available(self) -> bool:
        return (not isinstance(self, FakeAiClient)
                and self._search_limit() - time.monotonic() >= 0.5
                and 1 <= sum(call["kind"] == "embed" for call in _search_usage.get() or []) < 6)

    @property
    def review_available(self) -> bool:
        return bool(self.config.search.review_model) and self._optional_search("search_review", self._search_limit())

    @property
    def category_check_available(self) -> bool:
        # 已单独配置复核模型时沿用原复核通道。默认只补判一次，沿用原核验模型和总时限。
        return not self.config.search.review_model and self._optional_search("search_category", self._search_limit() - 1)

    @property
    def rerank_available(self) -> bool:
        return self.config.search.rerank_enabled and self._optional_search(
            "search_rerank", self._search_limit(reserve_verification=True))

    def search_rerank(self, query: str, documents: list[str]) -> list[int]:
        """输入是检索服务已授权、脱敏的短文本，输出只用于安排核验顺序。"""
        if not self.rerank_available:
            raise AiCallError("本次检索未启用专用排序或可用预算不足")
        if (not isinstance(query, str) or not query.strip() or not isinstance(documents, list) or not 1 <= len(documents) <= 60
                or any(not isinstance(item, str) or not item.strip() for item in documents)):
            raise AiCallError("排序需要有效的查询和候选文本")
        deadline = self._search_limit(reserve_verification=True)
        model = self.config.search.rerank_model
        action = lambda: self._rerank_result(query, documents, deadline=deadline)
        return json.loads(self._run(model, "search_rerank", action, deadline=deadline))

    def _rerank_result(self, query: str, documents: list[str], *, deadline: float, diagnostics: bool = False) -> _Result:
        model = self.config.search.rerank_model
        payload = {"model": model, "query": query, "documents": documents, "top_n": len(documents),
                   "return_documents": False, "instruct": (
                       "Rank design products by how well the product itself satisfies the requested object and "
                       "its mandatory attributes. Distinguish it from accessories, packaging and printed motifs. "
                       "Preferences break ties. A shared attribute alone is insufficient when a product is named.")}

        body = self._post("/reranks", model, payload, deadline=deadline, diagnostics=diagnostics)
        return _Result(json.dumps(_rerank_order(body, model, len(documents))), _usage(body))

    def search_chat(self, task: str, data: dict[str, object]) -> str:
        if task == "review" and not self.review_available:
            raise AiCallError("本次检索未启用额外复核或可用预算不足")
        if task == "category" and not self.category_check_available:
            raise AiCallError("本次检索无法追加品类判别")
        deadline = self._recall_limit() if task == "query" else self._search_limit()
        path = {"query": "query_understanding.txt", "category": "category_check.txt"}.get(task, "ranking.txt")
        instruction = files("app").joinpath("prompts", path).read_text(encoding="utf-8")
        model = {"query": self.config.search_query_model, "rank": self.config.search_verify_model,
                 "category": self.config.search_verify_model,
                 "review": self.config.search.review_model}[task]
        payload = {"model": model, "temperature": 0, **_search_text_options(model, _SEARCH_TOKENS[task]), "messages": [
            {"role": "system", "content": instruction},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
        ]}
        return self._run(model, "search_" + task, lambda: self._chat(
            model, payload, deadline=deadline, expect_json_object=True), deadline=deadline)

    def briefing_once(self, instruction: str, data: dict, validate: Callable[[str], str]) -> str:
        """单次简报调用。排队和流式响应共用墙钟预算，验收完成后记录实际用量。"""
        model = self.config.model_text
        if not model.strip() or not self.config.api_key_enc.get_secret_value():
            raise AiCallError("请先设置百炼文本模型和 API Key")
        deadline = time.monotonic() + min(30, self.config.timeout_s)
        payload = self._chat_payload(model, {
            "model": model, "temperature": 0, **_search_text_options(model, 768),
            "messages": [{"role": "system", "content": instruction},
                         {"role": "user", "content": json.dumps(data, ensure_ascii=False, allow_nan=False)}],
        })

        def action() -> _Result:
            response = asyncio.run(self._bounded_response("/chat/completions", model, payload, deadline, "简报"))
            result = self._chat_result(response, stream=bool(payload.get("stream")), diagnostics=False)
            try:
                return _Result(validate(result.value), result.usage)
            except (ValueError, RecursionError):
                raise _AttemptError("简报分析未通过校验", usage=result.usage,
                                    error_type=AiResponseFormatError) from None

        return self._run(model, "briefing", action, retries=0, deadline=deadline)

    def test_models(self) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        models = [("vision", self.config.model_vision), ("text", self.config.model_text), ("embed", self.config.model_embed)]
        search = self.config.search
        # 仅探测部署显式指定的额外模型，共用一个文本型号只测一次。
        seen = {self.config.model_text}
        for role, name in (("search_query", search.query_model), ("search_verify", search.verify_model),
                           ("search_review", search.review_model)):
            if name and name not in seen:
                models.append((role, name))
                seen.add(name)
        if search.rerank_enabled:
            models.append(("search_rerank", search.rerank_model))
        for kind, model in models:
            deadline = self._search_limit() if kind.startswith("search_") else None
            payload: dict[str, object] = {"model": model}
            if kind == "embed":
                payload["input"] = "连接测试"
                action = lambda model=model, payload=payload: self._embedding_test(model, payload)
            elif kind == "search_rerank":
                action = lambda: self._rerank_result("蓝色方块", ["白色圆形", "蓝色方块"], deadline=deadline,
                                                     diagnostics=True)
            else:
                content: object = "仅回复好"
                if kind == "vision":
                    content = [{"type": "text", "text": "请用一句话回答图片的主色。"}, {"type": "image_url", "image_url": {
                        "url": "data:image/jpeg;base64," + base64.b64encode(_test_image()).decode("ascii")}}]
                if kind.startswith("search_"):
                    content = '只回复 JSON 对象 {"ok":true}'
                    payload.update(_search_text_options(model, _TEST_TOKENS))
                else:
                    payload.update(_direct_answer_budget(model, _TEST_TOKENS))
                payload["messages"] = [{"role": "user", "content": content}]
                action = lambda model=model, payload=payload: self._chat(
                    model, payload, diagnostics=True, deadline=deadline, expect_json_object=kind.startswith("search_"))
            try:
                self._run(model, f"{kind}_test", action, retries=0, deadline=deadline)
                rows.append({"kind": kind, "model": model, "success": True, "error": None})
            except AiCallError as error:
                rows.append({"kind": kind, "model": model, "success": False, "error": error.message})
        return rows


class FakeAiClient(AiClient):
    """固定的本地假模型，用文件名或描述选择演示结果。"""
    def __init__(self, config: AiConfig, database: Database, cipher: SecretCipher,
                 transport: httpx.BaseTransport | None = None, retry_delay_seconds: float = 0) -> None:
        super().__init__(config, database, cipher, transport, retry_delay_seconds)

    def remix_once(self, kind: str, instruction: str, data: dict, *, image: bytes | None,
                   deadline: float, before_request: Callable[[], None]) -> str:
        raise AiCallError("开发模式未连接二创模型；请在已配置百炼的试用环境中体验")

    def briefing_once(self, instruction: str, data: dict, validate: Callable[[str], str]) -> str:
        model = self.config.model_text or "fake-text"

        def action() -> _Result:
            if "fail" in model.casefold():
                raise _AttemptError("假文本模型调用失败")
            choices = [{"metric": item["key"], "action": 0} for item in data["metrics"][:data["limit"]]]
            return _Result(validate(json.dumps({"highlights": choices})), {})

        return self._run(model, "briefing", action, retries=0)

    def generate(self, image: bytes, fields: list[FieldDefinition], items: list[dict[str, object]] | None = None,
                 filename: str = "", batch_id: int | None = None, product_id: int | None = None, *, pre_description: str) -> str:
        validate_review_image(image)
        name = filename.casefold()
        def action() -> _Result:
            if "调用失败" in name or "fail" in name:
                raise _AttemptError("假模型调用失败", retryable=True)
            choices = ("保温杯", "雨伞", "茶具套装")
            category = choices[int(hashlib.sha256(filename.encode()).hexdigest()[:8], 16) % len(choices)]
            defaults = {"category": category, "material": "陶瓷、胡桃木", "color": "中国红、哑光黑", "style": "极简、国潮",
                "festival": "", "audience": "企业客户、员工", "usage_scene": "商务社交、日常居家", "size": "约20cm高",
                "craft": "烫金、激光雕刻", "material_name": "双层玻璃杯", "structure": "杯身加杯盖"}
            tags = {field["key"]: defaults.get(field["key"], "演示" + field["label"]) for field in fields}
            if fields and ("无法判断" in name or "uncertain" in name):
                tags[fields[0]["key"]] = "无法判断"
            relations = [item["index"] for item in items or [] if type(item.get("index")) is int]
            if "空关系" in name or "empty_relation" in name:
                relations = []
            result = {"tags": tags, "free_text": "具有清晰外观的商品，适合商务社交和日常居家。",
                "multi_object": "一图多品" in name or "multi" in name, "relation_items": relations,
                "description_conflict": "描述冲突" in pre_description}
            return _Result(json.dumps(result, ensure_ascii=False), {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})
        return self._run(self.config.model_vision or "fake-vision", "set" if items is not None else "item", action, batch_id, product_id)

    def embed(self, text: str, batch_id: int | None) -> list[float]:
        model = self.config.model_embed.strip() or "fake-embed"
        def action() -> _Result:
            if "向量失败" in text:
                raise _AttemptError("假向量模型调用失败", retryable=True)
            vector = [byte / 127.5 - 1 for byte in hashlib.sha256(text.encode("utf-8")).digest()]
            return _Result(json.dumps(vector), {"prompt_tokens": 1, "total_tokens": 1})
        return json.loads(self._run(model, "embed", action, batch_id))

    def search_chat(self, task: str, data: dict[str, object]) -> str:
        model = self.config.model_text or "fake-text"

        def action() -> _Result:
            query = str(data["query"])
            if f"假{task}失败" in query or "fail" in model.lower():
                raise _AttemptError("假文本模型调用失败", retryable=False)
            from app.services.search.plan import Plan, build_plan
            from app.services.search.evidence import direct_check
            from app.schemas.search import SearchGroup
            examples = {"festival": ["春节", "过年", "新年"], "audience": ["商务客户", "企业客户", "送领导"],
                        "color": ["红色", "中国红", "红"], "material": ["陶瓷", "瓷器"],
                        "style": ["极简", "简约"], "usage_scene": ["商务社交", "日常居家"]}
            if task in ("rank", "review"):
                groups = [SearchGroup.model_validate(g) for g in data["groups"]]
                synonyms = {word: terms for terms in examples.values() for word in terms}
                checks, order = [], []
                for row in data["candidates"]:
                    check = direct_check(row["index"], list(row["evidence"].values()), groups, synonyms)
                    if check.decision == "pass":
                        if len(order) == 10:
                            continue
                        order.append(check.index)
                    if not data["compact"] or check.decision == "pass":
                        checks.append(check.model_dump(exclude_defaults=True))
                answer = {"checks": checks, "order": order}
            else:
                # 假模型只供开发验收，正式字段值由人工填写并由真实模型解释。
                fields = {}
                remaining = query
                for key, variants in examples.items():
                    if any(term in query for term in variants):
                        fields[key] = variants
                        for term in variants:
                            remaining = remaining.replace(term, " ")
                plan, _ = build_plan(query, Plan(fields=fields,
                    keywords=[term for term in remaining.split() if 2 <= len(term) <= 50][:12]), set())
                answer = plan.model_dump()
            return _Result(json.dumps(answer, ensure_ascii=False), {"prompt_tokens": 8, "completion_tokens": 8})

        return self._run(model, "search_" + task, action)

    def test_models(self) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        for kind, configured in (("vision", self.config.model_vision), ("text", self.config.model_text), ("embed", self.config.model_embed)):
            model = configured or f"fake-{kind}"
            try:
                def action() -> _Result:
                    if "fail" in model.casefold() or "失败" in model:
                        raise _AttemptError("假模型连接测试失败")
                    return _Result("连接成功", {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})
                self._run(model, f"{kind}_test", action, retries=0)
                rows.append({"kind": kind, "model": model, "success": True, "error": None})
            except AiCallError as error:
                rows.append({"kind": kind, "model": model, "success": False, "error": error.message})
        return rows
