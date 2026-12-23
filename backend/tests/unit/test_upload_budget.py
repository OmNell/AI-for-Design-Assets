"""受控时钟、模拟 cgroup 和内存分片，不依赖宿主机实际负载。"""
import asyncio

import pytest
from pydantic import ValidationError

from app.errors import AppError
from app.services.upload.monitor import Monitor, Sampler
from app.services.upload.resources import ActiveTransfer, MIB, UploadBudget, UploadPolicy
from app.services.upload.service import UploadService


def test_shared_budget_and_parallel_limit():
    budget = UploadBudget()
    assert budget.reserve(2*MIB, 0) == 0
    budget.configure(UploadPolicy(mode="eco", limit_mib=10))
    assert budget.reserve(2*MIB, 10) == pytest.approx(0.2)
    assert budget.reserve(2*MIB, 10) == pytest.approx(0.4)
    assert budget.reserve(MIB, 10.3) == pytest.approx(0.2)
    assert budget.parallel(ActiveTransfer(32*MIB, 32, 0, 0, 0, 0)) == 4


def test_concurrent_files_share_one_rate():
    async def check():
        budget = UploadBudget()
        budget.configure(UploadPolicy(limit_mib=2))
        transfer = ActiveTransfer(MIB, 2, 2, MIB, 0, 2)

        async def data():
            yield bytes(MIB // 2)
            yield b""

        async def receive():
            async with budget.receiving(transfer, lambda: True):
                return sum([len(block) async for block in budget.paced(data(), transfer, lambda: True, MIB)])

        start = asyncio.get_running_loop().time()
        assert sum(await asyncio.gather(receive(), receive())) == MIB
        assert asyncio.get_running_loop().time() - start >= 0.49
        assert not transfer.reading and transfer.heartbeat > 0
    asyncio.run(check())


def test_load_controller_rejects_spike_recovers_gradually_and_fails_open(monkeypatch):
    budget = UploadBudget()
    budget.configure(UploadPolicy(adaptive=True, limit_mib=20))
    monitor = Monitor(budget)
    transfer = ActiveTransfer(16*MIB, 3, 2, 20, 0, 2)
    for now, cpu in enumerate([99, 44, 75, 74, 77], 10):
        monitor.adjust(cpu, now * 3)
    assert budget.level == 1 and budget.limit == 15 and budget.parallel(transfer) == 2
    for now in (45, 48, 51):
        monitor.adjust(90, now)
    assert budget.level == 2 and budget.limit == 8 and budget.parallel(transfer) == 1
    for now in (54, 57, 60):
        monitor.adjust(97, now)
    assert budget.level == 3 and budget.limit == 3
    for now in (63, 66, 69, 72):
        monitor.adjust(40, now)
    assert budget.level == 2
    monitor.adjust(65, 75)
    assert budget.level == 2
    monkeypatch.setattr(monitor.sampler, "read", lambda _: 1/0)
    monitor.tick(0)
    assert budget.level == 0 and budget.limit == 20 and monitor.report()["cpu"] is None
    budget.configure(UploadPolicy(adaptive=False))
    for t in range(20):
        monitor.adjust(99, 100 + t*3)
    assert budget.level == 0 and budget.limit == 0
    with pytest.raises(ValidationError):
        UploadPolicy(recover=70, busy=60)


def test_container_quota_or_unknown_no_host_substitution(tmp_path, monkeypatch):
    sampler = Sampler(tmp_path)
    sampler.container = True
    assert sampler.cgroup(1) == (None, None)
    (tmp_path / "cpu.max").write_text("50000 100000")
    (tmp_path / "memory.max").write_text("400")
    (tmp_path / "memory.current").write_text("100")
    (tmp_path / "cpu.stat").write_text("usage_usec 0")
    assert sampler.cgroup(2) == (None, 25)
    (tmp_path / "cpu.stat").write_text("usage_usec 750000")
    assert sampler.cgroup(5) == (50, 25)
    (tmp_path / "memory.max").write_text("max")
    (tmp_path / "cpu.stat").unlink()
    assert sampler.read(9).cpu is None and sampler.read(12).memory is None


def test_native_sampling_keeps_container_scope_when_psutil_is_absent(tmp_path, monkeypatch):
    from app.services.upload import monitor
    monkeypatch.setattr(monitor, "psutil", None)
    sampler = monitor.Sampler(tmp_path)
    sampler.container = True
    calls = []

    def sample(now, *, system):
        calls.append(system)
        return 98, 99, 12.5, 1024

    monkeypatch.setattr(sampler.native, "read", sample)
    assert sampler.read(1) == monitor.Sample(None, None, 12.5, 1024)
    sampler.container = False
    assert sampler.read(4) == monitor.Sample(98, 99, 12.5, 1024)
    assert calls == [False, True]


def test_exact_allocation_and_bounded_fallback():
    async def fragments():
        for b in (b"abc", b"de", b""):
            yield b
    def read(length):
        return asyncio.run(UploadService.read_body(None, fragments(), 6, length))
    assert read(None) == read(5) == b"abcde"
    for invalid in (4, 6, 7):
        with pytest.raises(AppError):
            read(invalid)


def test_wait_cancel_releases_inflight_slot():
    async def attempt():
        budget = UploadBudget()
        transfer = ActiveTransfer(16*MIB, 1, 1, 1, 0, 1)
        async with budget.receiving(transfer, lambda: True):
            assert transfer.reading == 1
            with pytest.raises(AppError):
                async with budget.receiving(transfer, lambda: False):
                    pytest.fail("失效的批次不能继续读取")
        assert transfer.reading == 0
    asyncio.run(attempt())
