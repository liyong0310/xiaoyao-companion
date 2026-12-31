"""tts.py 离线单元测试：可取消播放、播放器回退、超时不重播、失败返回 False、文本清洗与临时文件清理。"""
from __future__ import annotations

import os
import subprocess
import threading
from types import SimpleNamespace

from companion import tts


def _make_speaker_with_fake_engine(monkeypatch, samples=None, sample_rate=16000):
    monkeypatch.setattr(tts.Speaker, "_load", lambda self: None)
    spk = tts.Speaker()
    fake_audio = SimpleNamespace(
        samples=[0.0] * 1600 if samples is None else samples,
        sample_rate=sample_rate,
    )
    generated_texts: list[str] = []

    class FakeEngine:
        def generate(self, text, sid=0, speed=1.0):
            generated_texts.append(text)
            return fake_audio

    written_paths: list[str] = []

    class FakeSF:
        def write(self, path, samples_data, sr):
            written_paths.append(path)
            with open(path, "wb") as f:
                f.write(b"RIFF....")

    spk._engine = FakeEngine()
    spk._sf = FakeSF()
    return spk, generated_texts, written_paths


class FakeProc:
    def __init__(self, rc: int = 0, *, immediate: bool = True,
                 hang_on_terminate: bool = False, on_poll=None):
        self._rc = rc
        self._exited = immediate
        self._hang_on_terminate = hang_on_terminate
        self._on_poll = on_poll
        self.terminated = False
        self.killed = False
        self.wait_calls = 0

    def poll(self):
        if self._on_poll is not None:
            self._on_poll()
        return self._rc if self._exited else None

    def terminate(self):
        self.terminated = True
        if not self._hang_on_terminate:
            self._exited = True

    def kill(self):
        self.killed = True
        self._exited = True

    def wait(self, timeout=None):
        self.wait_calls += 1
        if self._hang_on_terminate and not self.killed:
            raise subprocess.TimeoutExpired(cmd="player", timeout=timeout or 1)
        return self._rc


def test_available_requires_engine_and_player(monkeypatch):
    spk, _, _ = _make_speaker_with_fake_engine(monkeypatch)
    monkeypatch.setattr(tts.shutil, "which", lambda name: None)
    assert not spk.available()

    monkeypatch.setattr(tts.shutil, "which", lambda name: "/usr/bin/aplay" if name == "aplay" else None)
    assert spk.available()


def test_play_fallback_from_paplay_to_aplay(monkeypatch):
    called = []

    def fake_popen(cmd, stdout=None, stderr=None):
        called.append(cmd)
        if cmd[0] == "paplay":
            raise FileNotFoundError("paplay not installed")
        return FakeProc(rc=0)

    monkeypatch.setattr(tts.subprocess, "Popen", fake_popen)
    assert tts.Speaker._play("dummy.wav", timeout=30.0) is True
    assert [c[0] for c in called] == ["paplay", "aplay"]


def test_play_falls_back_on_nonzero_exit(monkeypatch):
    called = []
    procs = []

    def fake_popen(cmd, stdout=None, stderr=None):
        called.append(cmd)
        proc = FakeProc(rc=1 if cmd[0] == "paplay" else 0)
        procs.append(proc)
        return proc

    monkeypatch.setattr(tts.subprocess, "Popen", fake_popen)
    assert tts.Speaker._play("dummy.wav", timeout=30.0) is True
    assert [c[0] for c in called] == ["paplay", "aplay"]


def test_play_timeout_stops_process_and_does_not_replay(monkeypatch):
    called = []
    procs = []

    def fake_popen(cmd, stdout=None, stderr=None):
        called.append(cmd)
        proc = FakeProc(rc=0, immediate=False)
        procs.append(proc)
        return proc

    monkeypatch.setattr(tts.subprocess, "Popen", fake_popen)
    assert tts.Speaker._play("dummy.wav", timeout=0.0) is False
    # 关键：超时后绝不能再用 aplay 重头再播一遍
    assert [c[0] for c in called] == ["paplay"]
    assert procs[0].terminated
    assert procs[0].wait_calls >= 1


def test_play_timeout_kills_process_that_ignores_terminate(monkeypatch):
    proc = FakeProc(rc=0, immediate=False, hang_on_terminate=True)
    monkeypatch.setattr(tts.subprocess, "Popen", lambda *a, **kw: proc)
    assert tts.Speaker._play("dummy.wav", timeout=0.0) is False
    assert proc.terminated
    assert proc.killed
    assert proc.wait_calls >= 2


def test_play_cancelled_by_stop_event_before_and_during_playback(monkeypatch):
    called = []
    monkeypatch.setattr(
        tts.subprocess, "Popen",
        lambda cmd, **kw: (called.append(cmd), FakeProc(rc=0))[1],
    )
    stop_event = threading.Event()
    stop_event.set()
    assert tts.Speaker._play("dummy.wav", timeout=30.0, stop_event=stop_event) is False
    assert called == []

    stop_event = threading.Event()
    proc = FakeProc(rc=0, immediate=False, on_poll=stop_event.set)

    def fake_popen(cmd, stdout=None, stderr=None):
        called.append(cmd)
        return proc

    monkeypatch.setattr(tts.subprocess, "Popen", fake_popen)
    assert tts.Speaker._play("dummy.wav", timeout=30.0, stop_event=stop_event) is False
    assert [c[0] for c in called] == ["paplay"]
    assert proc.terminated


def test_speak_returns_false_when_all_players_fail_and_cleans_tmp_file(monkeypatch):
    spk, generated, written = _make_speaker_with_fake_engine(monkeypatch)
    monkeypatch.setattr(
        tts.subprocess, "Popen",
        lambda cmd, **kw: FakeProc(rc=1),
    )

    ok = spk.speak("**你好** 🔔 吃早饭了吗？")
    assert ok is False
    assert generated == ["你好 吃早饭了吗？"]
    assert len(written) == 1
    assert not os.path.exists(written[0])


def test_speak_returns_false_when_stop_event_set_before_or_during_generation(monkeypatch):
    # 已取消时不进入耗时 VITS 合成
    spk, generated, written = _make_speaker_with_fake_engine(monkeypatch)
    stop_event = threading.Event()
    stop_event.set()
    assert spk.speak("测试", stop_event=stop_event) is False
    assert generated == []
    assert written == []

    # 合成期间被取消：完成后不再写文件/播放
    spk, generated, written = _make_speaker_with_fake_engine(monkeypatch)
    stop_event = threading.Event()
    original_generate = spk._engine.generate

    def generate_then_cancel(text, sid=0, speed=1.0):
        audio = original_generate(text, sid=sid, speed=speed)
        stop_event.set()
        return audio

    spk._engine.generate = generate_then_cancel
    assert spk.speak("测试", stop_event=stop_event) is False
    assert generated == ["测试"]
    assert written == []


def test_speak_skips_empty_audio_and_supports_audio_device(monkeypatch):
    spk, _, _ = _make_speaker_with_fake_engine(monkeypatch, samples=[])
    assert spk.speak("测试") is False

    called = []
    monkeypatch.setattr(
        tts.subprocess, "Popen",
        lambda cmd, **kw: (called.append(cmd), FakeProc(rc=0))[1],
    )
    assert tts.Speaker._play("a.wav", audio_device="plughw:3,0") is True
    assert called[0] == ["aplay", "-q", "-D", "plughw:3,0", "a.wav"]
