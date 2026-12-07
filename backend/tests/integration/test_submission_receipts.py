"""受理与核验分开；重放、退出和重启都能查到这次送审的去向。"""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from sqlalchemy import func, select

from app.db.models import Batch, Job, Oplog, ReviewSnapshot, Setting
from app.services import review
from app.services.features import KEY
from test_ai_pipeline import client, login
from test_review import confirm_fields, ready


def checked_batch(client):
    base = ready(client, ["单品/甲.jpg"])
    product = client.get(base + "/products").json()["products"][0]
    confirm_fields(client, base, product)
    return base


def slow_fingerprint(monkeypatch):
    entered, proceed = Event(), Event()
    calls = []
    actual = review.fingerprint

    def verify(*args):
        calls.append(1)
        entered.set()
        assert proceed.wait(10)
        return actual(*args)

    monkeypatch.setattr(review, "fingerprint", verify)
    return entered, proceed, calls


def test_four_arrivals_share_one_verification_after_refresh(client, monkeypatch):
    base = checked_batch(client)
    path = base + "/submission"
    assert client.get(path).json() is None
    entered, proceed, calls = slow_fingerprint(monkeypatch)
    body = {"note": "已核对"}
    try:
        first = client.post(path, json=body, headers={"Idempotency-Key": "click-1"})
        assert first.status_code == 202
        receipt = first.json()
        assert entered.wait(5)
        with ThreadPoolExecutor(max_workers=3) as executor:
            repeated = list(executor.map(lambda i: client.post(path, json=body,
                headers={"Idempotency-Key": f"click-{i}"}), (1, 2, 3)))
        assert all(r.status_code == 202 and r.json()["id"] == receipt["id"] for r in repeated)
        refresh = client.get(path).json()
        assert (refresh["status"], refresh["requests"], refresh["files_total"]) == ("running", 4, 1)
        assert client.get(base + "/products").json()["batch"]["status"] == "待核对"
        conflict = client.post(path, json={"note": "其他备注"}, headers={"Idempotency-Key": "click-1"})
        assert conflict.status_code == 409 and conflict.json()["code"] == "submission_key_conflict"
    finally:
        proceed.set()
    assert client.app.state.jobs.wait_idle()
    assert len(calls) == 1
    done = client.get(path).json()
    assert (done["status"], done["files_checked"]) == ("succeeded", 1)
    replay = client.post(path, json=body, headers={"Idempotency-Key": "click-3"})
    assert replay.status_code == 200
    assert replay.json()["id"] == receipt["id"] and replay.json()["requests"] == 5
    late = client.post(path, json=body, headers={"Idempotency-Key": "late-click"})
    assert late.status_code == 200 and late.json()["requests"] == 6 and late.json()["id"] == receipt["id"]
    with client.app.state.database.session() as session:
        assert session.scalar(select(Batch.status)) == "待初审"
        assert session.scalar(select(func.count()).select_from(ReviewSnapshot)) == 1
        entries = list(session.scalars(select(Oplog).where(Oplog.action.in_(
            ["受理送审请求", "合并重复送审请求", "提交审核"]))))
        assert len(entries) == 7
        assert all(row.after["receipt_id"] == receipt["id"] for row in entries)


def test_interrupted_session_is_visible_and_retry_gets_new_receipt(client, monkeypatch):
    base = checked_batch(client)
    path = base + "/submission"
    entered, proceed, _ = slow_fingerprint(monkeypatch)
    first = client.post(path, json={}, headers={"Idempotency-Key": "old"}).json()
    try:
        assert entered.wait(5)
        assert client.post("/api/auth/logout").status_code == 200
        login(client, "two")
        assert client.get(path).status_code == 403
    finally:
        proceed.set()
    assert client.app.state.jobs.wait_idle()
    login(client)
    failed = client.get(path).json()
    assert failed["status"] == "interrupted" and "登录" in failed["message"]
    assert client.get(base + "/products").json()["batch"]["status"] == "待核对"
    previous = client.post(path, json={}, headers={"Idempotency-Key": "old"}).json()
    assert previous["status"] == "interrupted" and previous["id"] == first["id"]
    again = client.post(path, json={}, headers={"Idempotency-Key": "retry"}).json()
    assert again["id"] != first["id"]
    assert client.app.state.jobs.wait_idle()
    assert client.get(path).json()["status"] == "succeeded"
    with client.app.state.database.session() as session:
        interrupted = session.scalar(select(Oplog).where(Oplog.action == "送审已中断"))
        assert interrupted.after["receipt_id"] == first["id"]
        assert session.scalar(select(func.count()).select_from(ReviewSnapshot)) == 1


def test_startup_recovery_preserves_committed_receipt_and_interrupts_incomplete_one(client):
    base = checked_batch(client)
    path = base + "/submission"
    first = client.post(path, json={}).json()
    assert client.app.state.jobs.wait_idle()
    jobs = client.app.state.jobs
    with client.app.state.auth.lock:
        with client.app.state.database.session() as session:
            done = session.get(Job, first["id"])
            done.status = "running"  # 崩溃于提交业务事务和队列收尾之间。
            stuck = Job(kind=done.kind, payload={**done.payload, "committed": False}, status="running",
                        run_as_user_id=done.run_as_user_id, run_as_session_id=done.run_as_session_id)
            session.add(stuck)
            session.flush()
            stuck_id = stuck.id
        jobs.recover()
    with client.app.state.database.session() as session:
        assert session.get(Job, first["id"]).status == "done"
        broken = session.get(Job, stuck_id)
        assert broken.status == "failed" and broken.payload["error_code"] == "submission_interrupted"
        assert session.scalar(select(func.count()).select_from(ReviewSnapshot)) == 1


def test_paused_feature_blocks_pending_submission_and_logs_refusal(client, monkeypatch):
    base = checked_batch(client)
    path = base + "/submission"
    entered, proceed, _ = slow_fingerprint(monkeypatch)
    first = client.post(path, json={}).json()
    try:
        assert entered.wait(5)
        with client.app.state.database.session() as session:
            session.add(Setting(key=KEY, value={"revision": 1, "flags": {"review.submit": False}}))
    finally:
        proceed.set()
    assert client.app.state.jobs.wait_idle()
    latest = client.get(path)
    assert latest.headers["cache-control"] == "no-store"
    assert latest.json()["status"] == "failed" and latest.json()["id"] == first["id"]
    code = latest.json()["error_code"]
    rejected = client.post(path, json={})
    assert rejected.status_code >= 400 and rejected.json()["code"] == code
    with client.app.state.database.session() as session:
        assert session.scalar(select(Batch.status)) == "待核对"
        assert session.scalar(select(ReviewSnapshot)) is None
        failed = session.scalar(select(Oplog).where(Oplog.action == "送审核验失败"))
        refused = session.scalar(select(Oplog).where(Oplog.action == "送审请求未受理"))
        assert failed.after["receipt_id"] == first["id"] and refused.after["code"] == code


def test_authentication_and_invalid_requests_have_one_refusal_each(client):
    base = checked_batch(client)
    path = base + "/submission"
    assert client.post(path, json={"note": ["不是文字"]}).status_code == 422
    assert client.post(base + "/submit", content=b"{", headers={"Content-Type": "application/json"}).status_code == 422
    assert client.post("/api/auth/logout").status_code == 200
    assert client.post(base + "/operation/submit", json={"params": {}}).status_code == 401
    with client.app.state.database.session() as session:
        refusals = list(session.scalars(select(Oplog).where(Oplog.action == "送审请求未受理").order_by(Oplog.id)))
        assert len(refusals) == 3
        assert all(row.object_id == base.rsplit("/", 1)[-1] for row in refusals)
        assert [row.after["code"] for row in refusals] == ["validation_error", "validation_error", "login_required"]
        assert refusals[0].user_id is not None and refusals[-1].user_id is None
        assert session.scalar(select(Job.id).where(Job.kind == "review_submit")) is None
