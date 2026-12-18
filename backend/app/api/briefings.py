"""仅限管理员的运营简报，复用看板登录、会话和功能开关检查。"""
from contextlib import contextmanager, nullcontext
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response

from app.api.action_tracking import ActionRoute, track
from app.api.dependencies import client_host
from app.api.usage import Login, record_access
from app.db.models import utcnow
from app.errors import AppError
from app.schemas.briefings import Generate, Kind, Revision, SavePreferences, Send, TestTarget
from app.services.briefings import dingtalk, history
from app.services.briefings.delivery import recipient
from app.services.briefings.settings import load, writable
from app.services.oplog import OplogService


def no_cache(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/api/admin/briefings", route_class=ActionRoute, dependencies=[Depends(no_cache)])
ReportId = Annotated[int, Path(ge=1, le=2**63 - 1)]


@contextmanager
def access(request, login, *, write=False):
    service = request.app.state.briefings
    with service.auth.lock if write else nullcontext():
        with record_access(request, login, team=True, write=write) as session:
            if write:
                writable(service.auth)
            yield service, session


@router.get("/settings")
def settings(request: Request, login: Login):
    with access(request, login) as (service, session):
        return service.config.public(session)


@router.put("/settings", dependencies=[track("保存简报配置", "briefing")])
def update(request: Request, login: Login, body: SavePreferences):
    with access(request, login, write=True) as (service, session):
        return service.config.save(session, body, login.user.id, client_host(request))


@router.get("/reports")
def reports(request: Request, login: Login, kind: Kind | None = None,
            page: int = Query(1, ge=1, le=1000000), page_size: int = Query(15, ge=1, le=50)):
    with access(request, login) as (_, session):
        return history.listing(session, page, page_size, kind)


@router.get("/reports/{report_id}")
def report(request: Request, login: Login, report_id: ReportId):
    with access(request, login) as (_, session):
        return history.detail(session, history.find(session, report_id))


@router.post("/reports", dependencies=[track("生成运营简报", "briefing")])
def generate(request: Request, login: Login, body: Generate):
    with access(request, login, write=True) as (service, session):
        cfg, _ = load(session)
        item = service.enqueue(session, cfg, login.user.id, body.kind, body.date, utcnow(), client_host(request))
        return history.detail(session, item)


@router.post("/reports/{report_id}/send", dependencies=[track("发送运营简报", "briefing", "report_id")])
def send(request: Request, login: Login, report_id: ReportId, body: Send):
    with access(request, login, write=True) as (service, session):
        cfg, _ = load(session, body.revision)
        item = history.find(session, report_id)
        service.outbox.enqueue(session, item, cfg, recipient(cfg, body.target_index), login.user.id, retry=body.retry)
        OplogService(session).write(login.user.id, "admin", "请求投递简报", "briefing", str(item.id), None,
            {"retry": body.retry, "revision": cfg.revision, "target_index": body.target_index}, "成功", client_host(request))
        return history.detail(session, item)


def probe(request, login, body):
    test = isinstance(body, TestTarget)
    with access(request, login, write=True) as (service, session):
        cfg, saved = load(session, body.revision)
        kwargs = service.config.credentials(cfg, saved)
        if test:
            target = recipient(cfg, body.target_index)
            kwargs.update(robot_code=cfg.robot_code, target_type=target.type, target_id=target.id,
                          title="设计资产工作台 · 连接测试", text="### 设计资产工作台\n\n这是一条机器人连通性测试消息。")
    try:
        (dingtalk.send if test else dingtalk.check)(**kwargs)
    except dingtalk.DingTalkError as exc:
        raise AppError("ding_failed", str(exc), 502) from None
    except Exception:
        raise AppError("ding_failed", "无法确认钉钉接口状态，请检查网络和目标会话", 502) from None
    return {"message": "钉钉已受理测试消息，请到目标会话核对" if test else "应用凭据有效，未发送消息"}


@router.post("/check", dependencies=[track("校验机器人凭据", "briefing")])
def check(request: Request, login: Login, body: Revision):
    return probe(request, login, body)


@router.post("/test", dependencies=[track("发送机器人测试消息", "briefing")])
def test(request: Request, login: Login, body: TestTarget):
    return probe(request, login, body)
