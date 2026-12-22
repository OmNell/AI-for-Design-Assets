#!/usr/bin/env python3
"""用上一版可信 Docker ZIP 的运行环境和同提交的 Windows ZIP 构建离线安装及升级包。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
import tomllib
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import build_release

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "workbench-image.tar.gz"
INSTALLER = ("Install.ps1", "Upgrade.ps1", "init-volume.py", "stage-volume.py", "compose.yaml", "INSTALL.md")
SAMPLE = "config.production.example.yaml"
NOTES = "升级说明.txt"
PROJECT = "backend/pyproject.toml"
STATIC = "backend/app/static/"
REVISION = "org.opencontainers.image.revision"
VERSION = "org.opencontainers.image.version"


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=ROOT)


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def runtime(source: tarfile.TarFile, windows: Path, revision: str, version: str) -> dict[str, bytes]:
    manifest = build_release.verify(windows)
    if manifest["source_commit"] != revision or manifest["version"] != f"v{version}":
        raise ValueError("Windows ZIP 与待发布提交或版本不一致")
    files = {}
    for item in source:
        name = item.name
        if item.isdir() or name.endswith("/.gitkeep"):
            continue
        if name not in (PROJECT, "backend/alembic.ini") and not name.startswith(("backend/app/", "backend/alembic/")):
            continue
        if not item.isfile() or not build_release.eligible(name) or name.startswith(STATIC):
            raise ValueError(f"应用目录包含未授权文件 {name}")
        files[name] = source.extractfile(item).read()
    with ZipFile(windows) as archive:
        for name in manifest["files"]:
            if name.startswith(STATIC):
                files[name] = archive.read(name)
        if any(archive.read(name) != body for name, body in files.items()):
            raise ValueError("Windows ZIP 的后端与 Git 提交不一致")
    return {"opt/workbench/" + name: body for name, body in files.items()}


def make_tar(files: dict[str, bytes], stamp: int, *, app: bool = False) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        if app:
            dirs = {"state"}
            for name in files:
                dirs.update(str(path) for path in PurePosixPath(name).parents if str(path) != ".")
            for name in sorted(dirs):
                info = tarfile.TarInfo(name)
                info.type = tarfile.DIRTYPE
                info.mode = 0o700 if name == "state" else 0o755
                info.mtime = stamp
                archive.addfile(info)
        for name, body in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.mtime = stamp
            info.size = len(body)
            archive.addfile(info, io.BytesIO(body))
    return buffer.getvalue()


def read_image(blob: bytes) -> tuple[dict, dict, dict[str, bytes]]:
    # 只接受项目当前使用的单镜像 docker save 格式，核对每个未压缩层。
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as archive:
        files = {}
        for item in archive:
            if not item.isfile() or item.name in files:
                raise ValueError("镜像含未知或重复的归档项")
            files[item.name] = archive.extractfile(item).read()
    manifest, = json.loads(files.pop("manifest.json"))
    raw = files.pop(manifest["Config"])
    if manifest["Config"] != digest(raw) + ".json":
        raise ValueError("镜像配置摘要不匹配")
    config = json.loads(raw)
    if config["os"] != "linux" or config["architecture"] != "amd64" or not config["config"]["Cmd"]:
        raise ValueError("镜像须为可启动的 Linux amd64 应用")
    layers = manifest["Layers"]
    if len(layers) < 2 or len(layers) != len(files) or set(layers) != set(files):
        raise ValueError("镜像层清单不匹配")
    for name, diff in zip(layers, config["rootfs"]["diff_ids"], strict=True):
        value = digest(files[name])
        if diff != "sha256:" + value or name != value + "/layer.tar":
            raise ValueError(f"镜像层摘要不匹配 {name}")
    return manifest, config, files


def replace_app(base: Path, expected_sha: str, app: bytes, revision: str, source_sha: str,
                project: dict, stamp: int) -> bytes:
    with base.open("rb") as stream:
        if build_release.sha(stream) != expected_sha.lower():
            raise ValueError("上一版离线包 SHA-256 与批准值不符")
        with ZipFile(stream) as archive:
            manifest, config, files = read_image(archive.read(IMAGE))
    labels = config["config"]["Labels"]
    previous = labels[VERSION]
    if (manifest["RepoTags"] != [f"nas-design-workbench:{previous}"]
            or git("rev-parse", f"refs/tags/v{previous}^{{commit}}").decode().strip() != labels[REVISION]):
        raise ValueError("基础镜像版本与 Git 标签不一致")
    # 只在运行环境的依赖声明完全一致时复用旧层。
    old = tomllib.loads(git("show", f"{labels[REVISION]}:{PROJECT}").decode())
    version = project["project"]["version"]
    old["project"]["version"] = version
    if old != project:
        raise ValueError("后端依赖或构建配置已变化，需重新构建运行环境")
    del files[manifest["Layers"][-1]]
    value = digest(app)
    manifest["Layers"][-1] = value + "/layer.tar"
    files[manifest["Layers"][-1]] = app
    config["rootfs"]["diff_ids"][-1] = "sha256:" + value
    config["created"] = config["history"][-1]["created"] = datetime.fromtimestamp(stamp, timezone.utc).isoformat()
    labels.update({VERSION: version, REVISION: revision, "io.nas-workbench.source-sha256": source_sha})
    raw = json.dumps(config, separators=(",", ":")).encode()
    manifest["Config"] = digest(raw) + ".json"
    manifest["RepoTags"] = [f"nas-design-workbench:{version}"]
    files[manifest["Config"]] = raw
    files["manifest.json"] = json.dumps([manifest]).encode()
    return gzip.compress(make_tar(files, stamp), compresslevel=5, mtime=stamp)


def build(base: Path, base_sha: str, windows: Path, out: Path) -> Path:
    revision = git("rev-parse", "HEAD").decode().strip()
    stamp = int(git("show", "-s", "--format=%ct", revision))
    tree = git("archive", "--format=tar", revision)
    with tarfile.open(fileobj=io.BytesIO(tree)) as source:
        project = tomllib.loads(source.extractfile(PROJECT).read().decode())
        version = project["project"]["version"]
        app = make_tar(runtime(source, windows, revision, version), stamp, app=True)
        package = {name: source.extractfile("deploy/windows-docker/" + name).read() for name in INSTALLER}
        # 独立转换器只在需要 Office 预览时构建。与 Web 端共用同一提交的转换逻辑。
        for name in ("compose.yaml", "Dockerfile", ".dockerignore", "server.py"):
            package["preview/" + name] = source.extractfile("deploy/windows-docker/preview/" + name).read()
        package["preview/office_converter.py"] = source.extractfile("backend/app/services/office_converter.py").read()
        package[SAMPLE] = source.extractfile("backend/" + SAMPLE).read()
        notes = source.extractfile("deploy/windows-docker/" + NOTES).read().decode("utf-8-sig")
        package[NOTES] = notes.replace("{{REVISION}}", revision).replace("\n", "\r\n").encode("utf-8-sig")
    package[IMAGE] = replace_app(base, base_sha, app, revision, digest(tree), project, stamp)
    package["SHA256SUMS"] = "".join(f"{digest(data)}  {name}\n" for name, data in sorted(package.items())).encode()
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"nas-design-workbench-v{version}-windows-docker-update.zip"
    date = datetime.fromtimestamp(stamp, timezone.utc).timetuple()[:6]
    with ZipFile(target, "x") as archive:
        for name, data in sorted(package.items()):
            info = ZipInfo(name, date)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=ZIP_STORED if name == IMAGE else ZIP_DEFLATED)
    with ZipFile(target) as archive:
        if archive.namelist() != sorted(package) or any(archive.read(n) != data for n, data in package.items()):
            raise ValueError("离线 ZIP 写入校验失败")
        manifest, config, layers = read_image(archive.read(IMAGE))
        if (manifest["RepoTags"] != [f"nas-design-workbench:{version}"]
                or config["config"]["Labels"][REVISION] != revision or layers[manifest["Layers"][-1]] != app):
            raise ValueError("镜像与发布提交不一致")
    with target.open("rb") as stream:
        value = build_release.sha(stream)
    target.with_suffix(".zip.sha256").write_text(f"{value}  {target.name}\n", encoding="ascii")
    print(f"{target.absolute()}\nSHA-256 {value}")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True, help="上一版 Windows Docker ZIP")
    parser.add_argument("--base-sha", required=True, help="上一版发布页给出的 ZIP SHA-256")
    parser.add_argument("--windows", type=Path, required=True, help="同一提交构建并校验过的 Windows ZIP")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    build(**vars(parser.parse_args()))
