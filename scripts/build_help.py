#!/usr/bin/env python3
"""独立生成一次性教学资料包。日常应用打包和升级不调用本脚本。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(__file__).resolve().parent / "help"
# 此处记录资料本身的版本，不跟随工作台的版本号。
EDITION = "v1.1.27"
GUIDES = [
    ("uploader", "上传人操作手册", "准备项目文件夹、核对主图和套装关系，提交审核或处理驳回。"),
    ("first-review", "初审人操作手册", "领取批次，在主图上标注意见，核实修改后将批次交给终审人。"),
    ("final-review", "终审人操作手册", "复核存放位置和审核清单，确认入库结果，处理入库异常。"),
    ("business", "业务人员操作手册", "通过商品名或自然语言找设计，核对结果、预览并下载文件。"),
    ("admin", "管理员操作手册", "核对人员权限，查看上传明细，追溯敏感操作。"),
    ("checklist", "单批交接检查表", "按批次核对编号、交接状态和入库回执，适合打印留存。"),
]


def read_file(path: Path) -> bytes:
    if not path.is_file() or path.is_symlink() or path.is_junction():
        raise ValueError(f"缺少原始文件或文件类型不符合要求：{path.name}")
    return path.read_bytes()


def materials(folder: Path) -> dict[str, bytes]:
    classroom = folder / "实操教学视频" / "实操课堂"
    original = read_file(classroom / "打开课程.html").decode("utf-8-sig")
    # 只提取原有课堂的分课和步骤数据；不执行来源网页中的代码。
    courses, _ = json.JSONDecoder().raw_decode(original.split("const C=", 1)[1].lstrip())
    if [c["id"] for c in courses] != [f"{i:02}" for i in range(7)]:
        raise ValueError("课程清单不完整")
    assets = {"cover.jpg": read_file(classroom / "导览封面.jpg"),
              "manual.pdf": read_file(folder / "pdf" / f"设计资产工作台岗位操作手册-{EDITION}.pdf")}
    for course in courses:
        filename = f"{course['id']}-{course['title']}.mp4"
        if (course["file"] != filename or any(c in filename for c in "/\\:")
                or not course["steps"] or not all(len(step) == 5 and 0 <= step[0] < course["seconds"]
                                                  for step in course["steps"])):
            raise ValueError("课件名称或操作步骤无效")
        course["file"] = f"lesson-{course['id']}.mp4"
        assets[course["file"]] = read_file(classroom / filename)
    cards = []
    with ZipFile(folder / f"岗位分册与交接检查表-{EDITION}.zip") as pack:
        for i, (key, title, note) in enumerate(GUIDES, 1):
            assets[key + ".pdf"] = pack.read(f"{i:02}-{title}.pdf")
            cards.append(f"""<article class="guide">
              <span class="no">{i:02}　/　PDF</span>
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
    html = template.replace("__GUIDES__", "\n".join(cards)).replace("__COURSES_JSON__", encoded)
    assets["index.html"] = html.encode("utf-8")
    return assets


def build(folder: Path, out: Path) -> Path:
    items = {"help/" + name: data for name, data in materials(folder).items()}
    items["Install-Help.ps1"] = read_file(SOURCE / "Install-Help.ps1")
    items["README.txt"] = (SOURCE / "README.txt").read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8-sig")
    items["SHA256SUMS"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in sorted(items.items())
    ).encode("ascii")
    out.mkdir(parents=True, exist_ok=True)
    package = out / f"nas-workbench-help-{EDITION}.zip"
    with ZipFile(package, "x") as archive:
        for name, data in sorted(items.items()):
            info = ZipInfo(name, (2026, 12, 14, 0, 0, 0))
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
    args = parser.parse_args()
    build(args.source, args.out)
