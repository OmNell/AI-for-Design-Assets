"""业务请求的受理及结果分开提交，业务事务回滚后仍可追溯。"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.database import Database
from app.db.models import ActiveAction, Oplog, User
from app.errors import AppError
from app.services.oplog import OplogService
from app.services.usage import record_activity


class ActionReceipts:
    def __init__(self, database: Database) -> None:
        self.database = database

    def start(self, actor: User, host: str, action: str, target: str, target_id: str | None,
              scope: str | None) -> int:
        with self.database.session() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            record_activity(session, actor.id)
            existing = (session.scalar(select(ActiveAction.receipt_id).where(ActiveAction.scope == scope))
                        if scope else None)
            log = OplogService(session).write(actor.id, ",".join(actor.roles), action + "请求", target,
                target_id, None, {"receipt_id": existing} if existing else None,
                "重复请求" if existing else "已受理", host)
            if existing is None:
                session.add(ActiveAction(receipt_id=log.id, scope=scope))
            identifier = log.id
        if existing is not None:
            raise AppError("action_in_progress", f"该操作正在处理中，受理编号 #{existing}。", 409,
                           {"receipt_id": existing, "attempt_id": identifier})
        return identifier

    def refused(self, action: str, target: str, target_id: str | None, host: str, error: AppError) -> None:
        with self.database.session() as session:
            OplogService(session).write(None, "anonymous", action + "请求", target, target_id, None,
                {"code": error.code, "message": error.message}, "未受理", host)

    @staticmethod
    def _finish(session: Session, active: ActiveAction, result: str, code: str | None, reason: str) -> None:
        original = session.get(Oplog, active.receipt_id)
        detail = {"receipt_id": active.receipt_id, "message": reason}
        if code:
            detail["code"] = code
        OplogService(session).write(original.user_id, original.role, original.action, original.object_type,
                                    original.object_id, None, detail, result, original.client_host)
        session.delete(active)

    def finish(self, identifier: int, result: str, code: str | None = None, reason: str = "") -> None:
        with self.database.session() as session:
            active = session.get(ActiveAction, identifier)
            if active:
                self._finish(session, active, result, code, reason)

    def recover(self) -> None:
        # 单工作进程启动、接收请求前执行。业务事务可能已提交，所以不自动重放操作。
        with self.database.session() as session:
            for active in session.scalars(select(ActiveAction)).all():
                self._finish(session, active, "待核实", "service_restarted", "服务重启，请核对业务状态及任务记录。")
