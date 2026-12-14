"""教学资料与应用包的边界。测试使用微型样本，不需要本机 output 目录。"""
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest

from app.api.help_center import _TYPES
from scripts import build_help, build_release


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
