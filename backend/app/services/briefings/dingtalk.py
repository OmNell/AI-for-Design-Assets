"""钉钉企业内部应用机器人。发送已预览的 Markdown，凭据只随当次请求使用。"""
from __future__ import annotations

import asyncio
import json

import httpx

MESSAGE_BYTES = 3500


class DingTalkError(Exception):
    """仅携带可展示的诊断。unknown 表示可能已受理，不能自动重发。"""

    def __init__(self, message: str, *, unknown: bool = False) -> None:
        super().__init__(message)
        self.unknown = unknown


def _valid_id(value: str) -> bool:
    return bool(value and len(value) <= 512 and "://" not in value and value.isprintable()
                and not any(c.isspace() for c in value))


async def _post(http: httpx.AsyncClient, path: str, body: dict, token: str = "") -> dict:
    sending = bool(token)
    headers = {"x-acs-dingtalk-access-token": token} if sending else {}
    try:
        async with asyncio.timeout(10), http.stream("POST", path, json=body, headers=headers) as response:
            status = response.status_code
            if not response.is_success:
                if status == 429:
                    raise DingTalkError("钉钉接口限流，请稍后再试")
                # 重定向也不能证明消息未被受理。只把明确的客户端拒绝记为可重试失败。
                if sending and (not response.is_client_error or status == 408):
                    raise DingTalkError("钉钉未确认是否受理，请先核对会话", unknown=True)
                if sending:
                    raise DingTalkError("钉钉拒绝发送，请检查机器人权限、收件目标和应用可见范围")
                raise DingTalkError("钉钉认证失败，请检查企业应用的 Client ID 和 Client Secret")
            raw = bytearray()
            async for chunk in response.aiter_bytes():
                if len(raw) + len(chunk) > 65536:
                    raise ValueError
                raw.extend(chunk)
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        raise DingTalkError("无法连接钉钉，请检查网络和 TLS 证书") from None
    except (TimeoutError, httpx.HTTPError, ValueError, RecursionError):
        if sending:
            raise DingTalkError("未取得完整的钉钉发送回执，请先核对会话", unknown=True) from None
        raise DingTalkError("钉钉认证超时或响应异常，尚未发送消息") from None
    # 原始响应可能回显账号、密钥或消息内容，禁止拼入日志或错误。
    if (data.get("code") not in (None, 0, "0", "OK", "Success") or data.get("errcode") not in (None, 0, "0")
            or data.get("success") is False or data.get("error")):
        raise DingTalkError("钉钉未接受消息，请检查机器人和收件权限" if sending else "钉钉认证失败，请检查应用凭据")
    return data


async def _request(client_id: str, client_secret: str, message: dict | None,
                   transport: httpx.AsyncBaseTransport | None) -> None:
    if not _valid_id(client_id) or not _valid_id(client_secret):
        raise DingTalkError("请先填写有效的钉钉应用凭据")
    async with httpx.AsyncClient(base_url="https://api.dingtalk.com/v1.0/", timeout=8, trust_env=False,
                                 follow_redirects=False, transport=transport) as http:
        auth = await _post(http, "oauth2/accessToken", {"appKey": client_id, "appSecret": client_secret})
        token = auth.get("accessToken")
        if not isinstance(token, str) or not token.isascii() or not _valid_id(token):
            raise DingTalkError("未取得有效的钉钉应用令牌")
        if message is None:
            return
        group = "openConversationId" in message
        path = "robot/groupMessages/send" if group else "robot/oToMessages/batchSend"
        result = await _post(http, path, message, token)
        # 单聊按单个 userId 投递。即使 HTTP 200 且有查询号，也必须先排除拒发名单。
        if result.get("flowControlledStaffIdList"):
            raise DingTalkError("钉钉已对收件人限流，请稍后再试")
        if result.get("invalidStaffIdList") or result.get("filteredStaffIdList"):
            raise DingTalkError("钉钉未接受该收件人，请检查企业内 userId 和应用可见范围")
        key = result.get("processQueryKey")
        if not isinstance(key, str) or not key.strip():
            raise DingTalkError("钉钉未返回受理编号，请先核对会话", unknown=True)


def check(*, client_id: str, client_secret: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
    """仅验证企业应用凭据，无法据此判定机器人是否有权向目标发消息。"""
    asyncio.run(_request(client_id, client_secret, None, transport))


def send(*, client_id: str, client_secret: str, robot_code: str, target_type: str, target_id: str,
         title: str, text: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
    """一次仅对一个群或企业成员发送。返回代表钉钉已受理，不代表对方已读。"""
    if target_type not in {"group", "user"} or not _valid_id(target_id) or not _valid_id(robot_code):
        raise DingTalkError("请填写有效的 Robot Code 和收件目标")
    if not text.strip() or not title.strip() or len(text.encode()) > MESSAGE_BYTES or len(title.encode()) > 128:
        raise DingTalkError("简报消息为空或过长，请缩短后再发送")
    target = {"openConversationId": target_id} if target_type == "group" else {"userIds": [target_id]}
    message = {
        **target, "robotCode": robot_code, "msgKey": "sampleMarkdown",
        "msgParam": json.dumps({"title": title, "text": text}, ensure_ascii=False),
    }
    asyncio.run(_request(client_id, client_secret, message, transport))
