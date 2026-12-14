from contextlib import closing
from pathlib import Path
import re
import runpy
import sqlite3

import pytest
import yaml

from app import __version__

ROOT = Path(__file__).resolve().parents[3]
DEPLOY = ROOT / "deploy/windows-docker"
VERSION = __version__.lstrip("v")
STAGE = runpy.run_path(str(DEPLOY / "stage-volume.py"))


def test_compose_install_upgrade_and_rollback_agree_on_release():
    compose = yaml.safe_load((DEPLOY / "compose.yaml").read_text(encoding="utf-8"))
    service = compose["services"]["web"]
    image = f"nas-design-workbench:{VERSION}"
    major, _, patch = VERSION.split(".")
    prefix = f"nas-design-workbench-state-v{major}{patch}-"
    assert service["image"] == image
    assert service["platform"] == "linux/amd64"
    assert service["pull_policy"] == "never"
    assert compose["volumes"]["state"] == {"name": prefix + "clean", "external": True}
    health = f"['version'].lstrip('v')=='{VERSION}'"
    assert health in service["healthcheck"]["test"][-1]
    install = (DEPLOY / "Install.ps1").read_text(encoding="utf-8-sig")
    upgrade = (DEPLOY / "Upgrade.ps1").read_text(encoding="utf-8-sig")
    assert f"$tag = '{image}'" in install and f"$tag = '{image}'" in upgrade
    assert f"$volume = '{prefix}clean'" in install
    assert f"fresh-version={VERSION}" in install
    assert f"Workbench {VERSION} is healthy" in install
    assert health in upgrade and f'$next = "{prefix}' in upgrade
    assert f"$volume -notmatch '^{prefix}[0-9a-f]{{32}}$'" in upgrade
    assert "('0031_usage_upload_details',)" in upgrade
    notes = (DEPLOY / "升级说明.txt").read_text(encoding="utf-8")
    assert "0031_usage_upload_details" in notes and f"version 为 {VERSION}" in notes
    assert prefix + "clean" in (DEPLOY / "INSTALL.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(("patch", "schema"), [
    (22, "0030_usage_dashboard"),
    (23, "0030_usage_dashboard"),
    (24, "0031_usage_upload_details"),
    (25, "0031_usage_upload_details"),
])
def test_upgrade_accepts_clean_and_upgraded_volumes_only_for_matching_version(patch, schema):
    upgrade = (DEPLOY / "Upgrade.ps1").read_text(encoding="utf-8-sig")
    rule = next(line for line in upgrade.splitlines() if f"$ImageName -eq 'nas-design-workbench:1.1.{patch}'" in line)
    pattern = rule.split("$VolumeName -match '")[1].split("'")[0]
    prefix = f"nas-design-workbench-state-v1{patch}-"
    assert f"return '{schema}'" in rule and schema in STAGE["SCHEMAS"]
    assert re.fullmatch(pattern, prefix + "clean")
    assert re.fullmatch(pattern, prefix + "a1" * 16)
    assert not re.fullmatch(pattern, prefix + "clean-copy")
    assert not re.fullmatch(pattern, f"nas-design-workbench-state-v1{patch + 1}-clean")


def test_fresh_install_can_resume_but_does_not_overwrite_data(tmp_path):
    initialize = runpy.run_path(str(DEPLOY / "init-volume.py"))["initialize"]
    config = yaml.safe_load((ROOT / "backend/config.production.example.yaml").read_text(encoding="utf-8"))
    config["bootstrap_admin"] = "qa-admin"
    config["nas"]["host"] = "nas.test"
    source = tmp_path / "config.yaml"
    source.write_text(yaml.safe_dump(config), encoding="utf-8")
    volume = tmp_path / "state"
    volume.mkdir()
    initialize(volume, source)
    initialize(volume, source)
    major, _, patch = VERSION.split(".")
    assert (volume / f".workbench-fresh-v{major}{patch}").is_dir()
    target = volume / "configuration/config.yaml"
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["paths"]["data_dir"] == "/state/data"
    assert VERSION in (volume / ".workbench-migration-v117").read_text(encoding="utf-8")
    (volume / "data").mkdir()
    with pytest.raises(ValueError, match="卷中已有内容"):
        initialize(volume, source)


@pytest.mark.parametrize("schema", sorted(STAGE["SCHEMAS"]))
def test_stage_preserves_original_and_checks_copied_schema(tmp_path, schema):
    old, new = tmp_path / "original", tmp_path / "upgrade"
    (old / "configuration").mkdir(parents=True)
    (old / "data").mkdir()
    new.mkdir()
    for name in ("configuration/config.yaml", "data/secret.key", ".workbench-migration-v117"):
        (old / name).write_bytes(b"test fixture")
    with closing(sqlite3.connect(old / "data/app.db")) as db:
        db.execute("CREATE TABLE alembic_version (version_num TEXT)")
        db.execute("INSERT INTO alembic_version VALUES (?)", (schema,))
        db.commit()
    before = STAGE["entries"](old)
    STAGE["stage"](old, new, schema)
    assert STAGE["entries"](new) == STAGE["entries"](old) == before
    with pytest.raises(SystemExit, match="must be empty"):
        STAGE["stage"](old, new, schema)
    mismatch = tmp_path / "mismatch"
    mismatch.mkdir()
    with pytest.raises(SystemExit, match="matching database schema"):
        STAGE["stage"](old, mismatch, next(iter(STAGE["SCHEMAS"] - {schema})))
    assert STAGE["entries"](old) == before
