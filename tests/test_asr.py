"""asr.py 离线单元测试：无 audioop RMS、VAD 启停、preroll、残帧、设备探测与进程回收。"""
from __future__ import annotations

import io
import struct
import subprocess
import wave

import pytest

from companion import asr


def _pcm_frame(amplitude: int, samples: int = 1600) -> bytes:
    return struct.pack(f"<{samples}h", *([amplitude] * samples))


class FakeProc:
    def __init__(self, stream_bytes: bytes, stderr_bytes: bytes = b"",
                 returncode: int = 0, hang_on_terminate: bool = False):
        self.stdout = io.BytesIO(stream_bytes)
        self.stderr = io.BytesIO(stderr_bytes)
        self._rc = returncode
        self._hang_on_terminate = hang_on_terminate
        self.terminated = False
        self.killed = False
        self.wait_calls = 0

    def poll(self):
        return None if not (self.terminated or self.killed) else self._rc

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        self.wait_calls += 1
        if self._hang_on_terminate and not self.killed:
            raise subprocess.TimeoutExpired(cmd="arecord", timeout=timeout or 1)
        return self._rc


def test_pcm16_rms_handles_normal_empty_and_odd_length():
    assert asr._pcm16_rms(b"") == 0.0
    assert asr._pcm16_rms(b"\x01") == 0.0
    assert asr._pcm16_rms(_pcm_frame(0, 100)) == 0.0
    assert asr._pcm16_rms(_pcm_frame(2000, 100)) == pytest.approx(2000.0)
    # 奇数长度残帧不会崩溃，自动忽略末尾 1 字节
    odd_frame = _pcm_frame(1000, 10) + b"\x7f"
    assert asr._pcm16_rms(odd_frame) == pytest.approx(1000.0)


def test_find_xfm_device_parses_card_and_falls_back(monkeypatch):
    monkeypatch.setattr(asr.shutil, "which", lambda name: "/usr/bin/arecord")
    sample_out = (
        "**** List of CAPTURE Hardware Devices ****\n"
        "card 1: USB [Generic Mic], device 0: USB Audio\n"
        "card 4: XFMDP [XFM-DP-V0.0.18], device 0: USB Audio [USB Audio]\n"
    )
    monkeypatch.setattr(asr.subprocess, "check_output", lambda *a, **kw: sample_out)
    assert asr._find_xfm_device() == "plughw:4,0"

    monkeypatch.setattr(asr.subprocess, "check_output", lambda *a, **kw: "no matching card")
    assert asr._find_xfm_device() == asr.DEFAULT_DEVICE


def test_listen_vad_captures_speech_and_excludes_stale_noise(monkeypatch, tmp_path):
    monkeypatch.setattr(asr.shutil, "which", lambda name: "/usr/bin/arecord")
    rec = asr.SpeechRecognizer(device="plughw:3,0", error_backoff=0)

    warmup = _pcm_frame(5000) * 5       # 5 帧启动瞬态（应跳过）
    stale_noise = _pcm_frame(4000) * 2  # 短促噪声（< 4 帧，不应残留进 preroll）
    silence_gap = _pcm_frame(100) * 4   # 4 帧静音（最近 2 帧应进入 preroll）
    speech = _pcm_frame(3000) * 5       # 5 帧连续语音（>= 4 帧触发录音）
    end_silence = _pcm_frame(50) * 8    # 0.8s 静音结束录音
    # 末尾附加 1 字节残帧验证不会异常
    raw = warmup + stale_noise + silence_gap + speech + end_silence + b"\x01"

    fake_proc = FakeProc(raw)
    captured_cmd = []

    def fake_popen(cmd, **kw):
        captured_cmd.extend(cmd)
        return fake_proc

    monkeypatch.setattr(asr.subprocess, "Popen", fake_popen)

    out_wav = tmp_path / "out.wav"
    result = rec.listen(wav_path=str(out_wav), threshold=1500, silence_sec=0.8)

    assert result == str(out_wav)
    assert out_wav.exists()
    assert "-t" in captured_cmd and "raw" in captured_cmd
    assert fake_proc.stdout.closed
    assert fake_proc.stderr.closed
    assert fake_proc.wait_calls >= 1

    with wave.open(str(out_wav), "rb") as wf:
        pcm = wf.readframes(wf.getnframes())
    # 验证最前面 2 帧是静音 preroll（amplitude=100），而不是之前的 4000 噪声
    first_frame_rms = asr._pcm16_rms(pcm[:3200])
    assert first_frame_rms == pytest.approx(100.0)


def test_listen_returns_none_when_no_speech_and_cleans_up_hanging_proc(monkeypatch):
    monkeypatch.setattr(asr.shutil, "which", lambda name: "/usr/bin/arecord")
    rec = asr.SpeechRecognizer(device="plughw:3,0", error_backoff=0)

    # 5 帧 warmup + 10 帧静音（max_wait_sec=1.0）
    raw = _pcm_frame(0) * 20
    fake_proc = FakeProc(raw, hang_on_terminate=True)
    monkeypatch.setattr(asr.subprocess, "Popen", lambda *a, **kw: fake_proc)

    assert rec.listen(max_wait_sec=1.0) is None
    assert fake_proc.terminated
    assert fake_proc.killed
    # 验证 kill 之后也调用了 wait 避免僵尸进程
    assert fake_proc.wait_calls == 2
    assert fake_proc.stdout.closed


def test_listen_reprobes_device_when_arecord_exits_immediately(monkeypatch):
    monkeypatch.setattr(asr.shutil, "which", lambda name: "/usr/bin/arecord")
    devices = iter(["plughw:2,0", "plughw:5,0"])
    monkeypatch.setattr(asr, "_find_xfm_device", lambda *a, **kw: next(devices))

    rec = asr.SpeechRecognizer(error_backoff=0)
    assert rec.device == "plughw:2,0"

    # arecord 立即退出（0 字节）
    bad_proc = FakeProc(b"", stderr_bytes=b"arecord: main: audio open error", returncode=1)
    monkeypatch.setattr(asr.subprocess, "Popen", lambda *a, **kw: bad_proc)

    assert rec.listen() is None
    assert rec.device == "plughw:5,0"
    assert rec._consecutive_failures == 1


class EventStream:
    """读到第 trigger_after 次时置位 stop_event，模拟远程停止请求。"""

    def __init__(self, stop_event, trigger_after: int = 2):
        self._stop_event = stop_event
        self._trigger_after = trigger_after
        self._frame = _pcm_frame(0)
        self.reads = 0
        self.closed = False

    def read(self, n: int) -> bytes:
        self.reads += 1
        if self.reads >= self._trigger_after:
            self._stop_event.set()
        return self._frame[:n]

    def fileno(self):
        raise io.UnsupportedOperation("no fd")

    def close(self) -> None:
        self.closed = True


def test_listen_cancelled_by_stop_event_before_start(monkeypatch):
    import threading

    monkeypatch.setattr(asr.shutil, "which", lambda name: "/usr/bin/arecord")
    rec = asr.SpeechRecognizer(device="plughw:3,0", error_backoff=0)
    stop_event = threading.Event()
    stop_event.set()
    called = []
    monkeypatch.setattr(asr.subprocess, "Popen", lambda *a, **kw: called.append(a))
    assert rec.listen(stop_event=stop_event) is None
    assert called == []


def test_listen_cancelled_mid_wait_cleans_proc_without_device_failure(monkeypatch):
    import threading

    monkeypatch.setattr(asr.shutil, "which", lambda name: "/usr/bin/arecord")
    rec = asr.SpeechRecognizer(device="plughw:3,0", error_backoff=0)
    stop_event = threading.Event()
    stream = EventStream(stop_event, trigger_after=2)
    fake_proc = FakeProc(b"")
    fake_proc.stdout = stream

    monkeypatch.setattr(asr.subprocess, "Popen", lambda *a, **kw: fake_proc)

    assert rec.listen(max_wait_sec=10.0, stop_event=stop_event) is None
    assert stream.closed
    assert fake_proc.terminated
    assert fake_proc.stdout.closed
    assert rec._consecutive_failures == 0
    assert rec.device == "plughw:3,0"


def test_missing_arecord_and_start_stop_lifecycle(monkeypatch):
    monkeypatch.setattr(asr.shutil, "which", lambda name: None)
    rec = asr.SpeechRecognizer()
    assert not rec.available()
    assert rec.listen() is None
    with pytest.raises(RuntimeError):
        rec.start("test.wav")

    # 连续两次 start() 应先回收前一个进程，防止孤儿占麦
    monkeypatch.setattr(asr.shutil, "which", lambda name: "/usr/bin/arecord")
    rec2 = asr.SpeechRecognizer(device="plughw:2,0")
    procs = [FakeProc(b""), FakeProc(b"")]
    it = iter(procs)
    monkeypatch.setattr(asr.subprocess, "Popen", lambda *a, **kw: next(it))

    rec2.start("a.wav")
    rec2.start("b.wav")
    assert procs[0].terminated
    assert procs[0].wait_calls >= 1
    rec2.stop()
    assert procs[1].terminated
    assert rec2._proc is None
