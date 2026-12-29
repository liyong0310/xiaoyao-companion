"""tts.py 离线单元测试：播放器回退、超时不重播、失败返回 False、文本清洗与临时文件清理。"""
from __future__ import annotations

import os
import subprocess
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


def test_available_requires_engine_and_player(monkeypatch):
    spk, _, _ = _make_speaker_with_fake_engine(monkeypatch)
    monkeypatch.setattr(tts.shutil, "which", lambda name: None)
    assert not spk.available()

    monkeypatch.setattr(tts.shutil, "which", lambda name: "/usr/bin/aplay" if name == "aplay" else None)
    assert spk.available()


def test_play_fallback_from_paplay_to_aplay(monkeypatch):
    called = []

    def fake_run(cmd, check=True, timeout=None):
        called.append(cmd)
        if cmd[0] == "paplay":
            raise FileNotFoundError("paplay not installed")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(tts.subprocess, "run", fake_run)
    assert tts.Speaker._play("dummy.wav", timeout=30.0) is True
    assert [c[0] for c in called] == ["paplay", "aplay"]


def test_play_timeout_does_not_replay_and_returns_false(monkeypatch):
    called = []

    def fake_run(cmd, check=True, timeout=None):
        called.append(cmd)
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)

    monkeypatch.setattr(tts.subprocess, "run", fake_run)
    assert tts.Speaker._play("dummy.wav", timeout=30.0) is False
    # 关键：超时后绝不能再用 aplay 重头再播一遍
    assert [c[0] for c in called] == ["paplay"]


def test_speak_returns_false_when_all_players_fail_and_cleans_tmp_file(monkeypatch):
    spk, generated, written = _make_speaker_with_fake_engine(monkeypatch)
    monkeypatch.setattr(
        tts.subprocess, "run",
        lambda cmd, check=True, timeout=None: (_ for _ in ()).throw(
            subprocess.CalledProcessError(1, cmd)
        ),
    )

    ok = spk.speak("**你好** 🔔 吃早饭了吗？")
    assert ok is False
    assert generated == ["你好 吃早饭了吗？"]
    assert len(written) == 1
    assert not os.path.exists(written[0])


def test_speak_skips_empty_audio_and_supports_audio_device(monkeypatch):
    spk, _, _ = _make_speaker_with_fake_engine(monkeypatch, samples=[])
    assert spk.speak("测试") is False

    called = []
    monkeypatch.setattr(
        tts.subprocess, "run",
        lambda cmd, check=True, timeout=None: (called.append(cmd), SimpleNamespace(returncode=0))[1],
    )
    assert tts.Speaker._play("a.wav", audio_device="plughw:3,0") is True
    assert called[0] == ["aplay", "-q", "-D", "plughw:3,0", "a.wav"]
