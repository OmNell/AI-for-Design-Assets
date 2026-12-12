"""在空卷中初始化本版生产配置。中断后只续写本安装器创建的临时文件。"""
import os
from pathlib import Path

import yaml
from app.config import Settings
from app.services.nas.factory import create_paths


def initialize(root: Path, source: Path) -> None:
    raw = yaml.safe_load(source.read_text(encoding="utf-8-sig"))
    config = Settings.model_validate(raw)
    if config.mode != "prod" or not config.bootstrap_admin.strip() or config.dev_users:
        raise ValueError("请配置生产模式及初始管理员 NAS 登录名。")
    if not config.nas.host.strip() or config.nas.host == "nas.company.local":
        raise ValueError("请填写实际 NAS 地址。")
    if config.bootstrap_admin.casefold() == config.nas.system_user.casefold():
        raise ValueError("初始管理员和 NAS 系统账号必须分开。")
    if config.nas.system_password_enc.get_secret_value() or config.ai.api_key_enc.get_secret_value():
        raise ValueError("新装配置中的系统密码和 API Key 密文字段应留空，登录后在管理界面设置。")
    if config.server.port != 8080:
        raise ValueError("此部署包使用服务端口 8080。")
    create_paths(config)
    raw["paths"] = {**raw.get("paths", {}), "data_dir": "/state/data"}
    content = yaml.safe_dump(raw, allow_unicode=True, sort_keys=False).encode()

    marker = root / ".workbench-fresh-v123"
    config_dir = root / "configuration"
    destination = config_dir / "config.yaml"
    staging = marker / "config.tmp"
    migration = root / ".workbench-migration-v117"
    entries = set(root.iterdir())
    if entries and (marker not in entries or entries - {marker, config_dir, migration}):
        raise ValueError("卷中已有内容，首次安装不能接管。")
    if any(entry.is_symlink() for entry in entries):
        raise ValueError("卷中存在不受支持的符号链接。")
    marker.mkdir(mode=0o700, exist_ok=True)
    if any(entry != staging or not entry.is_file() or entry.is_symlink() for entry in marker.iterdir()):
        raise ValueError("首次安装标记目录不匹配。")
    config_dir.mkdir(mode=0o700, exist_ok=True)
    if any(entry != destination or not entry.is_file() or entry.is_symlink() for entry in config_dir.iterdir()):
        raise ValueError("配置目录包含其他内容。")
    if destination.exists():
        if destination.read_bytes() != content:
            raise ValueError("卷中已有不同的配置，请使用上次初始化时的配置重试。")
    else:
        with staging.open("wb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.link(staging, destination)
    staging.unlink(missing_ok=True)
    if not migration.exists():
        with migration.open("x", encoding="utf-8") as stream:
            stream.write("Clean Windows Docker installation v1.1.23\n")


if __name__ == "__main__":
    os.umask(0o077)
    initialize(Path("/state"), Path("/input.yaml"))
