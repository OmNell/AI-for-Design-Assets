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
    assert f"'io.nas-workbench.fresh-version' -ne '{VERSION}'" in install
    assert f"Workbench {VERSION} is healthy" in install
    assert health in upgrade and f'$next = "{prefix}' in upgrade
    assert f"$volume -notmatch '^{prefix}[0-9a-f]{{32}}$'" in upgrade
    assert STAGE["TARGET_SCHEMA"] == "0034_briefings"
    assert f"('{STAGE['TARGET_SCHEMA']}',)" in upgrade
    assert "select revision from search_revision" in upgrade
    assert "'briefings','briefing_deliveries'" in upgrade
    assert "$schema = Get-SourceRevision $web.Config.Image $volume" in upgrade
    assert "python $tag -c $clone $schema" in upgrade
    assert "$null = Get-SourceRevision $model.services.web.image $model.volumes.state.name" in upgrade
    assert upgrade.index("if ($web.Config.Image -eq $tag) { throw") < upgrade.index("Invoke-Docker image load")
    assert f"$ImageName -eq '{image}'" not in upgrade
    notes = (DEPLOY / "升级说明.txt").read_text(encoding="utf-8")
    assert "0031_usage_upload_details" in notes and STAGE["TARGET_SCHEMA"] in notes
    assert "同版本覆盖会被阻止" in notes and f"version 为 {VERSION}" in notes
    assert f"离线升级 v{VERSION}" in notes and "{{REVISION}}" in notes
    guide = (DEPLOY / "INSTALL.md").read_text(encoding="utf-8")
    assert prefix + "clean" in guide and f"Workbench {VERSION} is healthy" in guide


def test_help_is_a_shared_read_only_volume_on_install_and_upgrade():
    compose = yaml.safe_load((DEPLOY / "compose.yaml").read_text(encoding="utf-8"))
    install = (DEPLOY / "Install.ps1").read_text(encoding="utf-8-sig")
    upgrade = (DEPLOY / "Upgrade.ps1").read_text(encoding="utf-8-sig")
    volume = "nas-design-workbench-help"
    for script in (install, upgrade):
        assert f"$helpVolume = '{volume}'" in script
        assert "io.nas-workbench.purpose=help" in script
        assert "Assert-HelpVolume -Create" in script
        assert "Assert-HelpMount $web" in script
        assert "volume rm" not in script
    assert upgrade.index("Assert-HelpVolume -Create") < upgrade.index("Invoke-Docker stop --timeout 45 $web.Id", upgrade.index("$next ="))
    override = upgrade.split('@"\n', 1)[1].split('\n"@', 1)[0]
    model = yaml.safe_load(override.replace("$helpVolume", volume))
    for definition in (compose, model):
        assert definition["volumes"]["help"] == {"name": volume, "external": True}
        web = definition["services"]["web"]
        assert web["environment"]["NASWB_HELP_DIR"] == "/workbench-help"
        assert "help:/workbench-help:ro" in web["volumes"]
    assert "state:/state" in compose["services"]["web"]["volumes"]
    for guide in ("升级说明.txt", "INSTALL.md"):
        text = (DEPLOY / guide).read_text(encoding="utf-8")
        assert volume in text and "Install-Help.ps1 -Target Docker" in text
        assert "nas-workbench-help-v1.1.27.zip" in text
        assert "nas-workbench-manual-v1.1.29.zip" in text and "Update-Manual.ps1 -Target Docker" in text
        assert "AI 运营简报" in text and "告警" in text and "钉钉" in text


def test_preview_socket_is_a_separate_installer_managed_volume():
    compose = yaml.safe_load((DEPLOY / "compose.yaml").read_text(encoding="utf-8"))
    install = (DEPLOY / "Install.ps1").read_text(encoding="utf-8-sig")
    upgrade = (DEPLOY / "Upgrade.ps1").read_text(encoding="utf-8-sig")
    preview = yaml.safe_load((DEPLOY / "preview/compose.yaml").read_text(encoding="utf-8"))
    volume = "nas-design-workbench-office-v1"
    for script in (install, upgrade):
        assert f"$previewVolume = '{volume}'" in script
        assert "io.nas-workbench.purpose=office-socket" in script
        assert "Assert-PreviewVolume -Create" in script
        assert "Assert-PreviewMount $web" in script
    assert install.index("Assert-PreviewVolume -Create") < install.index("Invoke-Docker @compose up")
    assert upgrade.index("Assert-PreviewVolume -Create") < upgrade.index("Invoke-Docker stop --timeout 45 $web.Id", upgrade.index("$next ="))
    override = yaml.safe_load(upgrade.split('@"\n', 1)[1].split('\n"@', 1)[0])
    for definition in (compose, override, preview):
        assert definition["volumes"]["preview"] == {"name": volume, "external": True}
    for guide in ("升级说明.txt", "INSTALL.md"):
        text = (DEPLOY / guide).read_text(encoding="utf-8")
        assert volume in text and "钉钉简报附带成员操作" in text


@pytest.mark.parametrize(("patch", "schema"), [
    (22, "0030_usage_dashboard"),
    (23, "0030_usage_dashboard"),
    (24, "0031_usage_upload_details"),
    (25, "0031_usage_upload_details"),
    (26, "0031_usage_upload_details"),
    (27, "0032_search_fields"),
    (28, "0032_search_fields"),
    (29, "0033_project_categories"),
    (30, "0034_briefings"),
    (31, "0034_briefings"),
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
    assert not re.fullmatch(pattern, f"nas-design-workbench-state-v1{patch + 1}-" + "a1" * 16)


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


@pytest.mark.parametrize("schema", ["0031_usage_upload_details", "0032_search_fields", "0033_project_categories", "0034_briefings"])
def test_volume_migrates_without_rewriting_assets_or_triggering_embedding(tmp_path, schema):
    """从 v1.1.26 至 v1.1.31 升级时，保留原卷、档案、向量、索引与简报回执。"""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import func, select

    from app.db.database import BACKEND_DIR, Database
    from app.db.models import (AiCall, Briefing, BriefingDelivery, CatalogFile, FieldIndex, FieldVector, Job, Product,
                               ProductEmbedding, ProductFieldEmbedding, ProductTag, Project, SearchRevision, User, utcnow)
    from app.services.backup.format import inventory

    old, new = tmp_path / "original", tmp_path / "upgrade"
    (old / "configuration").mkdir(parents=True)
    new.mkdir()
    source = Database(old / "data")
    for name in ("configuration/config.yaml", "data/secret.key", ".workbench-migration-v117"):
        (old / name).write_bytes(b"test fixture")
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    try:
        with source.engine.begin() as conn:
            config.attributes["connection"] = conn
            command.upgrade(config, schema)
        has_briefings = schema == "0034_briefings"
        has_categories = has_briefings or schema == "0033_project_categories"
        has_fields = has_categories or schema == "0032_search_fields"
        revision = 0
        with source.session() as session:
            session.add(Project(id=1, project_code="P1", company_name="历史企业", won=True,
                                project_name="历史项目", folder_name="P1_历史企业_历史项目"))
            if has_categories:
                for identifier, category in enumerate(("paused", "self_developed"), 2):
                    session.add(Project(id=identifier, project_code=f"P{identifier}", company_name="历史企业",
                                        won=category, project_name="分类测试", folder_name=f"P{identifier}-历史企业-分类测试"))
            session.flush()
            session.add(CatalogFile(id=2, project_id=1, rel_path="杯.jpg", size=80, mtime=3,
                                    fingerprint="fixture", category="main"))
            session.flush()
            session.add(Product(id=3, project_id=1, product_code="P1-001", kind="item", display_name="水杯",
                                file_id=2, archive_rel_path="杯.jpg", ingested_at=utcnow()))
            session.flush()
            session.add(ProductTag(product_id=3, field_key="color", value="蓝色", source="manual",
                                   confirmation_status="confirmed_value"))
            session.add(ProductEmbedding(product_id=3, model_id="m", model_version="v", index_generation=1,
                                         text_hash="a" * 64, dimension=1, embedding=b"1234", state="ready"))
            if has_fields:
                session.add(FieldIndex(id=4, model_id="m", model_version="v", model_generation=1, dimension=1,
                                       status="formal", requests_per_second=1))
                session.add(FieldVector(id=5, model_id="m", model_version="v", dimension=1, text_hash="b" * 64,
                                        state="ready", embedding=b"5678"))
                session.flush()
                session.add(ProductFieldEmbedding(generation=4, product_id=3, field_key="color", vector_id=5,
                                                  source_hash="c" * 64, text_hash="b" * 64))
                session.flush()
                revision = session.get(SearchRevision, 1).revision
            if has_briefings:
                session.add(User(id=7, username="admin-test"))
                session.flush()
                day = utcnow().date()
                session.add(Briefing(id=1, kind="daily", start=day, end=day, title="升级前日报", source="manual",
                                     requested_by=7, revision=1, status="ready", options={"sections": ["activity"]},
                                     data={"preview": "历史汇总"}))
                session.flush()
                session.add(BriefingDelivery(id=1, report_id=1, target_key="test", label="测试群", actor_id=7,
                                             revision=1, automatic=False, status="sent", attempts=1))
    finally:
        source.close()
    original = inventory(old / "data/app.db")
    assert ("field_vectors" in original) == has_fields
    before = STAGE["entries"](old)
    STAGE["stage"](old, new, schema)
    target = Database(new / "data")
    try:
        target.migrate()
        target.migrate()
        with closing(sqlite3.connect(new / "data/app.db")) as db:
            assert db.execute("SELECT version_num FROM alembic_version").fetchall() == [(STAGE["TARGET_SCHEMA"],)]
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
        upgraded = inventory(new / "data/app.db")
        assert all(upgraded[name] == data for name, data in original.items())
        assert upgraded["field_vectors"]["count"] == int(has_fields)
        with target.session() as session:
            for model in (AiCall, Job):
                assert session.scalar(select(func.count()).select_from(model)) == 0
            for model in (Briefing, BriefingDelivery):
                assert session.scalar(select(func.count()).select_from(model)) == int(has_briefings)
            if has_briefings:
                assert session.get(Briefing, 1).data == {"preview": "历史汇总"}
                assert session.get(BriefingDelivery, 1).status == "sent"
            if has_categories:
                assert session.scalars(select(Project.won).order_by(Project.id)).all() == [True, "paused", "self_developed"]
            for model in (FieldIndex, FieldVector, ProductFieldEmbedding):
                assert session.scalar(select(func.count()).select_from(model)) == int(has_fields)
            assert session.get(SearchRevision, 1).revision == revision
            tag = session.scalar(select(ProductTag))
            assert tag.value == "蓝色"
            tag.value = "深蓝色"
        with target.session() as session:
            assert session.get(SearchRevision, 1).revision > revision
        assert STAGE["entries"](old) == before
    finally:
        target.close()
