"""独立帮助资料包在未登录、应用升级及缺失情况下的访问约定。"""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.mark.parametrize("configuration", ["config.yaml", "configuration/config.yaml"])
def test_help_install_without_restart_and_reuse(settings, tmp_path, monkeypatch, configuration):
    monkeypatch.delenv("NASWB_HELP_DIR", raising=False)
    monkeypatch.setenv("NASWB_CONFIG", str(tmp_path / configuration))
    root = tmp_path / "help"
    for version in ("v1", "v2"):
        static = tmp_path / "releases" / version / "static"
        static.mkdir(parents=True)
        (static / "index.html").write_text(version)
        with TestClient(create_app(settings, static_dir=static)) as client:
            if version == "v1":
                missing = client.get("/help/")
                assert missing.status_code == 200 and "安装帮助资料包" in missing.text
                assert str(tmp_path) not in missing.text and 'href="/"' in missing.text
                assert client.get("/help/manual.pdf").status_code == 404
                assert not root.exists()
                root.mkdir()
                (root / "index.html").write_text("<h1>实操课堂</h1>", encoding="utf-8")
            assert client.get("/").text == version
            redirect = client.get("/help?play=1", follow_redirects=False)
            assert redirect.status_code == 307 and redirect.headers["location"] == "/help/?play=1"
            page = client.get("/help/")
            assert page.status_code == 200 and page.text == "<h1>实操课堂</h1>"
            assert client.get("/help/index.html").content == page.content
            assert client.head("/help/").headers["content-length"] == str(len(page.content))
            csp = page.headers["content-security-policy"]
            assert "sandbox allow-scripts" in csp and "allow-same-origin" not in csp
            assert "connect-src 'none'" in csp and "media-src 'self'" in csp
            assert "set-cookie" not in page.headers
            assert client.get("/api/auth/me").status_code == 401


def test_help_docker_mount_media_ranges_and_pdf(settings, tmp_path, monkeypatch):
    root = tmp_path / "workbench-help"
    root.mkdir()
    monkeypatch.setenv("NASWB_HELP_DIR", str(root))
    (root / "index.html").write_text("independent")
    (root / "cover.jpg").write_bytes(b"image")
    for n in range(7):
        (root / f"lesson-{n:02}.mp4").write_bytes(b"0123456789")
    for name in ("manual", "uploader", "first-review", "final-review", "business", "admin", "checklist"):
        (root / f"{name}.pdf").write_bytes(b"%PDF")
    with TestClient(create_app(settings, config_file=tmp_path / "configuration" / "config.yaml")) as client:
        assert client.get("/help/").text == "independent"
        assert client.get("/help/cover.jpg").headers["content-type"] == "image/jpeg"
        for path in root.glob("*.pdf"):
            result = client.get(f"/help/{path.name}")
            assert result.content == b"%PDF"
            assert result.headers["content-type"] == "application/pdf"
            assert result.headers["content-disposition"].startswith("inline")
            download = client.get(f"/help/{path.name}?download=1")
            assert download.headers["content-disposition"].startswith("attachment")
            assert download.content == result.content
        for path in root.glob("*.mp4"):
            url = f"/help/{path.name}"
            head = client.head(url)
            assert head.status_code == 200 and not head.content
            assert head.headers["content-type"] == "video/mp4"
            assert head.headers["accept-ranges"] == "bytes"
            result = client.get(url, headers={"Range": "bytes=4-6"})
            assert result.status_code == 206 and result.content == b"456"
            assert result.headers["content-range"] == "bytes 4-6/10"
            assert client.get(url, headers={"Range": "bytes=20-"}).status_code == 416


def test_help_allowlist_blocks_spa_fallback_and_unlisted_files(settings, tmp_path, monkeypatch):
    monkeypatch.delenv("NASWB_HELP_DIR", raising=False)
    root = tmp_path / "help"
    root.mkdir()
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("spa")
    (tmp_path / "manual.pdf").write_text("outside")
    private = ("secret.key", "internal.pdf", "other.html", "lesson-07.mp4", ".manual-v1.1.29.rollback.zip")
    for name in private:
        (root / name).write_text("private")
    (root / "admin.pdf").mkdir()
    (root / "manual.pdf").hardlink_to(tmp_path / "manual.pdf")
    with TestClient(create_app(settings, static_dir=static, config_file=tmp_path / "config.yaml")) as client:
        for name in (*private, "admin.pdf", "manual.pdf",
                     "sub/manual.pdf", "%2e%2e/manual.pdf", "%2e%2e%5cmanual.pdf", "manual.pdf%3Asecret",
                     "lesson-00.mp4", "cover.jpg", "index.html"):
            result = client.get(f"/help/{name}")
            assert result.status_code == 404 and result.json()["code"] == "http_404"
        assert client.post("/help/").status_code == 405


def test_help_rejects_symlinked_root_and_files(settings, tmp_path, monkeypatch):
    root = tmp_path / "help"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (other / "index.html").write_text("outside")
    try:
        (root / "index.html").symlink_to(other / "index.html")
        (tmp_path / "alias").symlink_to(other, target_is_directory=True)
    except OSError:
        pytest.skip("当前系统不允许创建测试符号链接")
    for mount in (root, tmp_path / "alias"):
        monkeypatch.setenv("NASWB_HELP_DIR", str(mount))
        with TestClient(create_app(settings, config_file=tmp_path / "config.yaml")) as client:
            assert client.get("/help/").status_code == 404
