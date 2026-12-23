"""模拟无 psutil 的 Linux 和 Windows，所有采样使用受控计数器。"""
from types import SimpleNamespace
from unittest.mock import Mock

from app.services.upload import process_usage as usage


def test_linux_delta_and_container_scope(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "platform", "linux")
    monkeypatch.setattr(usage, "_PROC", tmp_path)
    monkeypatch.setattr(usage, "os", SimpleNamespace(sysconf=lambda _: 16384))
    clock = Mock(side_effect=[2, 5, 6, 7, 8, 8])
    monkeypatch.setattr(usage, "time", SimpleNamespace(process_time=clock))
    (tmp_path / "self").mkdir()
    (tmp_path / "self/statm").write_text("1000 7 3 2 0 1 0")
    (tmp_path / "meminfo").write_text("MemTotal: 400 kB\nMemAvailable: 100 kB\n")
    stat = tmp_path / "stat"
    stat.write_text("cpu 100 0 0 300 0 0 0 0 0 0\ncpu0 1 0 0 1")
    sampler = usage.ProcessUsage()
    assert sampler.read(1, system=True) == (None, 75, None, 7 * 16384)
    stat.write_text("cpu 150 0 10 330 10 0 0 0 20 0\n")
    assert sampler.read(3, system=True) == (60, 75, 150, 7 * 16384)
    with monkeypatch.context() as patch:
        patch.setattr(sampler, "_ticks", Mock(side_effect=AssertionError))
        patch.setattr(sampler, "_memory", Mock(side_effect=AssertionError))
        assert sampler.read(5, system=False) == (None, None, 50, 7 * 16384)
    assert sampler.read(7, system=True) == (None, 75, 50, 7 * 16384)
    stat.write_text("cpu 1 0 0 0")
    (tmp_path / "meminfo").unlink()
    (tmp_path / "self/statm").write_text("bad")
    assert sampler.read(9, system=True) == (None, None, 50, None)
    assert sampler.read(9, system=True) == (None, None, None, None)


def test_windows_native_counters_and_unavailable_metrics(monkeypatch):
    def times(idle, kernel, user):
        idle._obj.value, kernel._obj.value, user._obj.value = next(ticks)
        return True

    def memory(pointer):
        assert pointer._obj.dwLength == 64
        pointer._obj.dwMemoryLoad = 48
        return True

    def process(handle, pointer, size):
        assert handle.value == 1234 and size == 8 + 8 * usage.ct.sizeof(usage.ct.c_size_t)
        pointer._obj.WorkingSetSize = 54321
        return True

    ticks = iter([(10, 20, 30), (25, 45, 65)])
    kernel = SimpleNamespace(GetCurrentProcess=Mock(return_value=1234), GetSystemTimes=times,
                             GlobalMemoryStatusEx=memory)
    psapi = SimpleNamespace(GetProcessMemoryInfo=process)
    monkeypatch.setattr(usage, "platform", "win32")
    monkeypatch.setattr(usage.ct, "WinDLL", {"kernel32": kernel, "psapi": psapi}.__getitem__, raising=False)
    monkeypatch.setattr(usage, "time", SimpleNamespace(process_time=Mock(side_effect=[1, 2, 3, 4])))
    sampler = usage.ProcessUsage()
    assert sampler.read(1, system=True) == (None, 48, None, 54321)
    assert sampler.read(3, system=True) == (75, 48, 50, 54321)
    kernel.GetSystemTimes = kernel.GlobalMemoryStatusEx = Mock(return_value=False)
    assert sampler.read(5, system=False) == (None, None, 50, 54321)
    kernel.GetSystemTimes.assert_not_called()
    psapi.GetProcessMemoryInfo = Mock(return_value=False)
    assert sampler.read(7, system=True) == (None, None, 50, None)
