"""分片只在确认未写时允许修复重试，缩略图核验覆盖原始文件全部字节。"""
from __future__ import annotations

import hashlib
from io import BufferedReader, BytesIO
from pathlib import Path
import stat
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image
from smbprotocol.exceptions import SMBOSError
from smbprotocol.open import CreateOptions

from app.services.jobs import JobFailure
from app.services.nas import (
    Access, LocalFs, NasNotFound, NasOffsetMismatch, NasPermissionDenied, NasSessionExpired,
    NasStat, NasUnavailable, Region, SmbFs,
)
from app.services.nas import smb
from app.services.thumbs import ThumbService
from app.services.thumbs.images import DigestReader

PATH = "工作台临时区/批次/项目/资料/原稿.bin"


def test_advance_stat_and_same_size_replacement(tmp_path: Path):
    fs = LocalFs(tmp_path, {Region.TEMP: Access.WRITE})
    target = tmp_path / PATH
    target.parent.mkdir(parents=True)
    assert fs.stat_optional(PATH) is None
    before, first = fs.append_chunk(PATH, 0, b"AB")
    assert before is None and first.version and first.size == 2
    with pytest.raises(NasOffsetMismatch):
        fs.append_chunk(PATH, 1, b"BC")
    assert target.read_bytes() == b"AB" and not fs._streams
    other = tmp_path / "other"
    other.write_bytes(b"XY")
    other.replace(target)
    before, after = fs.append_chunk(PATH, 2, bytearray(b"CD"))
    assert before.version != first.version and after.size == 4
    assert target.read_bytes() == b"XYCD" and not fs._streams
    fs.permissions[Region.TEMP] = Access.READ
    with pytest.raises(NasPermissionDenied):
        fs.append_chunk(PATH, 4, b"ZZ")
    assert target.read_bytes() == b"XYCD"
    fs.close()


@pytest.fixture
def signed(monkeypatch):
    conn = SimpleNamespace(transport=SimpleNamespace(connected=True), disconnect=Mock())
    tree = SimpleNamespace(session=SimpleNamespace(connection=conn))
    login = Mock(return_value=tree)
    client = Mock()
    monkeypatch.setattr(smb, "direct_session", login)
    monkeypatch.setattr(smb, "smbclient", client)
    fs = SmbFs("host", "share", "one", "fake")
    client.lstat.return_value = SimpleNamespace(st_size=2, st_mode=stat.S_IFREG, st_dev=7,
        st_ino=3, st_mtime=1, st_mtime_ns=500, st_chgtime_ns=600, st_ctime_ns=700)
    handle = client.open_file.return_value
    handle.raw.fd.file_attributes = 0
    handle.raw.fd.file_id = bytes(range(16))
    handle.raw.closed = False
    handle.tell.return_value = 2

    def respond(transaction):
        assert transaction.raw is handle.raw and not handle.close.called
        assert len(transaction._actions) == 4
        assert all(q["file_id"].get_value() == handle.raw.fd.file_id for q, _ in transaction._actions)
        assert handle.flush.called
        info = client.lstat.return_value
        basic = smb.FileBasicInformation()
        basic["last_write_time"] = smb.DateTimeField.EPOCH_FILETIME + info.st_mtime_ns // 100
        basic["change_time"] = smb.DateTimeField.EPOCH_FILETIME + getattr(info, "st_chgtime_ns", 0) // 100
        basic["creation_time"] = smb.DateTimeField.EPOCH_FILETIME + info.st_ctime_ns // 100
        volume, identity, standard = smb.FileFsVolumeInformation(), smb.FileInternalInformation(), smb.FileStandardInformation()
        volume["volume_serial_number"] = info.st_dev
        identity["index_number"] = info.st_ino
        standard["end_of_file"] = info.st_size
        transaction.results = basic, volume, identity, standard
    monkeypatch.setattr(smb.SMBFileTransaction, "commit", respond)

    def write(data):
        client.lstat.return_value.st_size += len(data)
        client.lstat.return_value.st_mtime_ns += 100
        return len(data)
    handle.write.side_effect = write
    yield fs, client, handle
    assert login.call_count == 1
    fs.close()


def test_smb_append_fresh_checks_each_time_with_no_extra_stat(signed):
    fs, client, handle = signed
    before, after = fs.append_chunk(PATH, 2, b"cd")
    assert before.version and after.version and before.version != after.version
    assert before.size == 2 and after.size == 4
    assert client.lstat.call_count == 10 and client.stat.call_count == 0
    assert handle.close.call_count == 1 and not fs._streams
    options = client.open_file.call_args.kwargs
    assert options["require_signing"] and options["connection_cache"] is fs._cache
    assert options["desired_access"] & smb.FilePipePrinterAccessMask.FILE_READ_ATTRIBUTES
    assert options["create_options"] & CreateOptions.FILE_OPEN_REPARSE_POINT
    client.lstat.return_value.st_file_attributes = 0x400
    with pytest.raises(NasPermissionDenied):
        fs.append_chunk(PATH, 4, b"ef")
    assert client.open_file.call_count == 1
    client.lstat.side_effect = PermissionError()
    with pytest.raises(NasPermissionDenied):
        fs.stat_optional(PATH)
    client.lstat.side_effect = FileNotFoundError()
    with pytest.raises(NasNotFound):
        fs.append_chunk(PATH, 0, b"ef")
    assert client.open_file.call_count == 1
    with pytest.raises(NasPermissionDenied):
        fs.append_chunk("工作台临时区/../资料", 0, b"ef")


def test_missing_version_forces_fingerprint_recheck(signed):
    fs, client, _ = signed
    del client.lstat.return_value.st_chgtime_ns
    before, after = fs.append_chunk(PATH, 2, b"c")
    assert before.version is None and after.version is None


@pytest.mark.parametrize("field", ["st_mtime_ns", "st_chgtime_ns", "st_ino"])
def test_smb_change_after_first_close_invalidates_version(signed, field):
    fs, client, handle = signed
    info = client.lstat.return_value
    client.lstat.side_effect = [info] * 4 + [FileNotFoundError()] + [info] * 5
    info.st_size = 0
    handle.tell.return_value = 0
    handle.close.side_effect = lambda: setattr(info, field, getattr(info, field) + 100)
    before, after = fs.append_chunk(PATH, 0, b"AB")
    assert before is None and after.size == 2 and after.version is None
    assert handle.write.call_count == handle.close.call_count == 1 and not fs._streams


def test_smb_handle_stat_connection_failure_does_not_replay(signed, monkeypatch):
    fs, client, handle = signed
    monkeypatch.setattr(smb.SMBFileTransaction, "commit", Mock(side_effect=ConnectionResetError()))
    with pytest.raises(NasSessionExpired):
        fs.append_chunk(PATH, 2, b"cd")
    assert client.open_file.call_count == handle.write.call_count == handle.close.call_count == 1
    assert not fs._streams


@pytest.mark.parametrize("status", [smb.NtStatus.STATUS_NOT_SUPPORTED, smb.NtStatus.STATUS_ACCESS_DENIED])
def test_smb_handle_query_falls_back_only_for_unsupported_info(signed, monkeypatch, status):
    fs, client, handle = signed
    monkeypatch.setattr(smb.SMBFileTransaction, "commit", Mock(side_effect=SMBOSError(status, PATH)))
    if status == smb.NtStatus.STATUS_ACCESS_DENIED:
        with pytest.raises(NasPermissionDenied):
            fs.append_chunk(PATH, 2, b"cd")
    else:
        before, after = fs.append_chunk(PATH, 2, b"cd")
        assert before.version and not after.version
    assert client.open_file.call_count == handle.write.call_count == handle.close.call_count == 1
    assert not fs._streams


@pytest.mark.parametrize("cause,expected", [
    ("changed_offset", NasOffsetMismatch), ("reparse_on_open", NasPermissionDenied),
    ("post_size", NasUnavailable), ("short_write", NasUnavailable), ("disconnect", NasSessionExpired),
])
def test_append_faults_close_handle_and_never_retry(signed, cause, expected):
    fs, client, handle = signed
    if cause == "changed_offset":
        handle.tell.return_value = 3
    if cause == "reparse_on_open":
        handle.raw.fd.file_attributes = 0x400
    if cause in ("post_size", "short_write"):
        handle.write.side_effect = None
        handle.write.return_value = 1 if cause == "short_write" else 2
    if cause == "disconnect":
        handle.write.side_effect = ConnectionResetError()
    with pytest.raises(expected) as caught:
        fs.append_chunk(PATH, 2, b"ab")
    assert type(caught.value) is expected
    assert handle.write.call_count == (0 if cause in ("changed_offset", "reparse_on_open") else 1)
    assert handle.close.call_count == 1 and not fs._streams and client.open_file.call_count == 1


def test_random_access_decoder_rechecks_full_file():
    data = b"123456789" * 1000
    reader = DigestReader(BytesIO(data))
    with BufferedReader(reader, 64) as buf:
        assert buf.read(64) == data[:64]
        buf.seek(1024)
        assert buf.read(32) == data[1024:1056]
        buf.seek(0)
        assert reader.finish() == hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("image_type", ("JPEG", "PNG"))
def test_thumbnail_hashes_full_stream_once_including_trailer(tmp_path, image_type):
    source = BytesIO()
    with Image.new("RGB", (2048, 1024), "blue") as image:
        image.save(source, image_type)
    # 尾部在解码器通常停止的位置之后，且超过读缓冲区。
    data = source.getvalue() + bytes(300_000)
    total = 0

    class Reader(BytesIO):
        def read(self, size=-1):
            nonlocal total
            value = super().read(size)
            total += len(value)
            return value

    fs = Mock(open_read=Mock(side_effect=lambda path: Reader(data)),
              stat=Mock(return_value=NasStat(len(data), False, 1, (1, 2, 3, 4))))
    stage = tmp_path / "stage"
    ThumbService._render(fs, PATH, hashlib.sha256(data).hexdigest(), stage)
    assert fs.open_read.call_count == 1 and total == len(data)
    assert fs.stat.call_count == 2
    assert {p.name for p in stage.iterdir()} == {"300.jpg", "1024.jpg", "1600.jpg"}
    with pytest.raises(JobFailure, match="完整指纹不一致"):
        ThumbService._render(fs, PATH, hashlib.sha256(data[:-1]).hexdigest(), stage)
