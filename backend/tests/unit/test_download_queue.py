from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from app.services.compute import ComputeQueue


@pytest.mark.parametrize("waiting_during_upload", [False, True])
def test_download_verification_stays_serial_when_upload_ends(
    monkeypatch: pytest.MonkeyPatch, waiting_during_upload: bool,
) -> None:
    queue = ComputeQueue()
    assert queue.request(1, "上传")
    attempted, entered, queued = Event(), Event(), Event()
    acquire = queue._read_verifier.acquire
    request = queue.request

    def observe_acquire(*args, **kwargs):
        attempted.set()
        return acquire(*args, **kwargs)

    def observe_request(ticket, label):
        granted = request(ticket, label)
        if label == "下载校验":
            queued.set()
        return granted

    def download():
        with queue.verify_read():
            entered.set()

    background = object()
    with ThreadPoolExecutor(max_workers=1) as workers:
        try:
            with queue.verify_read():
                assert queue.owns(1)
                monkeypatch.setattr(queue._read_verifier, "acquire", observe_acquire)
                monkeypatch.setattr(queue, "request", observe_request)
                if waiting_during_upload:
                    assert not queue.request(background, "向量化")
                    second = workers.submit(download)
                    assert attempted.wait(3)
                    queue.release(1)
                else:
                    queue.release(1)
                    second = workers.submit(download)
                    assert attempted.wait(3)
                assert not entered.is_set()
            assert queued.wait(3)
            if waiting_during_upload:
                assert queue.owns(background) and not entered.is_set()
                # 等待中的下载必须让出校验名额，队首任务也可能需要读取校验。
                with queue.executing(background), queue.verify_read():
                    assert queue.owns(background)
        finally:
            queue.release(background)
        second.result(timeout=3)
    assert entered.is_set() and queue.summary() == (None, 0)


@pytest.mark.parametrize("uploading", [False, True])
def test_nested_download_verification_reuses_and_releases_slot_after_error(uploading: bool) -> None:
    queue = ComputeQueue()
    if uploading:
        assert queue.request(1, "上传")
    with pytest.raises(RuntimeError, match="校验失败"), queue.verify_read(), queue.verify_read():
        raise RuntimeError("校验失败")
    if uploading:
        assert queue.owns(1)
        queue.release(1)
    with queue.verify_read():
        assert queue.summary() == ("下载校验", 0)
    assert queue.summary() == (None, 0)
