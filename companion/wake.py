"""M260C 麦克风阵列唤醒：串口握手 + 配置唤醒词 + 监听唤醒事件。"""
from __future__ import annotations

import json
import struct
import threading
import time

import serial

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


def _checksum(data: bytes) -> int:
    return ((~sum(data)) + 1) & 0xFF


def encode_message(msg_type: int, payload: bytes = b"", msg_id: int = 0) -> bytes:
    n = len(payload)
    msg = bytearray(7 + n + 1)
    msg[0] = SYNC
    msg[1] = USER_ID
    msg[2] = msg_type
    msg[3:5] = struct.pack("<H", n)
    msg[5:7] = struct.pack("<H", msg_id)
    msg[7:7 + n] = payload
    msg[7 + n] = _checksum(msg[:7 + n])
    return bytes(msg)


def set_wakeword(port: str = SERIAL_PORT, wake_word: str = WAKE_WORD,
                 threshold: str = THRESHOLD) -> None:
    """配置唤醒词（M260C 收到后会自动重启生效）。"""
    cmd = json.dumps(
        {"type": "wakeup_keywords",
         "content": {"keyword": wake_word, "threshold": threshold}},
        ensure_ascii=False,
    )
    with serial.Serial(port, BAUD, timeout=2) as ser:
        ser.write(encode_message(MSG_CMD, cmd.encode("utf-8")))
    print(f"唤醒词已发送：【{wake_word}】 灵敏度={threshold}")


class WakeListener:
    """监听 M260C 串口：后台线程持续读串口 + 自动握手确认 + 检测唤醒事件。

    串口读取必须常驻后台持续跑：聊天期间 M260C 会持续发握手帧，若不 ACK，
    M260C 会认为连接断开、之后不再响应唤醒词。
    """

    def __init__(self, port: str = SERIAL_PORT):
        self.port = port
        self._ser = None
        self._lock = threading.Lock()
        self._wake_event = threading.Event()
        self._wake_info: dict = {}
        self._running = False
        self._thread = None

    def open(self) -> None:
        self._reconnect()
        self._running = True
        self._thread = threading.Thread(target=self._read_loop, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._running = False
        if self._ser:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None

    def _reconnect(self) -> None:
        """打开串口；USB 掉线时循环重试直到设备恢复。"""
        if self._ser:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None
        while True:
            try:
                self._ser = serial.Serial(
                    self.port, BAUD, timeout=0.1,
                    bytesize=serial.EIGHTBITS,
                    parity=serial.PARITY_NONE,
                    stopbits=serial.STOPBITS_ONE,
                )
                self._ser.reset_input_buffer()
                return
            except (OSError, serial.SerialException):
                time.sleep(1)

    def _read_loop(self) -> None:
        """后台线程：持续读串口，ACK 握手，检测唤醒事件置位。"""
        buf = b""
        while self._running:
            try:
                if self._ser and self._ser.in_waiting:
                    buf += self._ser.read(self._ser.in_waiting)

                while len(buf) >= 7:
                    pos = buf.find(bytes([SYNC]))
                    if pos < 0:
                        buf = b""
                        break
                    if pos > 0:
                        buf = buf[pos:]
                    if len(buf) < 7:
                        break
                    n = struct.unpack("<H", buf[3:5])[0]
                    total = 7 + n + 1
                    if len(buf) < total:
                        break
                    frame = buf[:total]
                    buf = buf[total:]

                    msg_type = frame[2]
                    if msg_type == MSG_HANDSHAKE:
                        # 握手帧 → 回复确认（含 flush）
                        msg_id = struct.unpack("<H", frame[5:7])[0]
                        ack = encode_message(MSG_ACK, bytes([0xA5, 0x00, 0x00, 0x00]), msg_id)
                        with self._lock:
                            try:
                                self._ser.write(ack)
                                self._ser.flush()
                            except Exception:
                                pass
                    elif msg_type == MSG_EVENT:
                        # 事件帧 → 解析唤醒信息
                        try:
                            obj = json.loads(frame[7:7 + n].decode("utf-8"))
                            if obj.get("type") == "aiui_event":
                                self._wake_info = json.loads(obj["content"]["info"]).get("ivw", {})
                                self._wake_event.set()
                        except Exception:
                            pass
            except (OSError, serial.SerialException):
                # 串口掉线 → 重连
                self._reconnect()
                buf = b""
            time.sleep(0.01)

    def wait_for_wake(self, timeout: float | None = None) -> dict | None:
        """等待唤醒事件；返回唤醒信息 dict，超时返回 None。"""
        self._wake_event.clear()
        if self._wake_event.wait(timeout):
            return self._wake_info
        return None


if __name__ == "__main__":
    set_wakeword()
