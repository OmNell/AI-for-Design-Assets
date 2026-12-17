"""Apply or roll back the manual update in an existing help directory. Python 3.12+."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile
from zipfile import BadZipFile, ZipFile

SOURCE = Path(__file__).resolve().parent
DOCS = ("manual.pdf", "uploader.pdf", "first-review.pdf", "final-review.pdf",
        "business.pdf", "admin.pdf", "checklist.pdf", "index.html")  # Publish the page last.
MEDIA = {"cover.jpg", *(f"lesson-{i:02}.mp4" for i in range(7))}
BACKUP = ".manual-v1.1.29.rollback.zip"


def check_type(path, *, directory=False):
    info = path.lstat()
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    expected = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if reparse or not expected:
        raise ValueError(f"Unexpected file type or link: {path.name}")


def digest(path):
    check_type(path)
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def manifest(filename, required):
    path = SOURCE / filename
    check_type(path)
    lines = path.read_text(encoding="ascii").splitlines()
    result = {}
    for line in lines:
        sha, _, name = line.partition("  ")
        if name not in required or name in result or not re.fullmatch(r"[a-f0-9]{64}", sha):
            raise ValueError(f"Invalid checksum entry in {filename}")
        result[name] = sha
    if set(result) != required:
        raise ValueError(f"Incomplete checksums in {filename}")
    return result


def read_backup(path, original):
    check_type(path)
    with ZipFile(path) as archive:
        if archive.namelist() != list(DOCS):
            raise ValueError("Unexpected backup contents")
        data = {name: archive.read(name) for name in DOCS}
    if any(hashlib.sha256(data[n]).hexdigest() != original[n] for n in DOCS):
        raise ValueError("Original manual backup failed verification")
    return data


def save_backup(path, data, original):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        with ZipFile(tmp, "w") as archive:
            for name in DOCS:
                archive.writestr(name, data[name])
        read_backup(tmp, original)
        if os.name == "nt":
            tmp.rename(path)  # Windows refuses to overwrite an existing backup.
        else:
            os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def replace(path, data, previous):
    # Files staged in the help directory inherit its ACL on Windows.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        tmp.write_bytes(data)
        if digest(tmp) != hashlib.sha256(data).hexdigest() or digest(path) != previous:
            raise ValueError(f"File changed during update: {path.name}")
        if os.name != "nt":
            tmp.chmod(path.lstat().st_mode & 0o666)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def update(dest, action, backup_dir=None):
    if action not in ("Apply", "Rollback"):
        raise ValueError("Invalid action")
    backup = (backup_dir or dest) / BACKUP
    for folder in (SOURCE / "help", dest, backup.parent):
        check_type(folder, directory=True)
    if (SOURCE / "help").samefile(dest):
        raise ValueError("Extract the update outside the help directory")
    required = {"README.txt", "Update-Manual.ps1", "update_manual.py", "BASE-SHA256SUMS"}
    sums = manifest("SHA256SUMS", required | {f"help/{n}" for n in DOCS})
    for name, sha in sums.items():
        if digest(SOURCE / name) != sha:
            raise ValueError(f"Package checksum mismatch: {name}")
    original = manifest("BASE-SHA256SUMS", set(DOCS) | MEDIA)
    updated = {n: sums[f"help/{n}"] for n in DOCS}
    current = {n: digest(dest / n) for n in original}
    for n in current:
        if current[n] != original[n] and current[n] != updated.get(n):
            raise ValueError(f"Unrecognized installed file: {n}. No files overwritten.")
    before = {n: (dest / n).read_bytes() for n in DOCS}
    if os.path.lexists(backup):
        old = read_backup(backup, original)
    elif current != original:
        raise ValueError("Original manual backup is missing. Cannot safely proceed.")
    elif action == "Rollback":
        return
    else:
        save_backup(backup, before, original)
        old = read_backup(backup, original)
    if action == "Apply":
        data = {n: (SOURCE / "help" / n).read_bytes() for n in DOCS}
        goal = updated
    else:
        data, goal = old, original

    if any(hashlib.sha256(data[n]).hexdigest() != goal[n] for n in DOCS):
        raise ValueError("Source changed during update")
    changed = []
    try:
        for name in DOCS:
            if current[name] != goal[name]:
                replace(dest / name, data[name], current[name])
                changed.append(name)
        if any(digest(dest / n) != goal[n] for n in DOCS):
            raise ValueError("Final verification failed")
    except Exception:
        for name in reversed(changed):
            replace(dest / name, before[name], goal[name])
        raise
    if action == "Rollback":
        backup.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("action", choices=("Apply", "Rollback"))
    parser.add_argument("--backup-dir", type=Path)
    args = parser.parse_args()
    try:
        update(args.destination, args.action, args.backup_dir)
    except (OSError, ValueError, BadZipFile) as exc:
        parser.exit(1, f"Manual update failed: {exc}\n")
    print(f"Manual {args.action} verified. Videos unchanged.")
