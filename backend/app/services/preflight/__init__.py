"""服务端重新检查清单，防止绕过浏览器提交危险路径或遗漏提醒。"""
import re
from collections.abc import Iterable
from app.schemas.upload import Issue, ManifestEntry
from app.services.nas.paths import safe_join
from app.services.nas.errors import NasPermissionDenied
from app.services.project_folder import parse_folder

FINAL_FOLDER = "01大货打样稿定稿"
LEGACY_FINAL_FOLDER = "01定稿文件"
PROCESS_FOLDER = "中间过程文件"
REQUIRED = [FINAL_FOLDER, "02设计方案", "03拍摄照片及视频", "04授权文件", "05 详情页", PROCESS_FOLDER]
IMAGE_NAME = re.compile(r"[^/]+\.(?:jpe?g|png)$", re.IGNORECASE)
INGEST_MARKER = "_工作台入库校验"
RESERVED = {"套装档案", "单品档案", "_历史版本", "_项目档案.txt", INGEST_MARKER, INGEST_MARKER + ".tmp", "_工作台版本标记"}
RESERVED_KEYS = {name.casefold() for name in RESERVED}


def system_path_problem(path: str, *, is_dir: bool) -> str | None:
    if any(part.casefold() in RESERVED_KEYS for part in path.split("/")):
        return "出现系统保留名称"
    if not is_dir and path in (*REQUIRED, LEGACY_FINAL_FOLDER):
        return "标准资料夹被同名文件占用"
    return None


def standard_folders(roots: Iterable[str]) -> list[str]:
    """保留实际使用的 01 目录；缺失时使用现行名称。"""
    present = set(roots)
    final = [name for name in (FINAL_FOLDER, LEGACY_FINAL_FOLDER) if name in present]
    return [*(final or [FINAL_FOLDER]), *REQUIRED[1:]]


def file_category(relative: str) -> str:
    head, separator, _ = relative.partition("/")
    return head if separator and head in (*REQUIRED, LEGACY_FINAL_FOLDER, "套装", "单品") else "other"


def ignored(entry: ManifestEntry) -> bool:
    name = entry.rel_path.split("/")[-1]
    return not entry.is_dir and (name.lower() in {"thumbs.db", ".ds_store", "desktop.ini"} or name.startswith("~$"))


def check(folder: str, files: list[ManifestEntry], exists: bool = False, prefix_length: int = 0) -> list[Issue]:
    issues: list[Issue] = []
    def add(code: str, level: str, path: str, message: str) -> None:
        issues.append(Issue(rule_code=code, level=level, path=path, message=message))
    parts = parse_folder(folder)
    if not parts:
        add("P01", "block", folder, "项目文件夹请按「立项编号-企业或分部名称-项目名」命名，使用半角短横线 -")
    if exists:
        add("P02", "block", folder, "该项目已入库，请从项目页发起补充")
    seen: set[str] = set()
    kinds: dict[str, bool] = {}
    for path, entry in [(folder, None), *((item.rel_path, item) for item in files)]:
        if entry is not None and ignored(entry):
            add("P12", "ignore", path, "系统垃圾文件不上传")
            continue
        try:
            safe_join(path)
            if entry is None and "/" in path:
                raise NasPermissionDenied("根名称非法")
            if "\\" in path:
                raise NasPermissionDenied("目录分隔符只允许正斜线")
        except NasPermissionDenied:
            add("P03", "block", path, "名称含非法字符或不安全的路径")
        if prefix_length + len(folder if entry is None else folder + "/" + path) > 200:
            add("P04", "block", path, "项目内完整路径超过 200 字符")
        if reason := system_path_problem(path, is_dir=entry is None or entry.is_dir):
            add("P05", "block", path, reason)
        if entry is not None:
            key = path.casefold()
            if key in seen:
                add("manifest", "block", path, "清单中重复的目标路径")
            seen.add(key)
            kinds[key] = entry.is_dir
            nodes = path.split("/")
            if nodes[0] in ("套装", "单品") and ((entry.is_dir and len(nodes) > 1) or
                (not entry.is_dir and (len(nodes) != 2 or not IMAGE_NAME.fullmatch(nodes[-1])))):
                add("P06", "block", path, "套装/单品中只能平铺 jpg、jpeg、png 图片")
    parents = {path[:i] for path in kinds for i, ch in enumerate(path) if ch == "/"}
    for path, is_dir in kinds.items():
        if not is_dir and path in parents:
            add("manifest", "block", path, "文件与目录路径发生冲突")
    active = [entry for entry in files if not ignored(entry)]
    has_image = any(
        not item.is_dir and item.size > 0
        and item.rel_path.split("/")[0] in ("套装", "单品")
        and item.rel_path.count("/") == 1
        and IMAGE_NAME.fullmatch(item.rel_path.rsplit("/", 1)[-1])
        for item in active
    )
    if not has_image:
        add("P07", "block", "套装/单品", "首次入库必须有至少一张单品或套装主图")
    roots = {item.rel_path.split("/")[0] for item in active if item.is_dir or "/" in item.rel_path}
    for name in standard_folders(roots):
        if name not in roots:
            add("P08", "warn", name, "缺少资料夹：" + name)
    if parts and re.search(r"[·—\s\uFF00-\uFFEF\u3000-\u303F]", parts.project):
        add("P09", "warn", folder, "项目名包含不建议的空格或标点")
    return issues
