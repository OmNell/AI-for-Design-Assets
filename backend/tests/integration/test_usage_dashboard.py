import csv
from io import StringIO

from app.db.models import Setting
from test_auth_roles import client, login

BOARD = "/api/usage/dashboard"
ACTIVITY = "/api/usage/activity"


def test_reports_actual_accounts_and_export_access(client):
    assert client.get(BOARD).status_code == 401
    assert client.post(ACTIVITY).status_code == 401
    login(client)
    assert client.get(BOARD).json()["days"][-1]["active"] == 0
    for _ in range(2):
        assert client.post(ACTIVITY).status_code == 204
    report = client.get(BOARD)
    assert report.headers["cache-control"] == "no-store"
    rows = report.json()["days"]
    assert len(rows) == 7 and rows[-1]["active"] == 1 and rows[-1]["files"] == 0
    assert rows[0]["status"] == "unavailable" and rows[0]["searches"] is None
    assert "username" not in report.text and "member-demo" not in report.text
    assert client.get(BOARD + "/export").status_code == 403
    login(client, "admin-demo")
    assert client.post(ACTIVITY).status_code == 204
    assert client.get(BOARD).json()["days"][-1]["active"] == 2
    client.app.state.auth.config.usage.excluded_usernames = ["member-demo"]
    download = client.get(BOARD + "/export", params={"days": 30})
    assert download.status_code == 200
    rows = list(csv.DictReader(StringIO(download.content.decode("utf-8-sig"))))
    assert len(rows) == 30 and rows[-1]["使用人数"] == "1" and rows[0]["使用人数"] == ""
    assert client.get(BOARD, params={"days": 15}).status_code == 422
    assert client.get(BOARD, params={"date": "2100-01-01"}).status_code == 422


def test_paused_dashboard_hides_read_and_export_while_measurement_continues(client):
    login(client, "admin-demo")
    with client.app.state.database.session() as session:
        session.add(Setting(key="feature_flags", value={"revision": 1, "flags": {"ops.usage_dashboard": False}}))
    for path in (BOARD, BOARD + "/export"):
        assert client.get(path).json()["code"] == "feature_disabled"
    assert client.get("/api/features").json()["ops.usage_dashboard"] == "ops.usage_dashboard"
    assert client.post(ACTIVITY).status_code == 204
