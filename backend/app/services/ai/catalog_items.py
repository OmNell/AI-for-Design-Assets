"""补充套装的正式单品候选，只向模型传递脱敏后的固定字段和临时序号。"""
from collections.abc import Callable
from typing import TypedDict

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import CatalogFile, Product, ProductTag, Project
from app.tag_values import concrete_value


class CatalogItem(TypedDict):
    name: str
    tags: dict[str, str]


def catalog_items(session: Session, project_id: int, excluded: set[int], keys: set[str],
                  clean: Callable[[str], str]) -> dict[int, CatalogItem]:
    query = (select(Product.id, Product.display_name, ProductTag.field_key, ProductTag.value)
             .join(Project, Project.id == Product.project_id)
             .join(CatalogFile, CatalogFile.id == Product.file_id)
             .outerjoin(ProductTag, (ProductTag.product_id == Product.id)
                        & (ProductTag.confirmation_status == "confirmed_value") & ProductTag.field_key.in_(keys))
             .where(Project.id == project_id, Project.status == "active", Product.kind == "item",
                    Product.status == "active", CatalogFile.status == "active", CatalogFile.project_id == project_id)
             .order_by(Product.id, ProductTag.field_key))
    items: dict[int, CatalogItem] = {}
    for identifier, name, key, value in session.execute(query):
        if identifier in excluded:
            continue
        if identifier not in items:
            items[identifier] = {"name": clean(name), "tags": {}}
        if key and (text := concrete_value(value).strip()):
            items[identifier]["tags"][key] = clean(text)
    return items
