"""独立进程测量 SMB 方法调用或主图上传至全部缓存就绪。仅使用模拟存储。"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import random
import stat
import statistics
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
import psutil

from benchmark_upload import MIB, sample, transfer, verify


@contextmanager
def meter(metrics):
    samples = []
    stop = threading.Event()
    monitor = threading.Thread(target=sample, args=(psutil.Process(), stop, samples))
    monitor.start()
    start, cpu = time.perf_counter(), time.process_time()
    try:
        yield
    finally:
        elapsed, cpu = time.perf_counter() - start, time.process_time() - cpu
        stop.set()
        monitor.join()
        pct, rss = zip(*samples)
        metrics.update(cpu_s=round(cpu, 4), wall_s=round(elapsed, 4), cpu_pct=round(100*cpu/elapsed, 2),
                       cpu_peak=round(max(pct), 2), mean_rss=round(statistics.mean(rss), 2),
                       peak_rss=round(max(rss), 2), mib_s=round(metrics["mib"]/elapsed, 2),
                       cpu_s_gib=round(cpu*1024/metrics["mib"], 2))


def smb_io(legacy: bool, delay: float) -> dict:
    from app.services.nas import smb

    metrics = {"mib": 1024, "delay_ms": delay}
    counts = Counter()
    sink, source = hashlib.sha256(), hashlib.sha256()
    chunk = bytes(8*MIB)
    path = "工作台临时区/批次/项目/资料/原稿.bin"
    length = 0
    simulated = 0.0

    def count(method):
        nonlocal simulated
        counts[method] += 1
        if delay:
            start = time.perf_counter()
            time.sleep(delay / 1000)
            simulated += time.perf_counter() - start

    def info(name, **options):
        assert options["require_signing"]
        folder = not name.endswith(".bin")
        if not folder and length == 0:
            raise FileNotFoundError()
        return SimpleNamespace(st_size=length, st_mode=stat.S_IFDIR if folder else stat.S_IFREG,
                               st_dev=7, st_ino=88, st_file_attributes=0, st_mtime=1.0,
                               st_mtime_ns=1+length, st_chgtime_ns=1+length, st_ctime_ns=1)

    class Handle:
        raw = SimpleNamespace(fd=SimpleNamespace(file_attributes=0))

        def tell(self):
            return length

        def write(self, data):
            nonlocal length
            count("write")
            sink.update(data)
            length += len(data)
            return len(data)

        def flush(self):
            # 模拟同步写入，数据已进入接收端。
            pass

        def close(self):
            count("close")

    def written_stat(fs, stream):
        assert isinstance(stream, Handle)
        count("handle_query")
        return fs._status(info(path, require_signing=True))

    class FakeClient:
        def lstat(self, name, **kwargs):
            count("lstat")
            return info(name, **kwargs)

        def stat(self, name, **kwargs):
            count("stat")
            return info(name, **kwargs)

        def open_file(self, name, mode, **kwargs):
            assert mode == "ab" and kwargs["require_signing"]
            count("open_file")
            return Handle()

    conn = SimpleNamespace(transport=SimpleNamespace(connected=True), disconnect=lambda **kw: None)
    tree = SimpleNamespace(session=SimpleNamespace(connection=conn))
    with (patch.object(smb, "direct_session", return_value=tree), patch.object(smb, "smbclient", FakeClient()),
          patch.object(smb.SmbFs, "_written_stat", written_stat, create=True)):
        fs = smb.SmbFs("simulation", "share", "test", "fake")
        with meter(metrics):
            for i in range(128):
                offset = i * len(chunk)
                if legacy:
                    # v1.1.31 正常分片路径，父目录已在批次建立时创建。
                    assert (fs.stat(path).size if fs.exists(path) else 0) == offset
                    assert fs.exists(path.rsplit("/", 1)[0])
                    with fs.open_write(path, append=True) as handle:
                        assert handle.write(chunk) == len(chunk)
                else:
                    before, after = fs.append_chunk(path, offset, chunk)
                    assert (before.size if before else 0) == offset and after.size == offset + len(chunk)
                    assert after.version
                source.update(chunk)
            if legacy:
                assert fs.exists(path)
            assert fs.stat(path).size == length == 1024*MIB
            assert sink.digest() == source.digest()
        fs.close()
    return dict(metrics, **counts, simulated_wait_s=round(simulated, 4))


def images(case: str, root: Path, legacy: bool) -> dict:
    from fastapi.testclient import TestClient
    from sqlalchemy import event, select
    from app.config import DevUser, Settings, PathsConfig, UploadConfig
    from app.main import create_app
    from app.db.models import BatchFile, Job
    from app.services.nas.fs import NasStream
    from app.services.nas.local import LocalFs

    size, count = ((4096, 2160), 50) if case == "TC07" else ((1920, 1080), 100)
    # 统一每个目录的输入内容，固定种子，逐个上传，不把所有文件展开在内存中。
    noise = random.Random(23).randbytes(size[0]*size[1])
    with Image.frombytes("L", size, noise) as gray, gray.convert("RGB") as image, io.BytesIO() as output:
        image.save(output, "JPEG", quality=85)
        photo = output.getvalue()
    del noise
    files = {f"单品/原图{i:03}.jpg": len(photo) for i in range(count)}
    if case == "TC08":
        files.update({f"中间过程文件/设计稿{i:05}.bin": 4096 for i in range(250)})
    settings = Settings(mode="dev", paths=PathsConfig(data_dir=root/"data", dev_nas_dir=root/"nas"),
                        upload=UploadConfig(chunk_mb=8, parallel_files=3),
                        dev_users=[DevUser(username="one", password="fake", permissions={"temp": "write"})])
    assert settings.mode == "dev" and settings.ai_mode == "dev"
    app = create_app(settings, log_dir=root/"logs", config_file=root/"isolated.yaml")
    metrics = {"mib": sum(files.values())/MIB, "files": len(files)}
    with TestClient(app) as client:
        client.post("/api/auth/login", json={"username":"one","password":"fake"}).raise_for_status()
        stats = Counter()
        guard = threading.Lock()

        def bump(key, n=1):
            with guard:
                stats[key] += n

        def instrument(owner, method):
            original = getattr(owner, method)

            def measured(*args, **kwargs):
                result = original(*args, **kwargs)
                bump(method)
                if method == "read":
                    bump("read_bytes", len(result))
                return result
            setattr(owner, method, measured)

        for key in ("_path", "_stat", "_open_raw"):
            instrument(LocalFs, key)
        instrument(NasStream, "read")
        engine = app.state.database.engine
        event.listen(engine, "before_cursor_execute", lambda *a: bump("sql"))
        event.listen(engine, "commit", lambda *a: bump("commit"))
        with meter(metrics):
            start = time.perf_counter()
            batch, requests = transfer(client, files, photo, legacy, "A", 0, retry=False, on_ready=lambda: None)
            metrics["upload_s"] = round(time.perf_counter() - start, 4)
            assert app.state.jobs.wait_idle(timeout=300)
        metrics.update(stats)
        metrics.update(requests)
        verify(root, batch, files, photo)
        with app.state.database.session() as session:
            jobs = list(session.scalars(select(Job).where(Job.kind == "thumb")))
            assert len(jobs) == count and all(j.status == "done" for j in jobs)
            for row in session.scalars(select(BatchFile)):
                if row.rel_path.endswith(".bin"):
                    assert row.thumb_status is None
                    continue
                assert row.thumb_status == "done" and row.thumb_fingerprint == row.fingerprint
                for pixels in (300, 1024, 1600):
                    with Image.open(app.state.thumbs.root/str(row.batch_id)/str(row.id)/f"{pixels}.jpg") as img:
                        assert max(img.size) == pixels
                        img.load()
    return metrics


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("校验依赖断言，请关闭 Python -O")
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("case", choices=("SMB", "TC07", "TC08"))
    cli.add_argument("--backend", type=Path, default=Path(__file__).resolve().parents[1] / "backend")
    cli.add_argument("--legacy", action="store_true")
    cli.add_argument("--delay-ms", type=float, default=0.2)
    args = cli.parse_args()
    sys.path.insert(0, str(args.backend.resolve(strict=True)))
    for key in tuple(os.environ):
        if key.upper().startswith("NASWB_"):
            del os.environ[key]
    with tempfile.TemporaryDirectory(prefix="storage-bench-") as directory:
        previous = Path.cwd()
        try:
            os.chdir(directory)
            result = smb_io(args.legacy, args.delay_ms) if args.case == "SMB" else images(args.case, Path(directory), args.legacy)
        finally:
            os.chdir(previous)
    print(json.dumps(dict(case=args.case, legacy=args.legacy, verified=True, **result)))
