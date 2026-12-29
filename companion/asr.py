"""语音识别：arecord 录音（含 VAD 自动起停）+ faster-whisper 本地转文字。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess


def _find_xfm_device() -> str:
    """自动查找 XFM-DP（M260C 麦克风）的 ALSA 卡号，返回如 'plughw:4,0'。"""
    try:
        out = subprocess.check_output(
            ["arecord", "-l"], text=True, stderr=subprocess.DEVNULL
        )
        for line in out.splitlines():
            if "XFM" in line.upper():
                m = re.search(r"card\s+(\d+)", line)
                if m:
                    return f"plughw:{m.group(1)},0"
    except Exception:
        pass
    return "plughw:2,0"  # 兜底默认


class SpeechRecognizer:
    def __init__(self, model_path: str = "~/models/faster-whisper-small",
                 device: str | None = None):
        self.model_path = os.path.expanduser(model_path)
        self.device = device or _find_xfm_device()
        self._model = None
        self._arecord = shutil.which("arecord")
        self._proc = None

    def available(self) -> bool:
        return self._arecord is not None

    def model_ready(self) -> bool:
        return os.path.exists(os.path.join(self.model_path, "model.bin"))

    def _load_model(self):
        if self._model is None:
            try:
                from faster_whisper import WhisperModel
                self._model = WhisperModel(self.model_path, device="cpu", compute_type="int8")
            except Exception:
                self._model = None
        return self._model

    def start(self, path: str) -> None:
        """手动开始录音（后台）。"""
        cmd = [self._arecord, "-D", self.device, "-f", "S16_LE",
               "-r", "16000", "-c", "1", path]
        self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(self) -> None:
        """手动停止录音。"""
        if self._proc:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except Exception:
                self._proc.kill()
            self._proc = None

    def listen(self, wav_path: str = "/tmp/voice_input.wav",
               threshold: int = 1500, silence_sec: float = 0.8,
               max_sec: float = 20.0, max_wait_sec: float = 10.0):
        """VAD 自动录音：等待语音（最长 max_wait_sec 秒），检测到连续语音后开始，
        静音 silence_sec 秒结束。没检测到语音返回 None。"""
        import audioop
        import wave

        rate = 16000
        frame_ms = 0.1
        frame_bytes = int(rate * 2 * frame_ms)  # 每帧 100ms，16bit 单声道
        warmup_frames = 5        # 跳过前 0.5 秒（arecord 启动瞬态）
        min_speech_frames = 4    # 至少连续 0.4 秒语音才算开始说话（防底噪误触发）
        max_wait_frames = int(max_wait_sec / frame_ms)

        proc = subprocess.Popen(
            [self._arecord, "-D", self.device, "-f", "S16_LE",
             "-r", str(rate), "-c", "1"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        preroll = []             # 说话前的缓冲
        chunks = []
        speech_count = 0
        silence_count = 0
        started = False
        idx = 0
        wait_frames = 0
        try:
            while True:
                data = proc.stdout.read(frame_bytes)
                if not data:
                    break
                idx += 1
                if idx <= warmup_frames:
                    continue
                rms = audioop.rms(data, 2)
                if not started:
                    wait_frames += 1
                    if rms > threshold:
                        speech_count += 1
                        preroll.append(data)
                        if speech_count >= min_speech_frames:
                            started = True
                            chunks = preroll[:]
                    else:
                        speech_count = 0
                        preroll = preroll[-2:]
                    if wait_frames >= max_wait_frames:
                        break  # 等待超时，没检测到语音
                else:
                    chunks.append(data)
                    if rms > threshold:
                        silence_count = 0
                    else:
                        silence_count += 1
                        if silence_count >= int(silence_sec / frame_ms):
                            break
                    if len(chunks) * frame_ms > max_sec:
                        break
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()

        if not started or not chunks:
            return None
        with wave.open(wav_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"".join(chunks))
        return wav_path

    def transcribe(self, path: str) -> str:
        """把 wav 转成文字。"""
        model = self._load_model()
        if model is None:
            return ""
        try:
            segments, _info = model.transcribe(path, language="zh", beam_size=5)
            return "".join(seg.text for seg in segments).strip()
        except Exception:
            return ""
