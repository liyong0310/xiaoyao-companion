"""语音识别：arecord 录音（含 VAD 自动起停）+ faster-whisper 本地转文字。"""
from __future__ import annotations

from array import array
from collections import deque
import logging
import math
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave

logger = logging.getLogger(__name__)

DEFAULT_DEVICE = "plughw:2,0"
MODEL_RETRY_COOLDOWN_SEC = 60.0


def _pcm16_rms(data: bytes) -> float:
    """计算 16-bit 小端 PCM 字节流的 RMS，兼容 Python 3.13+（不依赖 audioop）。"""
    usable = len(data) & ~1
    if usable == 0:
        return 0.0
    samples = array("h")
    samples.frombytes(data[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    mean_sq = sum(s * s for s in samples) / len(samples)
    return math.sqrt(mean_sq)


def _find_xfm_device(arecord_bin: str | None = None) -> str:
    """自动查找 XFM-DP（M260C 麦克风）的 ALSA 卡号，返回如 'plughw:4,0'。"""
    exe = arecord_bin or shutil.which("arecord")
    if not exe:
        return DEFAULT_DEVICE
    try:
        out = subprocess.check_output(
            [exe, "-l"], text=True, stderr=subprocess.DEVNULL, timeout=5
        )
        for line in out.splitlines():
            if "XFM" in line.upper():
                m = re.search(r"card\s+(\d+)", line)
                if m:
                    return f"plughw:{m.group(1)},0"
    except Exception as exc:
        logger.warning("探测 XFM 录音设备失败，回退默认设备 %s: %s", DEFAULT_DEVICE, exc)
    return DEFAULT_DEVICE


def _read_exact(stream, size: int, timeout_sec: float,
                stop_event: threading.Event | None = None) -> tuple[bytes, bool]:
    """从音频流读取 size 字节；POSIX 真实管道使用 select 防止 USB 掉线阻塞死锁。

    返回 (data, timed_out)。若流结束（EOF），data 长度可能小于 size。
    传入 stop_event 时每 0.1s 检查一次取消标志，便于及时打断 listen。
    """
    fd: int | None = None
    if os.name != "nt":
        fileno_fn = getattr(stream, "fileno", None)
        if callable(fileno_fn):
            try:
                candidate = fileno_fn()
                if isinstance(candidate, int) and candidate >= 0:
                    fd = candidate
            except Exception:
                fd = None

    buf = bytearray()
    if fd is not None:
        deadline = time.monotonic() + timeout_sec
        while len(buf) < size:
            if stop_event is not None and stop_event.is_set():
                return bytes(buf), False
            remain = deadline - time.monotonic()
            if remain <= 0:
                return bytes(buf), True
            if stop_event is None:
                ready, _, _ = select.select([fd], [], [], remain)
                if not ready:
                    return bytes(buf), True
            else:
                ready, _, _ = select.select([fd], [], [], min(remain, 0.1))
                if not ready:
                    continue
            chunk = os.read(fd, size - len(buf))
            if not chunk:
                break
            buf.extend(chunk)
        return bytes(buf), False

    while len(buf) < size:
        if stop_event is not None and stop_event.is_set():
            return bytes(buf), False
        chunk = stream.read(size - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf), False


def _cleanup_proc(proc: subprocess.Popen, wait_timeout: float = 3.0) -> int | None:
    """安全终止子进程并回收，防止僵尸进程与管道 fd 泄漏。"""
    rc = proc.poll()
    if rc is None:
        try:
            proc.terminate()
            rc = proc.wait(timeout=wait_timeout)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                rc = proc.wait(timeout=wait_timeout)
            except Exception:
                rc = proc.poll()

    for pipe in (proc.stdout, proc.stderr):
        if pipe is not None:
            try:
                pipe.close()
            except Exception:
                pass
    return rc


class SpeechRecognizer:
    def __init__(self, model_path: str = "~/models/faster-whisper-small",
                 device: str | None = None,
                 error_backoff: float = 0.5):
        self.model_path = os.path.expanduser(model_path)
        self._arecord = shutil.which("arecord")
        self._auto_device = device is None
        self.device = device or _find_xfm_device(self._arecord)
        self._model = None
        self._model_retry_after = 0.0
        self._proc: subprocess.Popen | None = None
        self._error_backoff = error_backoff
        self._consecutive_failures = 0

    def available(self) -> bool:
        return self._arecord is not None

    def model_ready(self) -> bool:
        return os.path.exists(os.path.join(self.model_path, "model.bin"))

    def _load_model(self):
        if self._model is not None:
            return self._model
        now = time.monotonic()
        if now < self._model_retry_after:
            return None
        try:
            from faster_whisper import WhisperModel
            self._model = WhisperModel(self.model_path, device="cpu", compute_type="int8")
            self._model_retry_after = 0.0
        except Exception as exc:
            logger.error("加载 faster-whisper 模型失败 (%s): %s", self.model_path, exc)
            self._model = None
            self._model_retry_after = now + MODEL_RETRY_COOLDOWN_SEC
        return self._model

    def start(self, path: str) -> None:
        """手动开始录音（后台）。"""
        if not self._arecord:
            raise RuntimeError("系统未找到 arecord，请先安装 alsa-utils")
        if self._proc is not None:
            self.stop()
        cmd = [self._arecord, "-q", "-D", self.device, "-f", "S16_LE",
               "-r", "16000", "-c", "1", path]
        self._proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )

    def stop(self) -> None:
        """手动停止录音。"""
        if self._proc is not None:
            _cleanup_proc(self._proc, wait_timeout=5.0)
            self._proc = None

    def _handle_device_failure(self, detail: str) -> None:
        self._consecutive_failures += 1
        logger.warning(
            "录音设备 %s 异常（连续 %d 次）: %s",
            self.device, self._consecutive_failures, detail,
        )
        if self._auto_device:
            new_dev = _find_xfm_device(self._arecord)
            if new_dev != self.device:
                logger.info("重新探测到录音设备变更: %s -> %s", self.device, new_dev)
                self.device = new_dev
        if self._error_backoff > 0:
            delay = min(self._error_backoff * self._consecutive_failures, 2.0)
            time.sleep(delay)

    def listen(self, wav_path: str | None = None,
               threshold: int = 1500, silence_sec: float = 0.8,
               max_sec: float = 20.0, max_wait_sec: float = 10.0,
               read_timeout_sec: float = 3.0,
               stop_event: threading.Event | None = None) -> str | None:
        """VAD 自动录音：等待语音（最长 max_wait_sec 秒），检测到连续语音后开始，
        静音 silence_sec 秒结束。没检测到语音返回 None。
        stop_event 置位时尽快结束并返回 None，不记为设备故障。"""
        if not self._arecord:
            logger.error("系统未找到 arecord，无法录音")
            return None
        if stop_event is not None and stop_event.is_set():
            return None

        rate = 16000
        frame_ms = 0.1
        frame_bytes = int(rate * 2 * frame_ms)  # 每帧 100ms，16bit 单声道
        warmup_frames = 5        # 跳过前 0.5 秒（arecord 启动瞬态）
        min_speech_frames = 4    # 至少连续 0.4 秒语音才算开始说话（防底噪误触发）
        max_wait_frames = max(1, int(round(max_wait_sec / frame_ms)))
        silence_frames = max(1, int(round(silence_sec / frame_ms)))

        try:
            proc = subprocess.Popen(
                [self._arecord, "-q", "-D", self.device, "-t", "raw",
                 "-f", "S16_LE", "-r", str(rate), "-c", "1"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
            )
        except OSError as exc:
            self._handle_device_failure(str(exc))
            return None

        preroll: deque[bytes] = deque(maxlen=2)  # 真正保存最近 200ms 静音前置缓冲
        speech_buf: list[bytes] = []
        chunks: list[bytes] = []
        silence_count = 0
        started = False
        idx = 0
        wait_frames = 0
        timed_out = False
        cancelled = False
        read_any_frame = False
        stderr_snippet = ""

        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    cancelled = True
                    break
                data, timed_out = _read_exact(
                    proc.stdout, frame_bytes, read_timeout_sec,
                    stop_event=stop_event,
                )
                if stop_event is not None and stop_event.is_set():
                    cancelled = True
                    break
                if timed_out:
                    break
                if not data:
                    break
                read_any_frame = True
                if len(data) < 2:
                    break
                if len(data) % 2 != 0:
                    data = data[:-1]

                idx += 1
                if idx <= warmup_frames:
                    continue

                rms = _pcm16_rms(data)
                if not started:
                    wait_frames += 1
                    if rms > threshold:
                        speech_buf.append(data)
                        if len(speech_buf) >= min_speech_frames:
                            started = True
                            chunks = list(preroll) + speech_buf
                            speech_buf.clear()
                    else:
                        if speech_buf:
                            speech_buf.clear()
                        preroll.append(data)
                    if wait_frames >= max_wait_frames:
                        break
                else:
                    chunks.append(data)
                    if rms > threshold:
                        silence_count = 0
                    else:
                        silence_count += 1
                        if silence_count >= silence_frames:
                            break
                    if len(chunks) * frame_ms >= max_sec:
                        break
        finally:
            if (
                not read_any_frame
                and not cancelled
                and proc.stderr is not None
                and proc.poll() is not None
            ):
                try:
                    stderr_snippet = proc.stderr.read(512).decode("utf-8", errors="ignore").strip()
                except Exception:
                    stderr_snippet = ""
            rc = _cleanup_proc(proc, wait_timeout=0.5 if cancelled else 3.0)

        if cancelled:
            return None
        if timed_out:
            self._handle_device_failure(f"读取音频流超过 {read_timeout_sec}s 无数据")
            return None
        if not read_any_frame:
            detail = stderr_snippet or f"arecord 立即退出 (rc={rc})"
            self._handle_device_failure(detail)
            return None

        self._consecutive_failures = 0

        if not started or not chunks:
            return None

        out_path = wav_path
        if out_path is None:
            tmp = tempfile.NamedTemporaryFile(
                prefix="xiaoyao_asr_", suffix=".wav", delete=False
            )
            out_path = tmp.name
            tmp.close()

        with wave.open(out_path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(b"".join(chunks))
        return out_path

    def transcribe(self, path: str) -> str:
        """把 wav 转成文字。"""
        model = self._load_model()
        if model is None:
            return ""
        try:
            segments, _info = model.transcribe(path, language="zh", beam_size=5)
            return "".join(seg.text for seg in segments).strip()
        except Exception as exc:
            logger.error("语音转写失败 (%s): %s", path, exc)
            return ""
