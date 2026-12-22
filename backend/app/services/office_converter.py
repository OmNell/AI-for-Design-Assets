"""本机或独立的无网络容器内将指定格式渲染为 PDF，仅依赖 Python 标准库。"""
from __future__ import annotations

from io import BytesIO
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

MAX_DOCUMENT_BYTES = 50 * 1024 * 1024
TIMEOUT = 45
_PACKAGES = {".docx": "word/document.xml", ".xlsx": "xl/workbook.xml", ".pptx": "ppt/presentation.xml",
             ".odt": "content.xml", ".ods": "content.xml", ".odp": "content.xml"}
OFFICE = frozenset(_PACKAGES) | {".doc", ".ppt", ".xls", ".rtf"}
_PROFILE = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting">
<prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop>
<prop oor:name="DisableActiveContent" oor:op="fuse"><value>true</value></prop>
<prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop>
</item></oor:items>"""


class ConversionError(Exception):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


def _validate(ext: str, data: bytes) -> None:
    if len(data) > MAX_DOCUMENT_BYTES:
        raise ConversionError("oversize")
    if ext not in OFFICE or not data:
        raise ConversionError("invalid")
    if ext in _PACKAGES:
        try:
            with ZipFile(BytesIO(data)) as package:
                entries = package.infolist()
                if len(entries) > 10000 or sum(e.file_size for e in entries) > MAX_DOCUMENT_BYTES * 6:
                    raise ConversionError("oversize")
                if _PACKAGES[ext] not in package.namelist() or any(
                    e.flag_bits & 1 or e.filename.lower().endswith("vbaproject.bin") for e in entries
                ):
                    raise ConversionError("invalid")
        except (BadZipFile, ValueError, NotImplementedError):
            raise ConversionError("invalid") from None
    elif not data.startswith(b"{\\rtf" if ext == ".rtf" else bytes.fromhex("d0cf11e0a1b11ae1")):
        raise ConversionError("invalid")


def _executable() -> str:
    override = os.environ.get("NASWB_SOFFICE")
    if override:
        if Path(override).is_absolute() and Path(override).is_file():
            return override
        raise ConversionError("unavailable")
    candidates = [Path(os.environ[k]) / "LibreOffice/program/soffice.com"
                  for k in ("ProgramFiles", "ProgramFiles(x86)") if k in os.environ]
    candidates.append(Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"))
    for name in candidates:
        if name.is_file():
            return str(name)
    path = shutil.which("soffice") or shutil.which("libreoffice")
    if not path:
        raise ConversionError("unavailable")
    return path


def _run(command: list[str], folder: Path) -> None:
    # 不把主服务的配置、令牌和原始路径带入转换进程。
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR", "LANG", "LC_ALL", "ProgramFiles",
                                     "ProgramFiles(x86)", "ProgramData", "COMSPEC", "PATHEXT") if k in os.environ}
    env.update(dict.fromkeys(("HOME", "TEMP", "TMP", "TMPDIR", "USERPROFILE"), str(folder)))
    if sys.platform == "darwin":
        # 部分 headless 发行版的 fontconfig 不读取系统中文字体目录。
        fonts = folder / "fonts.conf"
        fonts.write_text('<fontconfig><dir>/System/Library/Fonts</dir><dir>/Library/Fonts</dir>'
                         '<cachedir prefix="xdg">fontconfig</cachedir></fontconfig>', encoding="utf-8")
        env["FONTCONFIG_FILE"] = str(fonts)
    with subprocess.Popen(command, cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=os.name != "nt") as process:
        try:
            if process.wait(timeout=TIMEOUT):
                raise ConversionError("invalid")
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                try:
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], timeout=5,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                process.kill()
            else:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            raise ConversionError("timeout") from None


def convert(ext: str, data: bytes) -> bytes:
    _validate(ext, data)
    exe = _executable()
    try:
        with TemporaryDirectory(prefix="naswb-office-") as temp:
            folder = Path(temp).resolve()
            profile = folder / "profile"
            (profile / "user").mkdir(parents=True)
            (profile / "user/registrymodifications.xcu").write_text(_PROFILE, encoding="utf-8")
            source = folder / ("input" + ext)
            source.write_bytes(data)
            _run([exe, "-env:UserInstallation=" + profile.as_uri(), "--headless", "--nologo", "--norestore",
                  "--nodefault", "--nofirststartwizard", "--convert-to", "pdf", "--outdir", str(folder),
                  str(source)], folder)
            pdf = folder / "input.pdf"
            if not pdf.is_file() or pdf.is_symlink():
                raise ConversionError("invalid")
            if pdf.stat().st_size > MAX_DOCUMENT_BYTES:
                raise ConversionError("oversize")
            result = pdf.read_bytes()
            if not result.startswith(b"%PDF-"):
                raise ConversionError("invalid")
            return result
    except OSError:
        raise ConversionError("unavailable") from None


def read_body(stream) -> bytes:
    data = stream.read(MAX_DOCUMENT_BYTES + 1)
    if len(data) > MAX_DOCUMENT_BYTES:
        raise ConversionError("oversize")
    return data


def request_pdf(address: str, ext: str, data: bytes) -> bytes:
    """隔离模式只向本地 Unix 套接字发送扩展名和文件内容，失败时禁止在 Web 进程内回退。"""
    if ext not in OFFICE:
        raise ConversionError("invalid")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(TIMEOUT + 10)
            client.connect(address)
            client.sendall(ext.encode("ascii") + b"\n")
            client.sendall(data)
            client.shutdown(socket.SHUT_WR)
            with client.makefile("rb") as stream:
                reply = read_body(stream)
            if reply in (b"invalid", b"timeout", b"oversize"):
                raise ConversionError(reply.decode("ascii"))
            if reply.startswith(b"%PDF-"):
                return reply
            raise ConversionError("unavailable")
    except TimeoutError:
        raise ConversionError("timeout") from None
    except OSError:
        raise ConversionError("unavailable") from None
