from sqlalchemy import select

from app.db.models import Batch, Job
from test_thumbnails_jobs import client, jpeg


def test_active_jobs_are_reused_and_only_failures_need_retry_references(client):
    photo = jpeg()
    files = {"单品/原图.jpg": photo, "套装/损坏.jpg": b"broken", "资料/样本.jpg": photo}
    manifest = [{"rel_path": k, "size": len(v), "mtime": 1} for k, v in files.items()]
    batch = client.post("/api/batches", json={"folder_name": "P-企业-项目", "won": True,
                                             "acks": ["P08"], "files": manifest}).raise_for_status().json()
    headers = {"X-Upload-Token": batch["upload_token"]}
    for row in batch["files"]:
        base = f'/api/batches/{batch["id"]}/files/{row["id"]}'
        client.put(base+"/chunks/0", content=files[row["rel_path"]], headers=headers).raise_for_status()
        client.post(base+"/complete?compact=true", headers=headers).raise_for_status()
        if row["rel_path"] == "单品/原图.jpg":
            # 仍占用上传席位，重复完成不能重复派发或变更已确认偏移。
            client.post(base+"/complete?compact=true", headers=headers).raise_for_status()
            with client.app.state.database.session() as session:
                assert not session.get(Batch, batch["id"]).payload.get("thumb_jobs")
                assert len(list(session.scalars(select(Job).where(Job.kind == "thumb")))) == 1
    assert client.app.state.jobs.wait_idle()
    with client.app.state.database.session() as session:
        tasks = list(session.scalars(select(Job).where(Job.kind == "thumb")))
        assert len(tasks) == 2
        bad = next(t for t in tasks if t.status == "failed")
        assert session.get(Batch, batch["id"]).payload["thumb_jobs"] == {str(bad.payload["batch_file_id"]): bad.id}
