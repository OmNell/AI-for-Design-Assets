#!/usr/bin/env python3
"""独立生成首次安装资料包，或用 --manual-only 生成不含视频的手册更新包。"""
from __future__ import annotations

import argparse
import base64
import hashlib
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(__file__).resolve().parent / "help"
# 此处记录资料本身的版本，不跟随工作台的版本号。
EDITION = "v1.1.27"
MANUAL_EDITION = "v1.1.29"
GUIDES = [
    ("uploader", "上传人操作手册", "准备项目文件夹、核对主图和套装关系，提交审核或处理驳回。"),
    ("first-review", "初审人操作手册", "领取批次，在主图上标注意见，核实修改后将批次交给终审人。"),
    ("final-review", "终审人操作手册", "复核存放位置和审核清单，确认入库结果，处理入库异常。"),
    ("business", "业务人员操作手册", "通过商品名或自然语言找设计，核对结果、预览并下载文件。"),
    ("admin", "管理员操作手册", "核对人员权限，查看上传明细，追溯敏感操作。"),
    ("checklist", "单批交接检查表", "按批次核对编号、交接状态和入库回执，适合打印留存。"),
]
MANUAL_NOTES = {
    "uploader": "查看八个文件夹的放置示例，按项目分类上传、排队和送审。",
    "first-review": "领取批次，核对项目资料、主图和套装关系，标注意见或送交终审。",
    "final-review": "复核项目类别、目标路径与清单，跟进入库任务，确认入库结果。",
    "business": "筛选项目，展开搜索详情，按需下载单个文件、选中文件或整个项目。",
    "admin": "检查四类项目的存放路径，管理人员权限，查看任务和操作记录。",
    "checklist": "按批次核对上传、两级审核和入库结果。可打印后交接留存。",
}


def upload_folder_template() -> bytes:
    """生成跨平台一致的空目录 ZIP，直接嵌入帮助首页，无需新增公开文件。"""
    root = "立项编号-企业名称-项目名称/"
    folders = ("01大货打样稿定稿", "02设计方案", "03拍摄照片及视频", "04授权文件",
               "05 详情页", "中间过程文件", "单品", "套装")
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        for path in [root, *(root + name + "/" for name in folders)]:
            directory = ZipInfo(path, (2026, 12, 17, 0, 0, 0))
            directory.create_system = 3
            directory.external_attr = (0o40755 << 16) | 0x10
            archive.writestr(directory, b"")
    return data.getvalue()


def read_file(path: Path) -> bytes:
    if not path.is_file() or path.is_symlink() or path.is_junction():
        raise ValueError(f"缺少原始文件或文件类型不符合要求：{path.name}")
    return path.read_bytes()


def materials(folder: Path, *, manual_only: bool = False) -> dict[str, bytes]:
    classroom = folder / "实操教学视频" / "实操课堂"
    original = read_file(classroom / "打开课程.html").decode("utf-8-sig")
    # 只提取原有课堂的分课和步骤数据；不执行来源网页中的代码。
    courses, _ = json.JSONDecoder().raw_decode(original.split("const C=", 1)[1].lstrip())
    if [c["id"] for c in courses] != [f"{i:02}" for i in range(7)]:
        raise ValueError("课程清单不完整")
    edition = MANUAL_EDITION if manual_only else EDITION
    assets = {"manual.pdf": read_file(folder / "pdf" / f"设计资产工作台岗位操作手册-{edition}.pdf")}
    if not manual_only:
        assets["cover.jpg"] = read_file(classroom / "导览封面.jpg")
    for course in courses:
        filename = f"{course['id']}-{course['title']}.mp4"
        if (course["file"] != filename or any(c in filename for c in "/\\:")
                or not course["steps"] or not all(len(step) == 5 and 0 <= step[0] < course["seconds"]
                                                  for step in course["steps"])):
            raise ValueError("课件名称或操作步骤无效")
        course["file"] = f"lesson-{course['id']}.mp4"
        if not manual_only:
            assets[course["file"]] = read_file(classroom / filename)
    cards = []
    with ZipFile(folder / f"岗位分册与交接检查表-{edition}.zip") as pack:
        for i, (key, title, note) in enumerate(GUIDES, 1):
            filename = f"{i:02}-{title}.pdf"
            if pack.namelist().count(filename) != 1:
                raise ValueError(f"缺少分册或文件重复：{filename}")
            assets[key + ".pdf"] = pack.read(filename)
            badge = f'<span class="no">{i:02}　/　PDF</span>'
            if manual_only:
                note = MANUAL_NOTES[key]
                if key == "uploader":
                    payload = base64.b64encode(upload_folder_template()).decode("ascii")
                    badge = f"""<div style="display:flex;align-items:center;justify-content:space-between;
                            align-self:stretch;gap:8px;flex-wrap:wrap">{badge}
                    <a style="padding:6px 10px;margin:-6px 0;background:#edf5ff;border-radius:7px;
                              font-size:14px;line-height:20px;font-weight:600"
                       href="data:application/zip;base64,{payload}"
                       download="上传项目空文件夹模板-{edition}.zip">下载空文件夹模板</a></div>"""
            cards.append(f"""<article class="guide">
              {badge}
              <h2>{title}</h2><p>{note}</p>
              <div class="row">
                <a class="read" target="_blank" rel="noopener noreferrer" aria-label="阅读{title}"
                   href="{key}.pdf">在线阅读 ↗</a>
                <a class="pdf" href="{key}.pdf?download=1" download="{title}.pdf" aria-label="下载{title}">下载 PDF</a>
              </div></article>""")
    signatures = {".pdf": (0, b"%PDF-"), ".mp4": (4, b"ftyp"), ".jpg": (0, b"\xff\xd8")}
    for name, data in assets.items():
        offset, signature = signatures[Path(name).suffix]
        if not data.startswith(signature, offset):
            raise ValueError(f"不支持的文件内容：{name}")
    template = (SOURCE / "center.html").read_text(encoding="utf-8")
    encoded = json.dumps(courses, ensure_ascii=False, allow_nan=False).replace("<", r"\u003c")
    if manual_only:
        note = f"操作手册 {edition}　·　视频教学沿用 {EDITION}。新功能请查阅下方图文手册。"
        summary = "从四类项目和中间过程文件的准备，到上传排队、两级审核、检索和批量下载。"
        version = f"手册 {edition}　·　视频 {EDITION}"
    else:
        note = "按岗位查阅步骤。阅读时会在新标签页打开 PDF，方便对照工作台操作。"
        summary = "从项目上传、两级审核到检索下载，按完整流程查阅图文说明。"
        version = f"教学资料 {EDITION}"
    html = (template.replace("__MANUAL_NOTE__", note).replace("__SUMMARY__", summary)
            .replace("__EDITION__", version).replace("__GUIDES__", "\n".join(cards))
            .replace("__COURSES_JSON__", encoded))
    assets["index.html"] = html.encode("utf-8")
    return assets


def build(folder: Path, out: Path, *, manual_only: bool = False) -> Path:
    items = {"help/" + name: data for name, data in materials(folder, manual_only=manual_only).items()}
    if manual_only:
        filename = f"nas-workbench-manual-{MANUAL_EDITION}.zip"
        readme = SOURCE / "UPDATE.txt"
        items["BASE-SHA256SUMS"] = read_file(SOURCE / f"base-{EDITION}.sha256")
        items["Update-Manual.ps1"] = read_file(SOURCE / "Update-Manual.ps1")
        items["update_manual.py"] = read_file(SOURCE / "update_manual.py")
    else:
        filename = f"nas-workbench-help-{EDITION}.zip"
        readme = SOURCE / "README.txt"
        items["Install-Help.ps1"] = read_file(SOURCE / "Install-Help.ps1")
    items["README.txt"] = readme.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8-sig")
    items["SHA256SUMS"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in sorted(items.items())
    ).encode("ascii")
    out.mkdir(parents=True, exist_ok=True)
    package = out / filename
    with ZipFile(package, "x") as archive:
        for name, data in sorted(items.items()):
            info = ZipInfo(name, (2026, 12, 17 if manual_only else 14, 0, 0, 0))
            info.create_system = 0
            archive.writestr(info, data, compress_type=ZIP_STORED if name.endswith(".mp4") else ZIP_DEFLATED)
    with ZipFile(package) as archive:
        if archive.namelist() != sorted(items) or any(archive.read(k) != v for k, v in items.items()):
            raise ValueError("资料包回读校验失败")
    with package.open("rb") as stream:
        sha = hashlib.file_digest(stream, "sha256").hexdigest()
    package.with_suffix(".zip.sha256").write_text(f"{sha}  {package.name}\n", encoding="ascii")
    print(f"{package}\nSHA-256 {sha}")
    return package


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / "output")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument("--manual-only", action="store_true", help="仅更新七份 PDF 和帮助首页，沿用已安装的视频")
    args = parser.parse_args()
    build(args.source, args.out, manual_only=args.manual_only)
