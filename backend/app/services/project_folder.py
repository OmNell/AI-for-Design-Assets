"""项目顶层目录的命名规则。只处理单个目录名，不改动项目内的相对路径。"""
import re
from typing import NamedTuple

H_CODE = re.compile(r"H([0-9]{4})-([0-9]{4})")


class ProjectFolder(NamedTuple):
    code: str
    company: str
    project: str

    def name(self, *, existing: str = "") -> str:
        """新建使用短横线，已有批次和正式目录保留原分隔符。"""
        return ("_" if "_" in existing else "-").join(self)


def parse_folder(name: str) -> ProjectFolder | None:
    if "_" in name:
        # 老格式的编号、企业和项目名都可能含有短横线。
        parts = name.split("_")
        if len(parts) != 3 or not all(part.strip() for part in parts):
            return None
        return ProjectFolder(*parts)

    parts = name.split("-")
    if len(parts) < 3 or not all(part.strip() for part in parts):
        return None
    # H 为待发号占位符。年份-流水格式的完整编号不能把流水当成企业。
    end = 1
    if re.fullmatch(r"[PH][0-9]{4}-[0-9]{4}", "-".join(parts[:2])):
        if len(parts) < 4:
            return None
        end = 2
    elif parts[0] != "H":
        # 保留 P2026-0012、P-001 等编号内的数字段，项目名可以含短横线。
        while end < len(parts) - 2 and parts[end].isascii() and parts[end].isdigit():
            end += 1
    return ProjectFolder("-".join(parts[:end]), parts[end], "-".join(parts[end + 1:]))


def folder_code(name: str) -> str:
    """巡检和冲突检查也要能识别仅保留编号、旧名称被手动改短的目录。"""
    parts = parse_folder(name)
    return parts.code if parts else name.partition("_")[0]
