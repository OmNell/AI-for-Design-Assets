"""复用已去重的上传事实，按实际完成上传的账号查询。"""
from collections.abc import Sequence
from datetime import date

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.db.models import Batch, UsageUpload, User
from app.errors import AppError
from app.services.nas import NasPermissionDenied, safe_join
from app.services.project_folder import parse_folder
from app.services.usage import UploadKind, _local


def _relative(path: str | None, *, single: bool = False) -> str | None:
    """只允许返回项目内相对路径，历史数据也须满足相同约束。"""
    try:
        value = safe_join(path) if path else None
    except NasPermissionDenied:
        return None
    return None if single and value and "/" in value else value


def _detail(row: dict) -> dict:
    path = _relative(row["rel_path"])
    folder = _relative(row.pop("folder_name"), single=True)
    code, company, project = parse_folder(folder or "") or (None, None, None)
    return {**row, "uploaded_at": _local(row["uploaded_at"]) if row["uploaded_at"] else None,
            "batch_no": _relative(row["batch_no"], single=True), "rel_path": path,
            "file_name": path.rsplit("/", 1)[-1] if path else None,
            "project_code": code, "company_name": company, "project_name": project}


def read_uploads(session: Session, start: date, end: date, *, user_id: int | None = None,
                 category: UploadKind | None = None, q: str = "", page: int = 1, page_size: int = 20,
                 excluded_usernames: Sequence[str] = ()) -> dict:
    """调用方在同一快照内核验权限，并将普通账号固定为本人的 ID。"""
    if end < start or page < 1 or page_size < 1:
        raise AppError("invalid_usage_range", "请核对上传记录的日期与分页", 422)
    u = UsageUpload
    filters = [u.day.between(start, end)]
    if user_id is not None:
        filters.append(u.user_id == user_id)
    if excluded_usernames:
        filters.append(User.username.not_in(excluded_usernames))
    if category:
        filters.append(u.category == category)
    if term := q.strip():
        filters.append(or_(*(column.icontains(term, autoescape=True) for column in
                             (User.username, User.display_name, u.batch_no, u.folder_name, u.rel_path))))

    # 同一组筛选条件分别用于整段汇总、人员统计与明细。只对明细关联批次的当前状态。
    person = (u.user_id, User.username, User.display_name)
    count = func.count()
    size = func.coalesce(func.sum(u.size), 0).label("bytes")
    batches = func.count(func.distinct(u.batch_no)).label("batches")
    base = select().select_from(u).join(User, User.id == u.user_id).where(*filters)
    stats = base.with_only_columns(
        count.label("total"), size, batches, (count - func.count(u.batch_no)).label("unknown_files"),
        (count - func.count(u.uploaded_at)).label("untimed_files"),
        *(count.filter(u.category == key).label(key + "_files") for key in ("new", "extra", "main")))
    people = base.with_only_columns(*person, count.label("files"), size, batches).group_by(
        *person).order_by(count.desc(), size.desc(), u.user_id)
    details = base.outerjoin(Batch, Batch.batch_no == u.batch_no).with_only_columns(
        *person, u.day, u.uploaded_at, u.category, u.size, u.batch_no, u.folder_name, u.rel_path,
        Batch.id.label("batch_id"), Batch.status.label("batch_status")).order_by(
            u.day.desc(), u.uploaded_at.desc(), u.file_key, u.fingerprint).limit(page_size).offset((page - 1) * page_size)
    summary = session.execute(stats).mappings().one()
    uploaders = [dict(row) for row in session.execute(people).mappings()]
    items = [_detail(dict(row)) for row in session.execute(details).mappings()]
    return {**summary, "start": start, "end": end, "page": page, "page_size": page_size,
            "users": len(uploaders), "people": uploaders, "items": items}
