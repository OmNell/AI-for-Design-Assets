from pathlib import Path
import json
import shutil

import pytest

from app import __version__
from scripts.build_release import ROOT, check_version


def test_release_version_matches_source_and_accepts_candidates():
    version = f"v{__version__}"
    check_version(version)
    check_version(version + "-rc.1")
    assert f"$Version = '{version}'" in (ROOT / "scripts/build_release.ps1").read_text(encoding="utf-8-sig")
    with pytest.raises(ValueError, match="版本格式"):
        check_version(version + "-dev")
    with pytest.raises(ValueError, match="不一致"):
        check_version("v0.0.0")


def test_release_rejects_stale_lock_metadata(tmp_path: Path):
    for name in ("backend/app/__init__.py", "backend/pyproject.toml", "frontend/package.json",
                 "frontend/package-lock.json"):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    lock = tmp_path / "frontend/package-lock.json"
    data = json.loads(lock.read_text(encoding="utf-8"))
    data["packages"][""]["version"] = "0.0.0"
    lock.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="package-lock.json"):
        check_version(f"v{__version__}", tmp_path)
