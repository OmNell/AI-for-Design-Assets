"""只接受主动提交的同名替换。原件已被外部覆盖时，保留原身份与缺失证据。"""
from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import InspectionFinding, PostopPlan
from app.errors import AppError
from app.services.nas import NasFs, NasNotFound, safe_join
from app.services.upload.fingerprint import fingerprint

EXTERNAL = "external_replacement"


def unavailable(data: dict) -> set[int]:
    """只保留证据的旧版本不再对应现存的历史文件。"""
    return {row["file_id"] for row in data["history"] if row["reason"] == EXTERNAL and row["expected_missing"]}


def retained(plan: PostopPlan) -> dict:
    """旧根中的覆盖件仍在原位。巡检与后续删除清单须按已核准的新身份处理这份副本。"""
    claims = {claim["file_id"]: claim for claim in plan.progress.get("external_replacements", [])}
    if not claims:
        return plan.baseline
    data = plan.baseline
    active = {row["rel_path"].casefold(): row for row in plan.manifest["files"] if row["status"] == "active"}
    rows = []
    for entry in data["files"]:
        if claim := claims.get(entry["id"]):
            new = active[claim["rel_path"].casefold()]
            entry = {**entry, "id": new["id"], "fingerprint": new["fingerprint"], "size": new["size"]}
        rows.append(entry)
    return {**data, "files": rows}


def observations(session: Session, project_id: int) -> dict[int, dict]:
    """只采用最近一次系统巡检的完整指纹。单次访问警告不能代替巡检。"""
    rows = session.scalars(select(InspectionFinding).where(
        InspectionFinding.project_id == project_id, InspectionFinding.file_id.is_not(None),
        InspectionFinding.run_id.is_not(None), InspectionFinding.kind == "modified",
        InspectionFinding.resolved_at.is_(None)).order_by(InspectionFinding.id.desc()))
    result = {}
    for row in rows:
        if row.file_id in result:
            continue
        try:
            detail = json.loads(row.detail)
        except ValueError:
            continue
        if isinstance(detail, dict) and detail.get("observed_sha256"):
            result[row.file_id] = {"finding_id": row.id, "path": row.path, "size": detail.get("size"),
                "fingerprint": detail["observed_sha256"], "original": detail.get("registered_sha256")}
    return result


def freeze(fs: NasFs, root: str, content: dict, observed: dict[int, dict]) -> list[dict]:
    """使用提交人的会话确认旧文件，避免直到终审后才发现无法保留旧版。"""
    operation = content["operation"]
    data = operation["before"]
    uploads = {row["rel_path"].casefold(): row for row in content["files"]}
    # 选择另一文件名的主图也要保留旧版，此时不能只按新文件名检查。
    targets = {row.get("existing_product_id") for row in operation["params"].get("products", [])}
    replaced_images = {row["file_id"] for row in data["products"] if row["id"] in targets}
    accepted = []
    for old in data["files"]:
        if old["status"] != "active":
            continue
        upload = uploads.get(old["rel_path"].casefold())
        replacing = upload is not None and upload["conflict_choice"] == "replace"
        if not replacing and old["id"] not in observed and old["id"] not in replaced_images:
            continue
        relative = operation["physical_paths"].get(str(old["id"])) or old["rel_path"]
        path = safe_join(data["project"]["current_path"], relative)
        absolute = safe_join(root, path)
        try:
            info = fs.stat(absolute)
            actual = fingerprint(fs, absolute, info.size) if not info.is_dir else None
            stable = fs.stat(absolute) == info
        except NasNotFound:
            raise AppError("formal_file_missing", "正式原件不存在，请先巡检并核对实际位置", 409) from None
        if stable and (info.size, actual) == (old["size"], old["fingerprint"]):
            continue
        proof = observed.get(old["id"])
        if (not stable or not proof or not replacing or not actual
                or proof["path"] != path or proof["original"] != old["fingerprint"]
                or (info.size, actual) != (proof["size"], proof["fingerprint"])
                or (info.size, actual) != (upload["size"], upload["fingerprint"])):
            raise AppError("formal_drift_unverified",
                f"正式文件「{old['rel_path']}」已变化。请先巡检，再将被覆盖的文件一起同名上传并选择替换，或先恢复原件。",
                409, {"file_id": old["id"], "rel_path": old["rel_path"]})
        accepted.append({**proof, "file_id": old["id"], "upload_id": upload["id"], "rel_path": old["rel_path"]})
    return accepted


def verify(fs: NasFs, root: str, accepted: list[dict]) -> None:
    for proof in accepted:
        path = safe_join(root, proof["path"])
        try:
            info = fs.stat(path)
            if (not info.is_dir and info.size == proof["size"]
                    and fingerprint(fs, path, info.size) == proof["fingerprint"] and fs.stat(path) == info):
                continue
        except NasNotFound:
            pass
        raise AppError("formal_drift_changed", "待确认的 NAS 文件在送审后再次变化，请核对冻结版本", 409)
