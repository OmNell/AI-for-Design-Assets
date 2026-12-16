"""统一项目分类。保留旧接口、冻结快照和档案中 won 的两个布尔值。"""
from typing import Literal, TypeAlias

from sqlalchemy import Integer, TypeDecorator

ProjectCategory: TypeAlias = bool | Literal["paused", "self_developed"]
CATEGORY_FOLDERS: dict[ProjectCategory, str] = {
    True: "01已中标项目",
    False: "02未中标项目",
    "paused": "03暂停项目",
    "self_developed": "04自研项目",
}
CATEGORY_LABELS: dict[ProjectCategory, str] = {
    True: "已中标", False: "未中标", "paused": "暂停项目", "self_developed": "自研项目",
}

# SQLite 的 BOOLEAN 列原本存 0/1。明确按数字读写，不能让布尔转换把 2 和 3 读成 True。
_CODES: dict[ProjectCategory, int] = {False: 0, True: 1, "paused": 2, "self_developed": 3}
_VALUES = {code: key for key, code in _CODES.items()}


def valid_category(value: object) -> bool:
    return isinstance(value, bool) or (isinstance(value, str) and value in _CODES)


class CategoryColumn(TypeDecorator[ProjectCategory]):
    impl = Integer
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if not valid_category(value):
            raise ValueError("无效的项目分类")
        return _CODES[value]

    def process_result_value(self, value, dialect):
        return None if value is None else _VALUES[value]
