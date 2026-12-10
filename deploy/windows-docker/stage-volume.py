"""Copy a stopped Windows Docker installation into an empty update volume."""
import hashlib
import shutil
import sqlite3
import sys
from pathlib import Path

old = Path("/original")
new = Path("/upgrade")
required = ("configuration/config.yaml", "data/app.db", "data/secret.key", ".workbench-migration-v117")
expected = sys.argv[1]
if expected not in {"0027_company_map_retirement","0028_action_receipts","0029_product_remix","0030_usage_dashboard"}:
    sys.exit("Unexpected source schema.")
if not all((old / name).is_file() for name in required):
    sys.exit("The source volume is not a complete Windows Docker installation.")
if any(new.iterdir()):
    sys.exit("The update volume must be empty.")

def entries(root):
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

shutil.copytree(old, new, symlinks=True, dirs_exist_ok=True)
if entries(old) != entries(new):
    sys.exit("Copied volume verification failed.")
with sqlite3.connect("file:/upgrade/data/app.db?mode=ro", uri=True) as db:
    if db.execute("PRAGMA quick_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
        sys.exit("Copied database integrity check failed.")
    if db.execute("SELECT version_num FROM alembic_version").fetchall() != [(expected,)]:
        sys.exit("This update requires the matching database schema of the active installation.")
print("Stopped-volume copy and database integrity verified.")
