"""文档预览只转换内存中的文档，拒绝无效输入、超限结果和失效的转换服务。"""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import runpy
import socket
import sys
from zipfile import ZipFile

import pytest
import yaml

from app.errors import AppError
from app.services import document_preview as preview, office_converter as converter

DEPLOY = Path(__file__).resolve().parents[3] / "deploy/windows-docker"
PDF = b"%PDF-1.7\n%%EOF"
RTF = rb"{\rtf1\ansi Test}"


def package(*entries):
    out = BytesIO()
    with ZipFile(out, "w") as archive:
        for name in entries:
            archive.writestr(name, "<test/>")
    return out.getvalue()


@pytest.mark.parametrize("name,content", [
    ("hello.pdf", b"<html>"), ("hello.docx", b"invalid"), ("hello.xls", b"not an OLE file"),
    ("hello.xlsx", package("ppt/presentation.xml")), ("slide.pptx", package("ppt/presentation.xml", "ppt/vbaProject.bin")),
    ("hello.docm", package("word/document.xml")), ("invalid.svg", b"<svg/>"), ("file.rtf", b""),
])
def test_preview_rejects_unsupported_and_mislabeled_documents(name, content, monkeypatch):
    monkeypatch.delenv("NASWB_OFFICE_SOCKET", raising=False)
    monkeypatch.setattr(converter, "_run", lambda *args: pytest.fail("不应启动转换器"))
    with pytest.raises(AppError) as raised:
        preview.preview_document(name, content)
    assert raised.value.status_code in (415, 422)


def test_only_safe_filenames_and_private_profile_reach_converter(monkeypatch):
    monkeypatch.delenv("NASWB_OFFICE_SOCKET", raising=False)
    monkeypatch.setenv("NASWB_SOFFICE", sys.executable)
    paths = []

    def render(command, work):
        assert "机密" not in " ".join(command) and "--headless" in command
        assert any(part == "-env:UserInstallation=" + (work / "profile").as_uri() for part in command)
        assert "DisableMacrosExecution" in (work / "profile/user/registrymodifications.xcu").read_text()
        assert (work / "input.docx").read_bytes() == content
        paths.append(work)
        (work / "input.pdf").write_bytes(PDF)

    monkeypatch.setattr(converter, "_run", render)
    content = package("word/document.xml")
    assert preview.preview_document("机密/报价.DOCX", content) == PDF
    assert preview.preview_document("新文件.docx", content) == PDF
    assert paths[0] != paths[1] and not any(p.exists() for p in paths)


def test_unavailable_or_oversize_preview_never_returns_source(monkeypatch, tmp_path):
    monkeypatch.delenv("NASWB_OFFICE_SOCKET", raising=False)
    monkeypatch.setenv("NASWB_SOFFICE", str(tmp_path / "no-such-program"))
    assert preview.preview_document("PDF.PDF", PDF) == PDF
    with pytest.raises(AppError) as error:
        preview.preview_document("sample.rtf", RTF)
    assert error.value.status_code == 503
    monkeypatch.setattr(preview, "MAX_DOCUMENT_BYTES", 10)
    with pytest.raises(AppError) as error:
        preview.preview_document("big.pdf", PDF)
    assert error.value.status_code == 413


def test_converter_timeout_stops_process_and_removes_temporary_files(monkeypatch):
    monkeypatch.delenv("NASWB_OFFICE_SOCKET", raising=False)
    monkeypatch.setenv("NASWB_SOFFICE", sys.executable)
    monkeypatch.setattr(converter, "TIMEOUT", 0.25)
    run, workdirs = converter._run, []

    def hang(command, work):
        workdirs.append(work)
        run([sys.executable, "-c", "import time; time.sleep(10)"], work)

    monkeypatch.setattr(converter, "_run", hang)
    with pytest.raises(AppError) as error:
        preview.preview_document("sample.rtf", RTF)
    assert error.value.status_code == 504
    assert workdirs and not workdirs[0].exists()


@pytest.mark.skipif(sys.platform == "win32", reason="仅 Docker 端使用 Unix 套接字")
def test_isolated_office_worker_and_outage(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "office_converter", converter)
    respond = runpy.run_path(str(DEPLOY / "preview/server.py"))["respond"]
    monkeypatch.setattr(preview, "convert", lambda *args: pytest.fail("隔离模式禁止回退至本机"))
    monkeypatch.setattr(converter, "_executable", lambda: "soffice")
    monkeypatch.setattr(converter, "_run", lambda cmd, d: (d / "input.pdf").write_bytes(PDF))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NASWB_OFFICE_SOCKET", "test.sock")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as service:
        service.bind("test.sock")
        service.listen(1)
        service.settimeout(3)

        def server():
            for _ in range(2):
                with service.accept()[0] as peer:
                    respond(peer)

        with ThreadPoolExecutor(max_workers=1) as executor:
            task = executor.submit(server)
            assert preview.preview_document("internal.rtf", RTF) == PDF
            with pytest.raises(AppError) as error:
                preview.preview_document("invalid.ppt", b"not Office")
            assert error.value.status_code == 422
            task.result(timeout=4)
    with pytest.raises(AppError) as error:
        preview.preview_document("internal.rtf", RTF)
    assert error.value.status_code == 503


def test_windows_docker_preview_uses_separate_volume_and_no_external_network():
    isolated = yaml.safe_load((DEPLOY / "preview/compose.yaml").read_text(encoding="utf-8"))
    worker = isolated["services"]["office"]
    assert worker["network_mode"] == "none" and worker["read_only"] and "ports" not in worker
    assert worker["volumes"] == ["preview:/run/preview"] and isolated["volumes"]["preview"]["external"]
    compose = yaml.safe_load((DEPLOY / "compose.yaml").read_text(encoding="utf-8"))
    upgrade = (DEPLOY / "Upgrade.ps1").read_text(encoding="utf-8-sig")
    override = yaml.safe_load(upgrade.split('@"\n', 1)[1].split('\n"@', 1)[0])
    for plan in (compose, override):
        assert plan["volumes"]["preview"]["name"] == isolated["volumes"]["preview"]["name"]
        assert "preview:/run/preview:ro" in plan["services"]["web"]["volumes"]
        assert plan["services"]["web"]["environment"]["NASWB_OFFICE_SOCKET"] == "/run/preview/office.sock"
