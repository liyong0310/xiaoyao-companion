"""M260C 麦克风阵列唤醒：串口握手 + 配置唤醒词 + 监听唤醒事件。"""
from __future__ import annotations

import json
import logging
import struct
import threading
import time

try:
    import serial
except ImportError:  # 允许无硬件/无 pyserial 环境导入（文字模式或单元测试）
    serial = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

SERIAL_PORT = "/dev/ttyACM0"
BAUD = 115200
WAKE_WORD = "xiao3 yao4 xiao3 yao4"  # 小药小药
THRESHOLD = "900"

SYNC = 0xA5
USER_ID = 0x01
MSG_HANDSHAKE = 0x01   # M260C → Jetson 握手帧
MSG_EVENT = 0x04       # M260C → Jetson 事件（唤醒）
MSG_CMD = 0x05         # Jetson → M260C 命令
MSG_ACK = 0xFF         # Jetson → M260C 握手确认

MAX_PAYLOAD_LEN = 4096
MAX_BUF_LEN = 16384
HEARTBEAT_TIMEOUT_SEC = 30.0


def _serial_exceptions() -> tuple[type[BaseException], ...]:
    if serial is not None and hasattr(serial, "SerialException"):
        return (OSError, serial.SerialException)
    return (OSError,)


def _checksum(data: bytes) -> int:
    return ((~sum(data)) + 1) & 0xFF


def encode_message(msg_type: int, payload: bytes = b"", msg_id: int = 0) -> bytes:
    n = len(payload)
    if n > 0xFFFF:
        raise ValueError(f"载荷长度超出协议上限: {n}")
    msg = bytearray(7 + n + 1)
    msg[0] = SYNC
    msg[1] = USER_ID
    msg[2] = msg_type
    msg[3:5] = struct.pack("<H", n)
    msg[5:7] = struct.pack("<H", msg_id & 0xFFFF)
    msg[7:7 + n] = payload
    msg[7 + n] = _checksum(msg[:7 + n])
    return bytes(msg)


def parse_frames(buf: bytearray) -> list[tuple[int, int, bytes]]:
    """从串口字节缓冲中就地提取所有通过校验的完整帧。

    若遇到伪造 SYNC、非法 USER_ID、超长载荷或校验失败，仅跳过 1 字节继续重同步，
    防止单次噪声导致后续帧长期失步。
    """
    frames: list[tuple[int, int, bytes]] = []
    while len(buf) >= 7:
        pos = buf.find(SYNC)
        if pos < 0:
            buf.clear()
            break
        if pos > 0:
            del buf[:pos]
        if len(buf) < 7:
            break

        if buf[1] != USER_ID:
            logger.debug("串口帧 USER_ID 不匹配 (0x%02X)，跳过 1 字节重同步", buf[1])
            del buf[:1]
            continue

        n = struct.unpack("<H", buf[3:5])[0]
        if n > MAX_PAYLOAD_LEN:
            logger.warning("串口帧载荷长度异常 (%d > %d)，跳过 1 字节重同步", n, MAX_PAYLOAD_LEN)
            del buf[:1]
            continue

        total = 7 + n + 1
        if len(buf) < total:
            break

        frame = bytes(buf[:total])
        expected = _checksum(frame[:-1])
        if frame[-1] != expected:
            logger.warning(
                "串口帧校验失败 (got=0x%02X, expected=0x%02X)，跳过 1 字节重同步",
                frame[-1], expected,
            )
            del buf[:1]
            continue

        del buf[:total]
        msg_type = frame[2]
        msg_id = struct.unpack("<H", frame[5:7])[0]
        payload = frame[7:7 + n]
        frames.append((msg_type, msg_id, payload))

    if len(buf) > MAX_BUF_LEN:
        logger.warning("串口缓冲超出上限 (%d)，截断旧字节", len(buf))
        del buf[:-MAX_BUF_LEN]

    return frames


def set_wakeword(port: str = SERIAL_PORT, wake_word: str = WAKE_WORD,
                 threshold: str = THRESHOLD) -> None:
    """配置唤醒词（M260C 收到后会自动重启生效）。"""
    if serial is None:
        raise RuntimeError("缺少 pyserial 依赖，请先安装 pyserial")
    cmd = json.dumps(
        {"type": "wakeup_keywords",
         "content": {"keyword": wake_word, "threshold": threshold}},
        ensure_ascii=False,
    )
    with serial.Serial(port, BAUD, timeout=2) as ser:
        ser.write(encode_message(MSG_CMD, cmd.encode("utf-8")))
        ser.flush()
        try:
            resp = ser.read(64)
            if resp:
                logger.info("M260C 唤醒词配置响应: %d 字节", len(resp))
        except _serial_exceptions() as exc:
            logger.warning("读取唤醒词配置响应失败: %s", exc)
    print(f"唤醒词已发送：【{wake_word}】 灵敏度={threshold}")


class WakeListener:
    """监听 M260C 串口：后台线程持续读串口 + 自动握手确认 + 检测唤醒事件。

    串口读取必须常驻后台持续跑：聊天期间 M260C 会持续发握手帧，若不 ACK，
    M260C 会认为连接断开、之后不再响应唤醒词。
    """

    def __init__(self, port: str = SERIAL_PORT,
                 heartbeat_timeout: float = HEARTBEAT_TIMEOUT_SEC,
                 open_timeout: float | None = None,
                 reconnect_interval: float = 1.0):
        self.port = port
        self.heartbeat_timeout = heartbeat_timeout
        self.open_timeout = open_timeout
        self.reconnect_interval = reconnect_interval
        self._ser = None
        self._lock = threading.Lock()       # 保护串口对象并发访问
        self._info_lock = threading.Lock()  # 保护 _wake_info 读写
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()
        self._wake_info: dict = {}
        self._running = False
        self._thread: threading.Thread | None = None
        self._last_rx = time.monotonic()

    def open(self) -> None:
        if serial is None:
            raise RuntimeError("缺少 pyserial 依赖，请先安装 pyserial")
        self._stop_event.clear()
        self._running = True
        deadline = (
            time.monotonic() + self.open_timeout
            if self.open_timeout is not None else None
        )
        if not self._reconnect(deadline=deadline):
            self._running = False
            raise TimeoutError(f"无法打开串口 {self.port}")
        self._last_rx = time.monotonic()
        self._thread = threading.Thread(
            target=self._read_loop, name="m260c-wake", daemon=True
        )
        self._thread.start()

    def close(self) -> None:
        self._running = False
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._thread = None
        self._close_serial()

    def _close_serial(self) -> None:
        with self._lock:
            if self._ser is not None:
                try:
                    self._ser.close()
                except Exception as exc:
                    logger.debug("关闭串口异常: %s", exc)
                self._ser = None

    def _reconnect(self, deadline: float | None = None) -> bool:
        """打开串口；USB 掉线时循环重试直到设备恢复、停止或超时。"""
        self._close_serial()
        ser_errors = _serial_exceptions()
        warned = False
        while self._running and not self._stop_event.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                return False
            try:
                ser = serial.Serial(
                    self.port, BAUD, timeout=0.1,
                    bytesize=serial.EIGHTBITS,
                    parity=serial.PARITY_NONE,
                    stopbits=serial.STOPBITS_ONE,
                )
                ser.reset_input_buffer()
                with self._lock:
                    if not self._running or self._stop_event.is_set():
                        try:
                            ser.close()
                        except Exception:
                            pass
                        return False
                    self._ser = ser
                self._last_rx = time.monotonic()
                if warned:
                    logger.info("串口 %s 已恢复连接", self.port)
                return True
            except ser_errors as exc:
                if not warned:
                    logger.warning("打开串口 %s 失败，等待重连: %s", self.port, exc)
                    warned = True
                wait_sec = self.reconnect_interval
                if deadline is not None:
                    remain = deadline - time.monotonic()
                    if remain <= 0:
                        return False
                    wait_sec = min(wait_sec, remain)
                self._stop_event.wait(wait_sec)
        return False

    def _handle_frame(self, msg_type: int, msg_id: int, payload: bytes) -> None:
        if msg_type == MSG_HANDSHAKE:
            ack = encode_message(MSG_ACK, bytes([0xA5, 0x00, 0x00, 0x00]), msg_id)
            with self._lock:
                if self._ser is None:
                    raise OSError("串口未打开，无法发送握手 ACK")
                self._ser.write(ack)
                self._ser.flush()
        elif msg_type == MSG_EVENT:
            try:
                obj = json.loads(payload.decode("utf-8"))
                if obj.get("type") == "aiui_event":
                    info_raw = obj.get("content", {}).get("info", "{}")
                    info_obj = json.loads(info_raw) if isinstance(info_raw, str) else info_raw
                    ivw = info_obj.get("ivw", {}) if isinstance(info_obj, dict) else {}
                    with self._info_lock:
                        self._wake_info = ivw
                    self._wake_event.set()
            except Exception as exc:
                logger.warning("解析唤醒事件帧失败: %s", exc)

    def _read_loop(self) -> None:
        """后台线程：持续读串口，ACK 握手，检测唤醒事件置位。"""
        buf = bytearray()
        ser_errors = _serial_exceptions()
        while self._running and not self._stop_event.is_set():
            try:
                chunk = b""
                with self._lock:
                    ser = self._ser
                    if ser is None:
                        raise OSError("串口句柄已断开")
                    waiting = ser.in_waiting
                    if waiting:
                        chunk = ser.read(waiting)

                if chunk:
                    buf.extend(chunk)
                    for msg_type, msg_id, payload in parse_frames(buf):
                        self._last_rx = time.monotonic()
                        self._handle_frame(msg_type, msg_id, payload)
                elif (
                    self.heartbeat_timeout > 0
                    and (time.monotonic() - self._last_rx) > self.heartbeat_timeout
                ):
                    logger.warning(
                        "串口 %s 超过 %.1fs 未收到有效帧，触发重连",
                        self.port, self.heartbeat_timeout,
                    )
                    buf.clear()
                    self._reconnect()
                    continue
            except ser_errors as exc:
                if not self._running or self._stop_event.is_set():
                    break
                logger.warning("串口读取/写入异常，准备重连: %s", exc)
                buf.clear()
                self._reconnect()
                continue
            except Exception as exc:
                if not self._running or self._stop_event.is_set():
                    break
                logger.exception("串口监听线程发生未预期异常: %s", exc)
                buf.clear()
                self._stop_event.wait(0.2)
                continue
            self._stop_event.wait(0.01)

    def clear_wake(self) -> None:
        """显式清除挂起的唤醒标志。"""
        self._wake_event.clear()

    def wait_for_wake(self, timeout: float | None = None,
                      clear_first: bool = True) -> dict | None:
        """等待唤醒事件；返回唤醒信息 dict 副本，超时返回 None。"""
        if clear_first:
            self._wake_event.clear()
        if self._wake_event.wait(timeout):
            self._wake_event.clear()
            with self._info_lock:
                return dict(self._wake_info)
        return None


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    set_wakeword()
