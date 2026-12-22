"""Copy a stopped Windows Docker installation into an empty update volume."""
from contextlib import closing
import hashlib
import shutil
import sqlite3
import sys
from pathlib import Path

# 来源和迁移目标分开核验，已发布版本保留其原始表结构。
TARGET_SCHEMA = "0034_briefings"
SCHEMAS = {
    "0027_company_map_retirement",
    "0028_action_receipts",
    "0029_product_remix",
    "0030_usage_dashboard",
    "0031_usage_upload_details",
    "0032_search_fields",  # v1.1.27 与 v1.1.28 使用相同的表结构。
    "0033_project_categories",  # v1.1.29
    "0034_briefings",  # v1.1.30 到 v1.1.31 沿用原有数据库结构，仍须核验后复制。
}


def entries(root: Path) -> dict:
    result = {}
    for item in root.rglob("*"):
        rel = item.relative_to(root)
        if item.is_symlink():
            result[rel] = ("link", item.readlink().as_posix())
        elif item.is_file():
            with item.open("rb") as handle:
                result[rel] = ("file", hashlib.file_digest(handle, "sha256").hexdigest())
        elif item.is_dir():
            result[rel] = ("dir",)
        else:
            sys.exit("An unsupported file is present. No changes were made to the source.")
    return result


def stage(old: Path, new: Path, expected: str) -> None:
    if expected not in SCHEMAS:
        sys.exit("Unexpected source schema.")
    required = ("configuration/config.yaml", "data/app.db", "data/secret.key", ".workbench-migration-v117")
    for name in required:
        path = old / name
        if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
            sys.exit("The source volume is not a complete Windows Docker installation.")
    if any(new.iterdir()):
        sys.exit("The update volume must be empty.")

    shutil.copytree(old, new, symlinks=True, dirs_exist_ok=True)
    if entries(old) != entries(new):
        sys.exit("Copied volume verification failed.")
    uri = (new / "data/app.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
            sys.exit("Copied database integrity check failed.")
        if db.execute("SELECT version_num FROM alembic_version").fetchall() != [(expected,)]:
            sys.exit("This update requires the matching database schema of the active installation.")
    print("Stopped-volume copy and database integrity verified.")


if __name__ == "__main__":
    stage(Path("/original"), Path("/upgrade"), sys.argv[1])
