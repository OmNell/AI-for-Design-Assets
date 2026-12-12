"""成员明细按业务归属分别汇总，避免多次上传和检索互相放大。"""
from collections.abc import Sequence
from datetime import date

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.db.models import UsageActivity, UsageProject, UsageSearch, UsageUpload, User


def read_members(session: Session, start: date, end: date, *, q: str, order: str, page: int,
                 page_size: int, excluded_usernames: Sequence[str]) -> dict:
    def grouped(model, *columns):
        return select(model.user_id, *columns).where(model.day.between(start, end)).group_by(model.user_id).subquery()

    def count_if(condition, label):
        return func.count().filter(condition).label(label)

    active = grouped(UsageActivity, func.count().label("active_days"), func.max(UsageActivity.day).label("last_active"))
    uploads = grouped(UsageUpload, func.count().label("files"), func.sum(UsageUpload.size).label("bytes"),
                      *(count_if(UsageUpload.category == kind, kind + "_files") for kind in ("new", "extra", "main")))
    searches = grouped(UsageSearch, func.count().label("searches"),
                       *(count_if(UsageSearch.mode == mode, mode) for mode in ("quick", "semantic")),
                       *(count_if(UsageSearch.outcome == state, state) for state in ("zero", "failed", "pending")))
    projects = grouped(UsageProject, func.count().label("projects"))
    groups = (active, uploads, searches, projects)
    metrics = [func.coalesce(column, 0).label(column.name) for group in groups for column in group.c
               if column.name not in ("user_id", "last_active")]
    people = select(User.id.label("user_id"), User.username, User.display_name, active.c.last_active, *metrics)
    for group in groups:
        people = people.outerjoin(group, group.c.user_id == User.id)
    # 自动入库可能发生在原上传人没有登录的那一天，不能因此增加使用人数。
    people = people.where(or_(*(group.c.user_id.is_not(None) for group in groups)),
                          User.username.not_in(excluded_usernames))
    if q:
        people = people.where(or_(User.username.icontains(q, autoescape=True),
                                  User.display_name.icontains(q, autoescape=True)))
    rows = people.subquery()
    totals = session.execute(select(func.count().label("total"), count_if(rows.c.active_days > 0, "active"),
                                    count_if(rows.c.files > 0, "uploaders"),
                                    *(func.coalesce(func.sum(rows.c[key]), 0).label(key)
                                      for key in ("files", "bytes", "projects", "searches")),
                                    func.coalesce(func.max(rows.c.files), 0).label("max_files"))).mappings().one()
    items = select(rows).order_by(rows.c[order].desc(), rows.c.user_id).offset((page - 1) * page_size).limit(page_size)
    return {**totals, "page": page, "page_size": page_size, "items": session.execute(items).mappings().all()}
