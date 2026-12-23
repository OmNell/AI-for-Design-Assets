"""从追加式操作日志中提取敏感事件。完整日志只供原管理页面使用。"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import NamedTuple

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.db.models import AccessLog, Oplog, User
from app.services.features.registry import FEATURES
from app.services.usage import CST, _local


class Event(NamedTuple):
    category: str
    summary: str
    high: bool = False


# 只收录明确允许的业务结果，不将每次受理、重试、已处理回执再计为一次变更。
EVENTS = {
    "修改简报设置": Event("config", "已更新运营简报或投递设置"),
    "投递运营简报": Event("transfer", "钉钉简报投递记录，请在运营简报核查回执"),
    "登录": Event("access", "账号验证未通过，无法确认发起人身份"),
    "修改角色": Event("access", "已保存账号权限设置", True),
    "更换批次责任人": Event("access", "已调整批次责任人"),
    "修改功能开关": Event("config", "已更新功能开关", True),
    "修改 AI 设置": Event("config", "已保存 AI 配置", True),
    "更新系统参数": Event("config", "已保存工作台运行参数", True),
    "保存 NAS 配置": Event("config", "新配置待重启后复检", True),
    "启动 NAS 配置复检": Event("config", "已复检存储配置", True),
    "修改标签字段": Event("config", "已调整标签字段的说明或顺序"),
    "修改企业行业对照表": Event("config", "已保存行业和企业的归属信息"),
    "切换正式向量索引": Event("config", "正式检索已切换到新索引", True),
    "回滚正式向量索引": Event("config", "正式检索已切回此前的索引", True),
    "终止批次": Event("asset", "已终止该批次", True),
    "修改存放位置": Event("asset", "终审调整了归档位置"),
    "移除主图": Event("asset", "从待核对批次移除主图"),
    "发布入库后操作": Event("asset", "已发布审核通过的资产变更"),
    "入库后操作异常": Event("asset", "资产变更执行异常，请核查批次进度", True),
    "双审确认外部覆盖文件": Event("asset", "已通过双审确认外部文件覆盖", True),
    "终审确认作废并立即物理删除": Event("asset", "终审已同意立即删除，执行结果以删除记录为准", True),
    "确认物理删除并继续": Event("asset", "终审确认继续执行删除任务", True),
    "暂停物理删除任务": Event("asset", "删除任务已暂停", True),
    "完成预期文件删除": Event("asset", "已完成文件物理删除", True),
    "完成临时区清理": Event("asset", "已完成临时区清理", True),
    "临时区清理中断": Event("asset", "清理中断，请核对剩余文件", True),
    "下载文件": Event("transfer", "已放行正式文件下载，未核实接收端保存状态"),
    "文件传输中断": Event("transfer", "正式文件传输过程中断"),
    "NAS 文件下载": Event("transfer", "NAS 文件下载请求"),
    "解析永久链接": Event("transfer", "通过永久链接访问资产"),
    "导出二创包": Event("transfer", "已生成二创导出包"),
    "下载二创原图": Event("transfer", "已放行二创原图下载"),
    "导出操作日志": Event("transfer", "已生成操作日志报表", True),
    "导出搜索日志": Event("transfer", "已生成搜索日志报表", True),
    "导出使用日报": Event("transfer", "已生成使用日报"),
    "手动触发维护": Event("recovery", "已提交备份任务，核验结果以备份记录为准"),
    "任务执行失败": Event("recovery", "备份或恢复任务执行失败，请核对任务记录", True),
    "下载已验证备份": Event("recovery", "备份已通过完整性检查，已放行下载", True),
    "备份验证通过": Event("recovery", "已核对 NAS 备份与本地登记信息"),
    "请求资产恢复操作": Event("recovery", "已提交恢复任务，执行结果以任务记录为准", True),
    "从 NAS 正式档案恢复资产": Event("recovery", "已恢复正式资产", True),
    "档案修复并核验": Event("recovery", "已修复档案并完成核验", True),
}

# 业务事务回滚时通常只留下失败回执。
REQUESTS = {
    "修改账号角色请求": "修改角色", "变更批次责任人请求": "更换批次责任人",
    "更新功能开关请求": "修改功能开关", "保存模型配置请求": "修改 AI 设置",
    "更新系统参数请求": "更新系统参数", "应用存储配置请求": "保存 NAS 配置",
    "保存标签字段请求": "修改标签字段", "保存企业行业对照表请求": "修改企业行业对照表",
    "终止批次请求": "终止批次", "移除商品主图请求": "移除主图",
    "设置审核存放位置请求": "修改存放位置", "提交恢复任务请求": "请求资产恢复操作",
    "执行维护任务请求": "手动触发维护",
    "执行业务变更请求": "发布入库后操作", "执行临时区清理请求": "完成临时区清理",
}
OBJECTS = {
    "briefing": "运营简报",
    "maintenance": "备份任务", "user": "账号", "job": "任务", "settings": "工作台设置", "company_map": "企业对照表",
    "batch": "批次", "batch_product": "批次商品", "project": "项目", "product": "商品",
    "file": "文件", "nas_file": "NAS 访问记录", "backup": "备份", "recovery": "恢复任务",
    "tag_fields": "字段版本", "embedding_index": "向量索引", "cleanup": "清理计划",
    "remix_session": "二创会话", "usage": "使用日报", "oplog": "操作日志", "search_log": "搜索日志",
}


def read_sensitive(session: Session, start: date, end: date, *, user_id: int | None = None,
                   category: str | None = None, result: str | None = None, level: str | None = None,
                   q: str = "", page: int = 1, page_size: int = 20) -> dict:
    """按北京时间日期闭区间读取。汇总和分页使用同一份日志快照。"""
    def utc_start(day: date) -> datetime:
        return datetime.combine(day, time.min, CST).astimezone(timezone.utc).replace(tzinfo=None)

    rules = {**EVENTS, **{key: EVENTS[event] for key, event in REQUESTS.items()}}
    allowed = [key for key, event in rules.items() if not category or event.category == category]
    act, state = Oplog.action, Oplog.result
    # 登录失败时 user_id 是被尝试的账号，不能把尝试者认定成账号本人。
    actor = case((Oplog.role == "anonymous", None), else_=Oplog.user_id)
    high = or_(act.in_([key for key, event in rules.items() if event.high]),
               and_(act == "发布入库后操作", Oplog.after["kind"].as_string().in_(("purge", "void", "restore"))),
               and_(act == "修改企业行业对照表", or_(func.json_array_length(Oplog.after, "$.deleted_company_ids") > 0,
                                                        func.json_array_length(Oplog.after, "$.deleted_industry_ids") > 0)))
    # 正式文件的记录是下载授权事件，NAS 浏览器的记录则能按访问编号核对实际发送结果。
    status = case(
        (AccessLog.delivery == "sent", "success"),
        (AccessLog.delivery.in_(("interrupted", "failed")), "failed"),
        (and_(act == "下载文件", Oplog.after["outcome"].as_string() == "warning"), "success"),
        (act == "启动 NAS 配置复检", case((Oplog.after["state"].as_string() == "active", "success"), else_="failed")),
        (state.in_(("失败", "中断", "未受理", "异常", "拦截")), "failed"),
        (state == "成功", "success"),
        else_="pending",
    )
    events = (select(Oplog.id, Oplog.ts, actor.label("actor"), case((high, "high"), else_="normal").label("level"),
                     status.label("result"), AccessLog.delivery)
              .outerjoin(AccessLog, and_(act == "NAS 文件下载", Oplog.object_type == "nas_file",
                                         AccessLog.id == Oplog.object_id, AccessLog.user_id == Oplog.user_id,
                                         AccessLog.kind == "nas_download"))
              .where(Oplog.ts >= utc_start(start), Oplog.ts < utc_start(end + timedelta(days=1)),
                     act.in_(allowed), or_(act != "登录", state == "失败"),
                     or_(act.not_in(REQUESTS), state.in_(("失败", "中断", "未受理", "待核实")))))
    # 维护入口还承担巡检，任务队列更包含大量普通缩略图与 AI 任务。
    events = events.where(
        or_(act != "手动触发维护", Oplog.after["kind"].as_string() == "backup"),
        or_(act != "执行维护任务请求", Oplog.object_id == "backup"),
        or_(act != "任务执行失败", Oplog.after["kind"].as_string().in_(("backup", "asset_recovery", "asset_recovery_apply"))),
    )
    # 清理中断会先写业务结果再写失败回执。同一受理区间内只保留业务结果。
    inner = aliased(Oplog)
    interrupted = select(inner.id).where(inner.action == "临时区清理中断",
        inner.object_type == "cleanup", inner.object_id == Oplog.object_id, inner.user_id == Oplog.user_id,
        inner.id > Oplog.after["receipt_id"].as_integer(), inner.id < Oplog.id).exists()
    events = events.where(or_(act != "执行临时区清理请求", ~interrupted))
    if user_id is not None:
        events = events.where(actor == user_id)
    if term := q.strip():
        matches = [act.icontains(term, autoescape=True), User.username.icontains(term, autoescape=True),
                   User.display_name.icontains(term, autoescape=True)]
        identifier = term.removeprefix("#")
        if identifier.isascii() and identifier.isdecimal() and len(identifier) <= 19:
            matches.append(Oplog.object_id == identifier)
        events = events.outerjoin(User, User.id == actor).where(or_(*matches))

    rows = events.subquery()
    filters = []
    if result:
        filters.append(rows.c.result == result)
    if level:
        filters.append(rows.c.level == level)
    total, concerns, failed = session.execute(select(
        func.count(), func.count().filter(rows.c.level == "high"), func.count().filter(rows.c.result == "failed")
    ).select_from(rows).where(*filters)).one()
    # 执行分页后再读取当前页日志的业务快照，不在内存中遍历历史 JSON。
    visible = select(rows).where(*filters).order_by(rows.c.ts.desc(), rows.c.id.desc()).limit(
        page_size).offset((page - 1) * page_size).subquery()
    subject = aliased(User)
    query = (select(Oplog, visible.c.level, visible.c.result, visible.c.delivery, User.username, User.display_name,
                    subject.username)
             .join(visible, Oplog.id == visible.c.id).outerjoin(User, User.id == visible.c.actor)
             .outerjoin(subject, and_(act == "修改角色", Oplog.object_type == "user", subject.id == Oplog.object_id))
             .order_by(visible.c.ts.desc(), visible.c.id.desc()))
    items = []
    for row, severity, outcome, delivery, username, display_name, subject_name in session.execute(query):
        event = rules[row.action]
        if username is None:
            display_name = "系统" if row.role == "system" else "身份未核实"
        target = OBJECTS.get(row.object_type, "工作台")
        oid = row.object_id or ""
        if oid.isascii() and oid.isdecimal() and len(oid) <= 19:
            target += f" #{oid}"
            if subject_name:
                target += f" · {subject_name}"
        label, summary = _describe(row, event, outcome, delivery)
        items.append({"id": row.id, "ts": _local(row.ts), "category": event.category, "level": severity,
                      "user_id": row.user_id if username is not None else None, "username": username,
                      "display_name": display_name, "action": row.action, "target": target,
                      "result": outcome, "result_label": label, "summary": summary})
    return {"total": total, "high": concerns, "failed": failed, "page": page, "page_size": page_size, "items": items}


def _describe(row: Oplog, event: Event, result: str, delivery: str | None) -> tuple[str, str]:
    """仅用预定义的值和数字拼接摘要，不转发日志原文、用户输入的理由或路径。"""
    action = row.action
    before = row.before if isinstance(row.before, dict) else {}
    after = row.after if isinstance(row.after, dict) else {}
    if action == "NAS 文件下载" and delivery:
        if delivery == "sent":
            return "已发送", "服务端已发送完整文件"
        if delivery == "partial":
            return "部分发送", "已发送部分内容，尚未记录完整传输"
        if delivery == "sending":
            return "已开始", "下载已开始，尚未记录传输结果"
        return "中断", "文件未完整发送"
    if action == "启动 NAS 配置复检":
        return ("已启用", "存储配置复检通过") if result == "success" else ("未通过", "存储配置复检失败")
    if result == "failed":
        label = row.result if row.result in ("中断", "未受理", "拦截", "异常") else "失败"
        if action in ("登录", "文件传输中断", "入库后操作异常"):
            return label, event.summary
        if action == "任务执行失败":
            return label, ("备份" if after.get("kind") == "backup" else "资产恢复") + "任务失败，请核对任务记录"
        if action == "临时区清理中断":
            return label, _cleanup(after, event.summary)
        code = after.get("code") or after.get("outcome")
        if isinstance(code, str) and code in ERRORS:
            return label, ERRORS[code]
        return label, "操作未完成，请在操作日志中核对原因"
    if result == "pending":
        if row.result == "待重启":
            return "待重启", event.summary
        return "待核实", "尚无明确结果，请核对业务记录"
    if action in ("下载文件", "下载已验证备份", "下载二创原图"):
        if after.get("outcome") == "warning":
            return "警告放行", "文件内容发生变更，已确认提示并放行下载"
        return "已放行", event.summary
    if action == "手动触发维护":
        return "已提交", event.summary
    if action == "请求资产恢复操作":
        kind = after.get("action")
        if isinstance(kind, str) and kind in RECOVERY_ACTIONS:
            return "已提交", f"已提交{RECOVERY_ACTIONS[kind]}任务，请查看任务执行结果"
        return "已提交", event.summary
    return "成功", _changes(action, before, after) or event.summary


ROLES = {"admin": "管理员", "uploader": "上传人", "first_reviewer": "初审", "final_reviewer": "终审"}
OPERATIONS = {"supplement": "补充", "rename": "改名", "retag": "标签更改", "void": "作废",
              "restore": "恢复", "move": "移动", "purge": "物理删除", "archive_repair": "档案修复"}
RECOVERY_ACTIONS = {"detect": "备份检测", "scan": "档案扫描", "stage": "备份暂存", "apply": "应用恢复计划"}
ERRORS = {
    "forbidden": "当前账号无权执行此操作", "feature_disabled": "对应功能已暂停",
    "company_map_changed": "对照表版本已变化，本次修改未写入",
    "nas_permission_denied": "NAS 未授权此次访问", "nas_session_expired": "NAS 会话已失效",
    "session_expired": "工作台登录已失效", "login_required": "登录状态未通过验证",
    "file_missing": "文件已不存在", "file_deleted": "文件已物理删除",
    "content_changed": "文件内容已变化", "request_rejected": "请求参数或权限未通过检查",
}
SETTINGS = {
    "session_hours": "会话时长", "chunk_mb": "分片大小", "parallel_files": "上传并发",
    "upload_policy": "上传资源策略",
    "overdue_days": "审核逾期天数", "cooling_days": "删除冷静期", "inspection_time": "巡检时间",
    "backup_time": "备份时间", "model_text": "文本模型", "model_vision": "识图模型",
    "model_embed": "向量模型", "base_url": "接口地址", "api_key_set": "密钥配置状态",
    "concurrency": "并发数", "timeout_s": "超时时间", "retries": "重试次数", "stall_alert_min": "停滞提醒",
}


def _cleanup(after: dict, fallback: str) -> str:
    files, dirs = after.get("deleted_files"), after.get("deleted_directories")
    if type(files) is int and type(dirs) is int:
        return f"已清理 {files} 个文件、{dirs} 个子目录"
    return fallback


def _company_changes(before: dict, after: dict) -> str:
    def index(rows: list) -> dict:
        return {item["id"]: item for item in rows if isinstance(item, dict) and type(item.get("id")) is int}

    changes = []
    for key, label in (("industries", "行业"), ("companies", "企业")):
        if not isinstance(before.get(key), list) or not isinstance(after.get(key), list):
            continue
        previous, current = index(before[key]), index(after[key])
        added, removed = current.keys() - previous.keys(), previous.keys() - current.keys()
        changed = sum(previous[i] != current[i] for i in previous.keys() & current.keys())
        counts = ((len(added), "新增"), (changed, "更新"), (len(removed), "删除"))
        text = "、".join(f"{action} {count}" for count, action in counts if count)
        if text:
            changes.append(f"{label}{text}")
    return "，".join(changes)


def _changes(action: str, before: dict, after: dict) -> str:
    if action == "修改角色":
        details = []
        if type(after.get("enabled")) is bool and before.get("enabled") != after["enabled"]:
            details.append("启用账号" if after["enabled"] else "停用账号")
        old, new = before.get("roles"), after.get("roles")
        if isinstance(old, list) and isinstance(new, list):
            for key, label in ROLES.items():
                if (key in old) != (key in new):
                    details.append(("授予" if key in new else "移除") + label + "权限")
        return "、".join(details)
    if action == "更换批次责任人" and type(before.get("owner_id")) is int and type(after.get("owner_id")) is int:
        return f"责任人从账号 #{before['owner_id']} 改为账号 #{after['owner_id']}"
    if action == "修改功能开关" and isinstance(after.get("flags"), dict):
        changes = [("启用" if enabled else "暂停") + FEATURES[key].label
                   for key, enabled in after["flags"].items() if key in FEATURES and type(enabled) is bool]
        return "、".join(changes[:3]) + (f"等 {len(changes)} 项" if len(changes) > 3 else "")
    if action == "修改企业行业对照表":
        return _company_changes(before, after)
    if action in ("修改 AI 设置", "更新系统参数"):
        fields = [name for key, name in SETTINGS.items() if key in after and before.get(key) != after[key]]
        return "更新了" + "、".join(fields) if fields else ""
    if action == "完成临时区清理":
        return _cleanup(after, "")
    if action in ("完成预期文件删除", "双审确认外部覆盖文件") and type(after.get("file_id")) is int:
        return f"涉及正式文件 #{after['file_id']}"
    if action == "发布入库后操作":
        kind = after.get("kind")
        if isinstance(kind, str) and kind in OPERATIONS:
            return f"已发布资产变更（{OPERATIONS[kind]}）"
    if action in ("导出操作日志", "导出搜索日志") and type(after.get("rows")) is int:
        return f"已生成 {after['rows']} 条" + ("操作日志" if action == "导出操作日志" else "未点击的搜索记录")
    if action == "导出使用日报" and type(after.get("days")) is int and isinstance(after.get("end"), str):
        try:
            return f"已生成截至 {date.fromisoformat(after['end'])} 的 {after['days']} 天使用日报"
        except ValueError:
            return ""
    return ""
