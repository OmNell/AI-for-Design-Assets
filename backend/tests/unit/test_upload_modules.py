import hashlib
from pathlib import Path
import pytest

from app.schemas.upload import ManifestEntry
from app.services.preflight import check, ignored
from app.services.project_folder import ProjectFolder, folder_code, parse_folder
from app.services.nas import LocalFs, Region, Access
from app.services.upload.fingerprint import fingerprint
from app.config import DevUser, Settings
from app.db.database import Database
from app.db.models import Batch, Oplog
from app.schemas.upload import CreateBatchRequest, PrefixProof, ResumeRequest
from app.services.auth.service import AuthService
from app.services.nas import NasSessionExpired
from app.services.nas.factory import create_session_pool
from app.services.upload.service import UploadService
from sqlalchemy import select


@pytest.mark.parametrize("folder,code,company,project", [
    ("P2026-0012-青禾食品-礼盒-春季", "P2026-0012", "青禾食品", "礼盒-春季"),
    ("P-001-企业-礼盒", "P-001", "企业", "礼盒"),
    ("A-12-34-分部-礼盒", "A-12-34", "分部", "礼盒"),
    ("H-123-礼盒-春季", "H", "123", "礼盒-春季"),
    ("H2025-0001-123-礼盒-春季", "H2025-0001", "123", "礼盒-春季"),
    ("P2026-0012_企业-分部_礼盒-春季", "P2026-0012", "企业-分部", "礼盒-春季"),
])
def test_project_folder_round_trip(folder, code, company, project):
    parsed = parse_folder(folder)
    assert parsed == ProjectFolder(code, company, project)
    assert folder_code(folder) == code and parsed.name(existing=folder) == folder
    assert not any(issue.rule_code == "P01" for issue in check(folder, []))


@pytest.mark.parametrize("folder", [
    "P2026-0012-企业", "H2025-0001-企业", "-企业-项目", "P001--项目", "P001- -项目",
    "P001-企业-", "P001_企业-项目", "P001-企业_项目", "P001_企业_项目_多段", "P001—企业—项目",
])
def test_project_folder_rejects_missing_or_mixed_fields(folder):
    assert parse_folder(folder) is None
    assert any(issue.rule_code == "P01" and issue.level == "block" for issue in check(folder, []))


@pytest.mark.parametrize('folder,path,code', [
    ('not_three', '单品/a.png', 'P01'), ('P_企业_项目', 'a:b', 'P03'),
    ('P_企业_项目', 'a'*200, 'P04'), ('P_企业_项目', '资料/单品档案', 'P05'),
    ('P_企业_项目', '单品/a.gif', 'P06'), ('P_企业_项目', '资料/a', 'P07'),
    ('P_企业_项目', '单品/a.png', 'P08'), ('P_企业_项目 名', '单品/a.png', 'P09'),
    ('P2026-0012-企业-项目-春 季', '单品/a.png', 'P09'),
])
def test_server_preflight_rechecks(folder: str, path: str, code: str) -> None:
    assert code in [issue.rule_code for issue in check(folder, [ManifestEntry(rel_path=path)])]


def test_ignored_and_unsafe_manifests() -> None:
    assert ignored(ManifestEntry(rel_path='单品/Thumbs.db'))
    assert not ignored(ManifestEntry(rel_path='Thumbs.db', is_dir=True))
    assert not any(i.rule_code == 'P06' for i in check('P_企业_项目', [ManifestEntry(rel_path='单品/desktop.ini')]))
    assert any(i.rule_code == 'manifest' for i in check('P_企业_项目', [ManifestEntry(rel_path='a'), ManifestEntry(rel_path='a/b')]))


def test_fingerprints_full_cached_and_2gb_sparse(tmp_path: Path) -> None:
    fs = LocalFs(tmp_path, {Region.TEMP: Access.WRITE})
    path = '工作台临时区/data'
    data = b'a' * (5 * 1024 * 1024) + b'z' * (4 * 1024 * 1024)
    with fs.open_write(path) as stream:
        stream.write(data)
    digest = hashlib.sha256(data)
    assert fingerprint(fs, path, len(data)) == digest.hexdigest()
    assert fingerprint(fs, path, len(data), digest) == digest.hexdigest()
    size = 2 * 1024**3
    with fs.open_write(path) as stream:
        stream.truncate(size)
    expected = hashlib.sha256()
    block = bytes(1024 * 1024)
    for _ in range(2048):
        expected.update(block)
    assert fingerprint(fs, path, size) == expected.hexdigest()
    # 只修改中间内容：原首尾取样算法无法区分。
    with (tmp_path / path).open("r+b") as stream:
        stream.seek(size // 2)
        stream.write(b"X")
    assert fingerprint(fs, path, size) != expected.hexdigest()
    fs.close()


def test_idle_upload_releases_own_session_and_resumes_durably(database: Database, settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [0.0]
    monkeypatch.setattr('app.services.upload.service.time.monotonic', lambda: clock[0])
    settings.paths.dev_nas_dir = tmp_path / 'nas'
    settings.dev_users = [DevUser(username='one', password='fake', permissions={'temp': 'write'})]
    with create_session_pool(settings) as pool:
        auth = AuthService(database, pool, settings)
        upload = UploadService(auth)
        auth.on_close = upload.session_closed
        try:
            _, token, _ = auth.login('one', 'fake', '本机')
            login = auth.context(token, '本机')
            body = CreateBatchRequest(folder_name='P_企业_项目', won=True, acks=['P07', 'P08'], files=[ManifestEntry(rel_path='单品/主图.jpg', size=1)])
            batch = upload.create(body, login, '本机')
            upload.chunk(batch.id, batch.files[0].id, 0, b'X', login, '本机')
            auth.logout(token, '本机')
            clock[0] = 61
            upload.expire_idle()
            with pytest.raises(NasSessionExpired):
                pool.get(login.session_id)
            with database.session() as session:
                assert session.get(Batch, batch.id).status == '上传中断'
                assert '上传中断' in list(session.scalars(select(Oplog.action)))
            _, token, _ = auth.login('one', 'fake', '本机')
            login = auth.context(token, '本机')
            request = ResumeRequest(folder_name=body.folder_name, files=body.files, acks=body.acks,
                                    prefixes={'单品/主图.jpg': PrefixProof(length=1, sha256=hashlib.sha256(b'X').hexdigest())})
            resumed = upload.resume(batch.id, request, login, '本机')
            assert resumed.files[0].bytes_received == 1
            assert upload.complete(batch.id, batch.files[0].id, login, '本机').status == '已暂存'
        finally:
            upload.shutdown()
