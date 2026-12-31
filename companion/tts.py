"""语音播报：本地离线 VITS (sherpa-onnx)，不联网，快、稳定。"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time

logger = logging.getLogger(__name__)

MODEL_DIR = os.path.expanduser(
    os.environ.get("XIAOYAO_TTS_MODEL_DIR", "~/models/vits-zh-aishell3")
)

_MD_PATTERN = re.compile(r"[`*_~#>\[\]]+")
_EMOJI_PATTERN = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "]+",
    flags=re.UNICODE,
)


def _clean_text(text: str) -> str:
    """清理不适合离线 VITS 朗读的 Markdown 标记与 emoji。"""
    cleaned = _EMOJI_PATTERN.sub("", text)
    cleaned = _MD_PATTERN.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


class Speaker:
    def __init__(self, model_dir: str | None = None,
                 audio_device: str | None = None):
        self.model_dir = os.path.expanduser(model_dir) if model_dir else MODEL_DIR
        self.audio_device = (
            audio_device if audio_device is not None
            else os.environ.get("XIAOYAO_AUDIO_DEVICE")
        )
        self._engine = None
        self._sid = 0  # 女声
        self._lock = threading.Lock()
        self._sf = None
        self._load()

    def _load(self):
        try:
            import sherpa_onnx
            import soundfile as sf
            self._sf = sf
            self._engine = sherpa_onnx.OfflineTts(
                sherpa_onnx.OfflineTtsConfig(
                    model=sherpa_onnx.OfflineTtsModelConfig(
                        vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                            model=f"{self.model_dir}/vits-aishell3.int8.onnx",
                            lexicon=f"{self.model_dir}/lexicon.txt",
                            tokens=f"{self.model_dir}/tokens.txt",
                            data_dir=self.model_dir,
                        ),
                        num_threads=2,
                    ),
                    rule_fsts=(
                        f"{self.model_dir}/phone.fst,"
                        f"{self.model_dir}/date.fst,"
                        f"{self.model_dir}/number.fst"
                    ),
                )
            )
        except Exception as exc:
            logger.warning("初始化离线 TTS 引擎失败 (%s): %s", self.model_dir, exc)
            self._engine = None

    @staticmethod
    def _has_player() -> bool:
        return bool(shutil.which("paplay") or shutil.which("aplay"))

    def available(self) -> bool:
        return self._engine is not None and self._has_player()

    def speak(self, text: str, stop_event: threading.Event | None = None) -> bool:
        if self._engine is None or not text:
            return False
        cleaned = _clean_text(text)
        if not cleaned:
            return False
        if stop_event is not None and stop_event.is_set():
            return False
        with self._lock:
            if stop_event is not None and stop_event.is_set():
                return False
            tmp_wav: str | None = None
            try:
                audio = self._engine.generate(cleaned, sid=self._sid, speed=1.0)
                if stop_event is not None and stop_event.is_set():
                    return False
                if not getattr(audio, "samples", None) or len(audio.samples) == 0:
                    logger.warning("TTS 合成结果为空音频，跳过播报")
                    return False
                sample_rate = getattr(audio, "sample_rate", 16000) or 16000
                duration = len(audio.samples) / sample_rate
                timeout = max(30.0, duration + 15.0)

                tmp = tempfile.NamedTemporaryFile(
                    prefix="xiaoyao_tts_", suffix=".wav", delete=False
                )
                tmp_wav = tmp.name
                tmp.close()

                self._sf.write(tmp_wav, audio.samples, sample_rate)
                return self._play(
                    tmp_wav,
                    timeout=timeout,
                    audio_device=self.audio_device,
                    stop_event=stop_event,
                )
            except Exception as exc:
                logger.error("TTS 合成或播报失败: %s", exc)
                return False
            finally:
                if tmp_wav and os.path.exists(tmp_wav):
                    try:
                        os.unlink(tmp_wav)
                    except OSError:
                        pass

    @staticmethod
    def _stop_process(proc: subprocess.Popen) -> None:
        """安全终止播放子进程，超时则强杀，避免僵尸进程或残留播报。"""
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=0.5)
            return
        except Exception:
            pass
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=0.5)
        except Exception:
            pass

    @staticmethod
    def _play(wav: str, timeout: float = 30.0,
              audio_device: str | None = None,
              stop_event: threading.Event | None = None) -> bool:
        if audio_device:
            cmds = [
                ["aplay", "-q", "-D", audio_device, wav],
                ["paplay", wav],
            ]
        else:
            cmds = [
                ["paplay", wav],
                ["aplay", "-q", wav],
            ]

        for cmd in cmds:
            if stop_event is not None and stop_event.is_set():
                logger.info("播报已被取消，跳过播放 (cmd=%s)", cmd[0])
                return False
            try:
                proc = subprocess.Popen(
                    cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
            except FileNotFoundError:
                logger.debug("未找到音频播放器 %s，尝试回退", cmd[0])
                continue
            except Exception as exc:
                logger.warning("启动音频播放器失败 (cmd=%s): %s", cmd[0], exc)
                continue

            deadline = time.monotonic() + timeout
            try:
                while True:
                    rc = proc.poll()
                    if rc is not None:
                        break
                    if stop_event is not None and stop_event.is_set():
                        Speaker._stop_process(proc)
                        logger.info("音频播放已取消 (cmd=%s)", cmd[0])
                        return False
                    if time.monotonic() >= deadline:
                        Speaker._stop_process(proc)
                        logger.warning(
                            "音频播放超时 (%.1fs, cmd=%s)，停止播报避免重复",
                            timeout, cmd[0],
                        )
                        return False
                    time.sleep(0.05)
                if rc == 0:
                    return True
                logger.warning(
                    "音频播放失败 (cmd=%s, rc=%s)，尝试回退", cmd[0], rc
                )
                continue
            except Exception as exc:
                Speaker._stop_process(proc)
                logger.warning("音频播放异常 (cmd=%s): %s", cmd[0], exc)
                continue
        logger.error("所有音频播放器均不可用或播放失败")
        return False
