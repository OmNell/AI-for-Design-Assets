"""隔离上传基准。仅在随机回环端口运行 dev 服务，自动清理独立 SQLite 与模拟 NAS。

示例 python scripts/benchmark_upload.py --cases TC01 TC04 --repeat 3
对照 python scripts/benchmark_upload.py --backend /tmp/baseline/backend --legacy
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import multiprocessing as mp
import os
import shutil
import socket
import statistics
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import psutil
from PIL import Image

MIB = 1024 * 1024
LARGE = {"TC01": 100, "TC02": 1024, "TC03": 5120}
SMALL = {"TC04": 100, "TC05": 1000, "TC06": 5000}
PLANS = {"A": (8, 3), "B": (16, 2), "C": (16, 1), "D": (32, 2)}
CASES = [*LARGE, *SMALL, "TC09", "TC11", "TC14+15", "matrix"]


def serve(pipe, backend, root, chunk, parallel, probes, trace, limit=0):
    # 不读取部署配置和用户数据。子进程 import 目标版本，采集计数时不修改原业务文件。
    for key in list(os.environ):
        if key.upper().startswith("NASWB_"):
            del os.environ[key]
    os.chdir(root)
    sys.path.insert(0, str(backend))
    import uvicorn
    from app.config import DevUser, PathsConfig, Settings, UploadConfig
    from app.main import create_app
    from app.services.nas.fs import NasStream
    from app.services.nas.local import LocalFs
    from sqlalchemy import event

    settings = Settings(
        mode="dev",
        paths=PathsConfig(data_dir=root / "data", dev_nas_dir=root / "nas"),
        upload=UploadConfig(chunk_mb=chunk, parallel_files=parallel),
        dev_users=[
            DevUser(username=name, password="fake", permissions={"temp": "write", "formal": "read"})
            for name in ("one", "other")
        ],
    )
    assert settings.ai_mode == "dev" and settings.mode == "dev"
    if limit:
        settings.bootstrap_admin = "other"
    download = None
    if probes:
        from fastapi.testclient import TestClient

        sys.path.insert(0, str(backend / "tests" / "integration"))
        from test_ingest import Flow, app_for, progress, start

        app = app_for(settings, root)
        with TestClient(app) as client:
            flow = Flow(client, ["单品/陶瓷红杯.jpg", "单品/磨砂雨伞.jpg", "套装/商务礼盒.jpg"])
            start(flow)
            assert app.state.jobs.wait_idle(15) and progress(flow)["status"] == "已入库"
            product = flow.call("other", "POST", "/api/search", {"query": "P001-001"}).json()["products"][0]
            download = f"/api/files/{product['file_id']}/download"

    app = create_app(settings, log_dir=root / "logs", config_file=root / "isolated.yaml")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False)
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        thread.start()
        try:
            while not server.started and thread.is_alive():
                time.sleep(0.01)
            assert server.started and app.state.database_ready
            pipe.send((port, download))
            if pipe.recv() != "start":
                return
            counts = Counter()
            lock = threading.Lock()

            def bump(key):
                with lock:
                    counts[key] += 1

            def measure(owner, method):
                call = getattr(owner, method)

                def counted(*args, **kwargs):
                    bump(method.lstrip("_"))
                    return call(*args, **kwargs)

                setattr(owner, method, counted)

            for name in ("_path", "_stat", "_open_raw", "_mkdir"):
                measure(LocalFs, name)
            measure(NasStream, "write")
            engine = app.state.database.engine
            event.listen(engine, "before_cursor_execute", lambda *args: bump("sql"))
            event.listen(engine, "commit", lambda *args: bump("commit"))
            if trace:
                import tracemalloc

                tracemalloc.start()
            start = time.process_time()
            pipe.send("ready")
            if pipe.recv() == "end":
                result = dict(counts, cpu_s=time.process_time() - start)
                if trace:
                    current, peak = tracemalloc.get_traced_memory()
                    tracemalloc.stop()
                    result.update(heap_current_mib=round(current / MIB, 2), heap_peak_mib=round(peak / MIB, 2))
                pipe.send(result)
                pipe.recv()
        finally:
            server.should_exit = True
            thread.join(10)


def sample(process, stop, measurements):
    child = psutil.Process(process.pid)
    child.cpu_percent()
    while not stop.wait(0.05):
        measurements.append((child.cpu_percent(), child.memory_info().rss / MIB))
    measurements.append((0.0, child.memory_info().rss / MIB))


def payloads(case):
    with io.BytesIO() as buf, Image.new("RGB", (64, 64), "blue") as img:
        img.save(buf, "JPEG")
        cover = buf.getvalue()
    files = {"单品/主图.jpg": len(cover)}
    if case in SMALL:
        files.update({f"中间过程文件/设计稿{i:05}.bin": 4096 for i in range(1, SMALL[case])})
    elif case in LARGE:
        files["中间过程文件/印刷稿.bin"] = LARGE[case] * MIB
    elif case == "TC09":
        for i in range(100):
            files[f"中间过程文件/工作稿/第{i % 5}版/细节/印刷/打样/备份/样本{i}.bin"] = MIB
    elif case == "TC14+15":
        files.update({f"中间过程文件/印刷稿{i}.bin": 256 * MIB for i in range(4)})
    else:
        files.update({f"中间过程文件/印刷稿{i}.bin": 64 * MIB for i in range(4)})
    return files, cover


def blocks(name, size, cover, limit):
    if name.endswith(".jpg"):
        yield cover
        return
    for offset in range(0, size, limit):
        # 数据按文件和绝对偏移生成，四种分片方案使用相同字节序列。
        length = min(size - offset, limit)
        buf = bytearray(length)
        for start in range(0, length, MIB):
            buf[start : start + 32] = hashlib.sha256(f"{name} {start + offset}".encode()).digest()
        yield bytes(buf)


def verify(root, batch, files, cover):
    assert batch["status"] == "已暂存"
    assert len(batch["files"]) == len(files)
    assert {row["rel_path"]: row["size"] for row in batch["files"]} == files
    base = root / "nas" / "工作台临时区" / batch["batch_no"] / batch["folder_name"]
    for row in batch["files"]:
        name = row["rel_path"]
        expected = hashlib.sha256()
        for block in blocks(name, row["size"], cover, MIB):
            expected.update(block)
        with (base / name).open("rb") as fp:
            assert hashlib.file_digest(fp, "sha256").hexdigest() == expected.hexdigest() == row["fingerprint"]
        assert row["bytes_received"] == files[name] and row["upload_status"] == "done"


def probe(client, stop, name, path):
    samples = []
    while not stop.is_set():
        start = time.perf_counter()
        if name == "search":
            r = client.post(path, json={"query": "陶瓷"}).raise_for_status()
            assert r.json()["products"]
        else:
            r = client.get(path).raise_for_status()
            assert r.content
            if name == "browse":
                assert r.json()["items"]
        samples.append((time.perf_counter() - start) * 1000)
        stop.wait(0.08)
    return {"n": len(samples), "p95_ms": round(sorted(samples)[math.ceil(0.95 * len(samples)) - 1], 2)}


def transfer(client, files, cover, legacy, plan, budget, retry, on_ready):
    chunk, parallel = PLANS[plan]
    spec = {
        "folder_name": "P012-企业-样本",
        "files": [{"rel_path": name, "size": size, "mtime": 1000} for name, size in files.items()],
    }
    preflight = client.post("/api/batches/precheck", json=spec).raise_for_status()
    create = client.post("/api/batches", json={**spec, "won": True, "acks": ["P08"]}).raise_for_status()
    batch = create.json()
    assert not batch["queued"] and batch["chunk_bytes"] == chunk * MIB and batch["parallel_files"] == parallel
    on_ready()
    base = f"/api/batches/{batch['id']}"
    headers = {"X-Upload-Token": batch["upload_token"], "Content-Type": "application/octet-stream"}
    deadline = time.perf_counter() + budget if budget else math.inf

    def send(row):
        if time.perf_counter() > deadline:
            return Counter()
        file = base + f"/files/{row['id']}"
        count = Counter()
        offset = 0
        for i, part in enumerate(blocks(row["rel_path"], row["size"], cover, batch["chunk_bytes"])):
            r = client.put(f"{file}/chunks/{i}", content=part, headers=headers).raise_for_status()
            if retry and i == 0 and row["size"] > batch["chunk_bytes"]:
                # 应答丢失。客户端忽略第一个成功应答，重复发送同一分片。
                count.update(requests=1, response_bytes=len(r.content), replays=1, replay_bytes=len(part))
                r = client.put(f"{file}/chunks/{i}", content=part, headers=headers).raise_for_status()
            offset += len(part)
            assert r.json()["bytes_received"] == offset
            count.update(requests=1, chunks=1, response_bytes=len(r.content))
        result = client.post(
            file + ("/complete" if legacy else "/complete?compact=true"), headers=headers
        ).raise_for_status()
        if not legacy:
            assert result.json()["file"]["id"] == row["id"]
        count.update(requests=1, complete_bytes=len(result.content), response_bytes=len(result.content), done=1)
        return count

    total = Counter(requests=2, response_bytes=len(preflight.content) + len(create.content))
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        for result in pool.map(send, batch["files"]):
            total.update(result)
    snapshot = client.get(base).raise_for_status()
    total.update(requests=1, response_bytes=len(snapshot.content))
    return snapshot.json(), total


def run(args, root, case, plan):
    files, cover = payloads(case)
    size = sum(files.values())
    if shutil.disk_usage(root).free < size + 1024 * MIB:
        raise RuntimeError("基准临时目录空间不足")
    ctx = mp.get_context("spawn")
    pipe, child_pipe = ctx.Pipe()
    process = ctx.Process(
        target=serve,
        args=(child_pipe, args.backend, root, *PLANS[plan], case == "TC14+15", args.trace, args.limit_mib),
    )
    process.start()
    child_pipe.close()
    try:
        if not pipe.poll(60):
            raise TimeoutError("隔离服务启动超时")
        port, download = pipe.recv()
        params = {"base_url": f"http://127.0.0.1:{port}", "timeout": 120, "trust_env": False}
        with (
            httpx.Client(**params) as client,
            httpx.Client(**params) as observer,
            ThreadPoolExecutor(4) as pool,
        ):
            for user, c in [("one", client), ("other", observer)]:
                c.post("/api/auth/login", json={"username": user, "password": "fake"}).raise_for_status()
            if args.limit_mib:
                url = "/api/settings/system"
                config = observer.get(url).raise_for_status().json()
                config["upload_policy"]["limit_mib"] = args.limit_mib
                observer.put(url, json=config).raise_for_status()
                assert (
                    observer.get("/api/admin/upload-resources").raise_for_status().json()["limit_mib"]
                    == args.limit_mib
                )
                assert client.get("/api/admin/upload-resources").status_code == 403
            pipe.send("start")
            assert pipe.recv() == "ready"
            stop = threading.Event()
            samples = []
            sampler = pool.submit(sample, process, stop, samples)
            paths = (
                {"browse": "/api/projects", "search": "/api/search", "download": download} if download else {}
            )
            watches = {}

            def on_ready():
                for name, path in paths.items():
                    watches[name] = pool.submit(probe, observer, stop, name, path)

            start = time.perf_counter()
            try:
                batch, metrics = transfer(
                    client, files, cover, args.legacy, plan, args.budget, case == "TC11", on_ready
                )
            finally:
                stop.set()
            elapsed = time.perf_counter() - start
            pipe.send("end")
            counters = pipe.recv()
            sampler.result()
            timings = {k: watch.result() for k, watch in watches.items()}
        complete = metrics["done"] == len(files)
        if complete:
            verify(root, batch, files, cover)
            if case == "TC11":
                assert metrics["replays"] == 4
                assert metrics["replay_bytes"] == 4 * PLANS[plan][0] * MIB
                assert counters["write"] == metrics["chunks"]
        cpu = counters["cpu_s"]
        cpu_samples, rss = zip(*samples)
        return dict(
            case=case,
            plan=plan,
            legacy=args.legacy,
            limit=args.limit_mib,
            files=len(files),
            mib=round(size / MIB, 4),
            verified=complete,
            wall_s=round(elapsed, 4),
            cpu_pct=round(cpu / elapsed * 100, 2),
            peak_pct=round(max(cpu_samples), 2),
            mean_rss=round(statistics.mean(rss), 2),
            peak_rss=round(max(rss), 2),
            cpu_s_gib=round(cpu * 1024 * MIB / size, 4) if complete else None,
            mib_s=round(size / MIB / elapsed, 3) if complete else None,
            probes=timings,
            **metrics,
            **counters,
        )
    finally:
        try:
            pipe.send("stop")
        except (EOFError, BrokenPipeError, OSError):
            pass
        process.join(15)
        if process.is_alive():
            process.terminate()
            process.join(5)
        pipe.close()


def main():
    if not __debug__:
        raise RuntimeError("校验依赖断言，请关闭 Python -O")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", type=Path, default=Path(__file__).resolve().parents[1] / "backend")
    parser.add_argument("--legacy", action="store_true", help="调用原版全量完成接口")
    parser.add_argument("--cases", nargs="+", choices=CASES, default=["TC01", "TC04"])
    parser.add_argument("--plans", nargs="+", choices=PLANS, default=["A"])
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument(
        "--budget", type=float, default=0, help="到达预算秒数后不调度新文件，部分数据不计入吞吐"
    )
    parser.add_argument("--trace", action="store_true", help="单独测量 Python 堆峰值，此轮不用于速度对比")
    parser.add_argument("--limit-mib", type=int, default=0, help="在隔离库设置限速，只适用新版 matrix")
    args = parser.parse_args()
    if args.limit_mib and (args.cases != ["matrix"] or args.legacy or not 1 <= args.limit_mib <= 10240):
        parser.error("限速仅支持新版 --cases matrix，范围为 1 至 10240 MiB/s")
    if args.budget < 0 or args.repeat < 1:
        parser.error("预算非负，重复次数至少一次")
    args.backend = args.backend.resolve(strict=True)
    for case in args.cases:
        for plan in args.plans:
            for trial in range(args.repeat):
                with tempfile.TemporaryDirectory(prefix="upload-bench-") as folder:
                    result = run(args, Path(folder), case, plan)
                print(json.dumps(dict(trial=trial + 1, **result), ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
