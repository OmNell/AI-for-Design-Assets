"""教学资料与应用包的边界。测试使用微型样本，不需要本机 output 目录。"""
import base64
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from zipfile import ZipFile

import pytest

from app.api.help_center import _TYPES
from scripts import build_help, build_release
from scripts.help import update_manual


def _source(folder: Path):
    classroom = folder / "实操教学视频" / "实操课堂"
    classroom.mkdir(parents=True)
    (classroom / "导览封面.jpg").write_bytes(b"\xff\xd8image")
    courses = []
    for i in range(7):
        name = f"{i:02}-课程.mp4"
        (classroom / name).write_bytes(b"\x00\x00\x00 ftypisom")
        courses.append({"id": f"{i:02}", "title": "课程", "file": name, "seconds": 11,
                        "steps": [[2, "00:02", "试播", "第一步", "</script><script>unsafe"]]})
    (classroom / "打开课程.html").write_text(
        "<script>const C=" + json.dumps(courses) + ",unrelated=1</script>", encoding="utf-8")
    (classroom / "other.txt").write_text("private")
    (folder / "pdf").mkdir()
    (folder / "pdf" / f"设计资产工作台岗位操作手册-{build_help.EDITION}.pdf").write_bytes(b"%PDF-test")
    with ZipFile(folder / f"岗位分册与交接检查表-{build_help.EDITION}.zip", "w") as z:
        for i, (_, title, _) in enumerate(build_help.GUIDES, 1):
            z.writestr(f"{i:02}-{title}.pdf", b"%PDF-sample")
        z.writestr("private.pdf", b"%PDF-private")
    return classroom


def test_independent_help_zip_and_installer(tmp_path):
    _source(tmp_path)
    package = build_help.build(tmp_path, tmp_path / "dist")
    unpack = tmp_path / "解压 目录"
    expected = {"help/" + name for name in _TYPES}
    with ZipFile(package) as z:
        assert set(z.namelist()) == expected | {"README.txt", "Install-Help.ps1", "SHA256SUMS"}
        assert not any(build_release.eligible("output/" + name) for name in z.namelist())
        assert not any(build_release.eligible("scripts/help/" + name) for name in z.namelist())
        page = z.read("help/index.html").decode()
        assert "__COURSES_JSON__" not in page and "__GUIDES__" not in page
        assert "unrelated=1" not in page and "</script><script>unsafe" not in page
        assert all(name in page for name in _TYPES if name != "index.html")
        z.extractall(unpack)
    files = {}
    for line in (unpack / "SHA256SUMS").read_text(encoding="ascii").splitlines():
        sha, name = line.split("  ")
        assert hashlib.sha256((unpack / name).read_bytes()).hexdigest() == sha
        if name in expected:
            files[name[5:]] = sha
    assert set(files) == set(_TYPES)
    # 用安装脚本本身的跨平台复制逻辑验证首次安装、复用、修复缺件及拒绝覆盖。
    installer = (unpack / "Install-Help.ps1").read_text(encoding="utf-8-sig")
    script = installer.split("$copy = @'\n", 1)[1].split("\n'@", 1)[0]
    dest = tmp_path / "app" / "help"
    dest.parent.mkdir()
    cmd = [sys.executable, "-I", "-S", "-c", script, str(unpack / "help"), str(dest),
           base64.b64encode(json.dumps(files).encode()).decode()]
    subprocess.run(cmd, check=True)
    video = dest / "lesson-01.mp4"
    before = video.stat().st_mtime_ns
    (dest / "manual.pdf").unlink()
    subprocess.run(cmd, check=True)
    assert video.stat().st_mtime_ns == before
    assert (dest / "manual.pdf").read_bytes() == b"%PDF-test"
    video.write_bytes(b"custom")
    assert subprocess.run(cmd, capture_output=True).returncode != 0
    assert video.read_bytes() == b"custom"


def test_incomplete_help_is_not_published(tmp_path):
    (_source(tmp_path) / "02-课程.mp4").unlink()
    with pytest.raises(ValueError, match="02-课程"):
        build_help.build(tmp_path, tmp_path / "dist")
    assert not (tmp_path / "dist").exists()


@pytest.fixture
def manual_patch(tmp_path, monkeypatch):
    classroom = _source(tmp_path)
    original = build_help.materials(tmp_path)
    root = tmp_path / "原帮助卷"
    root.mkdir()
    for name, data in original.items():
        (root / name).write_bytes(data)
    scripts = tmp_path / "scripts"
    shutil.copytree(build_help.SOURCE, scripts)
    monkeypatch.setattr(build_help, "SOURCE", scripts)
    (scripts / f"base-{build_help.EDITION}.sha256").write_text("".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in original.items()
    ), encoding="ascii")

    # 增量构建只使用旧课程目录数据，不读取或携带视频和封面。
    for item in [*classroom.glob("*.mp4"), classroom / "导览封面.jpg"]:
        item.unlink()
    version = build_help.MANUAL_EDITION
    (tmp_path / "pdf" / f"设计资产工作台岗位操作手册-{version}.pdf").write_bytes(b"%PDF-new")
    with ZipFile(tmp_path / f"岗位分册与交接检查表-{version}.zip", "w") as archive:
        for i, (key, title, _) in enumerate(build_help.GUIDES, 1):
            archive.writestr(f"{i:02}-{title}.pdf", b"%PDF-" + key.encode())
        archive.writestr("unpublished.pdf", b"%PDF-private")
    package = build_help.build(tmp_path, tmp_path / "dist", manual_only=True)
    assert package.name == f"nas-workbench-manual-{version}.zip"
    assert package.with_suffix(".zip.sha256").read_text().split()[0] == hashlib.sha256(package.read_bytes()).hexdigest()
    folder = tmp_path / "手册 更新"
    with ZipFile(package) as archive:
        assert set(archive.namelist()) == {
            "README.txt", "Update-Manual.ps1", "update_manual.py", "BASE-SHA256SUMS", "SHA256SUMS",
            *("help/" + name for name in _TYPES if name.endswith((".pdf", ".html"))),
        }
        archive.extractall(folder)
    monkeypatch.setattr(update_manual, "SOURCE", folder)
    return root, folder, original


def test_folder_template_is_embedded_only_in_new_uploader_card(manual_patch):
    _, folder, original = manual_patch
    page = (folder / "help" / "index.html").read_text(encoding="utf-8")
    assert b"data:application/zip" not in original["index.html"]
    assert page.count("data:application/zip") == 1
    uploader = page.split('<article class="guide">', 1)[1].split("</article>", 1)[0]
    assert "<h2>上传人操作手册</h2>" in uploader and "八个文件夹" in uploader
    assert 'download="上传项目空文件夹模板-v1.1.29.zip">下载空文件夹模板</a>' in uploader
    encoded = re.search(r'href="data:application/zip;base64,([^"]+)"', uploader)
    assert encoded
    data = base64.b64decode(encoded[1], validate=True)
    assert hashlib.sha256(data).hexdigest() == "9f8709f60f0e6a4ccf84c030797eed248702d91c16f32cc4bb4915e4ad2abc40"
    root = "立项编号-企业名称-项目名称/"
    expected = ["01大货打样稿定稿", "02设计方案", "03拍摄照片及视频", "04授权文件", "05 详情页", "中间过程文件", "单品", "套装"]
    with ZipFile(BytesIO(data)) as template:
        assert template.namelist() == [root] + [root + name + "/" for name in expected]
        assert all(info.is_dir() and info.file_size == 0 for info in template.infolist())


@pytest.mark.parametrize("external", [False, True])
def test_manual_update_preserves_video_and_can_be_rolled_back(manual_patch, external):
    root, folder, original = manual_patch
    dates = {name: (root / name).stat().st_mtime_ns for name in update_manual.MEDIA}
    if os.name != "nt":
        (root / "admin.pdf").chmod(0o600)
    modes = {name: (root / name).stat().st_mode & 0o777 for name in update_manual.DOCS}
    cmd = [sys.executable, "-I", "-S", str(folder / "update_manual.py"), str(root)]
    extra = ["--backup-dir", str(folder.parent)] if external else []
    subprocess.run([*cmd, "Apply", *extra], check=True)
    before = {p.name: p.stat().st_mtime_ns for p in root.iterdir()}
    assert (folder.parent if external else root).joinpath(update_manual.BACKUP).is_file()
    subprocess.run([*cmd, "Apply", *extra], check=True)
    assert before == {p.name: p.stat().st_mtime_ns for p in root.iterdir()}
    for name in update_manual.DOCS:
        assert (root / name).read_bytes() == (folder / "help" / name).read_bytes() != original[name]
        if os.name != "nt":
            assert (root / name).stat().st_mode & 0o777 == modes[name]
    html = (root / "index.html").read_text(encoding="utf-8")
    assert "手册 v1.1.29" in html and "视频 v1.1.27" in html and "中间过程文件" in html
    assert html.split('<div id="classroom"')[1].split("<footer>")[0] == (
        original["index.html"].decode().split('<div id="classroom"')[1].split("<footer>")[0])
    assert html.split("<script>")[1] == original["index.html"].decode().split("<script>")[1]
    # 模拟进程停在 PDF 和首页之间。可从已确认版本续装，也可恢复到老版本。
    (root / "index.html").write_bytes(original["index.html"])
    subprocess.run([*cmd, "Apply", *extra], check=True)
    assert (root / "index.html").read_text(encoding="utf-8") == html
    subprocess.run([*cmd, "Rollback", *extra], check=True)
    assert {p.name: p.read_bytes() for p in root.iterdir()} == original
    assert dates == {name: (root / name).stat().st_mtime_ns for name in update_manual.MEDIA}


@pytest.mark.parametrize("case", ["custom", "link", "video", "package", "backup"])
def test_manual_update_refuses_unverified_data(manual_patch, case):
    root, folder, _ = manual_patch
    action = "Apply"
    if case == "backup":
        update_manual.update(root, action)
        (root / update_manual.BACKUP).write_bytes(b"invalid")
        action = "Rollback"
    elif case == "custom":
        (root / "manual.pdf").write_bytes(b"custom")
    elif case == "link":
        os.link(root / "index.html", folder.parent / "alias")
    elif case == "video":
        (root / "lesson-05.mp4").unlink()
    else:
        (folder / "help" / "checklist.pdf").write_bytes(b"invalid")
    before = {p.name: p.read_bytes() for p in root.iterdir()}
    result = subprocess.run([sys.executable, "-I", "-S", str(folder / "update_manual.py"), str(root), action],
                            capture_output=True)
    assert result.returncode != 0 and b"Manual update failed" in result.stderr
    assert {p.name: p.read_bytes() for p in root.iterdir()} == before


def test_manual_update_restores_files_on_publish_error(manual_patch, monkeypatch):
    root, _, original = manual_patch
    replace = os.replace

    def fail_index(source, dest):
        if dest.name == "index.html":
            raise PermissionError("busy")
        replace(source, dest)

    monkeypatch.setattr(os, "replace", fail_index)
    with pytest.raises(PermissionError, match="busy"):
        update_manual.update(root, "Apply")
    assert {n: (root / n).read_bytes() for n in _TYPES} == original
