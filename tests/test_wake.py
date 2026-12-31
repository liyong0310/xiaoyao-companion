"""wake.py 离线单元测试：帧编解码、重同步/校验、握手 ACK、唤醒事件与断线重连。"""
from __future__ import annotations

import json
import struct
import threading
import time
from types import SimpleNamespace

import pytest

from companion import wake


class FakeSerialException(Exception):
    pass


class FakeSerial:
    def __init__(self, chunks: list[bytes | BaseException] | None = None):
        self._chunks = list(chunks or [])
        self.written: list[bytes] = []
        self.flushed = 0
        self.closed = False
        self.reset_called = 0
        self._lock = threading.Lock()

    def push(self, item: bytes | BaseException) -> None:
        with self._lock:
            self._chunks.append(item)

    @property
    def in_waiting(self) -> int:
        with self._lock:
            if not self._chunks:
                return 0
            head = self._chunks[0]
            if isinstance(head, BaseException):
                return 1
            return len(head)

    def read(self, n: int = 1) -> bytes:
        with self._lock:
            if not self._chunks:
                return b""
            head = self._chunks.pop(0)
            if isinstance(head, BaseException):
                raise head
            return head[:n]

    def write(self, data: bytes) -> int:
        self.written.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        self.flushed += 1

    def reset_input_buffer(self) -> None:
        self.reset_called += 1

    def close(self) -> None:
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def _make_fake_serial_module(factory):
    return SimpleNamespace(
        Serial=factory,
        SerialException=FakeSerialException,
        EIGHTBITS=8,
        PARITY_NONE="N",
        STOPBITS_ONE=1,
    )


def test_encode_and_parse_valid_frames():
    f1 = wake.encode_message(wake.MSG_HANDSHAKE, b"\x01\x02", msg_id=7)
    f2 = wake.encode_message(wake.MSG_EVENT, b'{"type":"aiui_event"}', msg_id=8)

    # 模拟垃圾前导 + 粘包 + 半包残留
    partial = f1[:4]
    buf = bytearray(b"\x00\x11\x22" + f1 + f2 + partial)
    frames = wake.parse_frames(buf)

    assert len(frames) == 2
    assert frames[0] == (wake.MSG_HANDSHAKE, 7, b"\x01\x02")
    assert frames[1] == (wake.MSG_EVENT, 8, b'{"type":"aiui_event"}')
    assert bytes(buf) == partial


def test_parse_resync_on_bad_checksum_fake_sync_and_huge_length():
    good = wake.encode_message(wake.MSG_HANDSHAKE, b"", msg_id=42)

    # 1) 假 SYNC + 错误 USER_ID (0x99)
    fake_user = bytes([wake.SYNC, 0x99, 0x01, 0x00, 0x00, 0x00, 0x00])
    # 2) 假 SYNC + 正确 USER_ID 但伪造超大长度 0xFFFF（曾经会导致永久卡死）
    huge_len = bytes([wake.SYNC, wake.USER_ID, wake.MSG_HANDSHAKE]) + struct.pack("<HH", 0xFFFF, 1)
    # 3) 校验和错误的帧，且其载荷内嵌一个合法真帧的前缀/后接合法真帧
    bad_cksum = bytearray(wake.encode_message(wake.MSG_HANDSHAKE, b"ab", msg_id=9))
    bad_cksum[-1] ^= 0xFF

    buf = bytearray(fake_user + huge_len + bytes(bad_cksum) + good)
    frames = wake.parse_frames(buf)

    assert frames == [(wake.MSG_HANDSHAKE, 42, b"")]
    assert len(buf) == 0


def test_listener_handshake_ack_and_wake_event(monkeypatch):
    fake_ser = FakeSerial()
    monkeypatch.setattr(
        wake, "serial", _make_fake_serial_module(lambda *a, **kw: fake_ser)
    )

    listener = wake.WakeListener(port="/dev/ttyFAKE", heartbeat_timeout=0)
    listener.open()
    try:
        # 发送握手帧 → 验证自动回复 ACK 且 flush
        hs = wake.encode_message(wake.MSG_HANDSHAKE, b"", msg_id=123)
        fake_ser.push(hs)

        deadline = time.monotonic() + 1.0
        while not fake_ser.written and time.monotonic() < deadline:
            time.sleep(0.01)

        assert len(fake_ser.written) == 1
        expected_ack = wake.encode_message(wake.MSG_ACK, bytes([0xA5, 0x00, 0x00, 0x00]), 123)
        assert fake_ser.written[0] == expected_ack
        assert fake_ser.flushed >= 1

        # 发送唤醒事件帧 → 验证 wait_for_wake 返回副本
        payload = json.dumps({
            "type": "aiui_event",
            "content": {"info": json.dumps({"ivw": {"keyword": "xiao3 yao4", "angle": 90}})},
        }).encode("utf-8")
        ev = wake.encode_message(wake.MSG_EVENT, payload, msg_id=124)
        # 故意拆成两片测试半包拼接
        fake_ser.push(ev[:10])
        fake_ser.push(ev[10:])

        info = listener.wait_for_wake(timeout=1.0, clear_first=False)
        assert info == {"keyword": "xiao3 yao4", "angle": 90}
        # 修改返回副本不影响内部状态
        info["angle"] = 0
        assert listener._wake_info["angle"] == 90
    finally:
        listener.close()
    assert fake_ser.closed


def test_listener_reconnects_on_serial_error_and_heartbeat_timeout(monkeypatch):
    created: list[FakeSerial] = []

    def factory(*a, **kw):
        s = FakeSerial()
        created.append(s)
        return s

    monkeypatch.setattr(wake, "serial", _make_fake_serial_module(factory))

    listener = wake.WakeListener(
        port="/dev/ttyFAKE", heartbeat_timeout=0.12, reconnect_interval=0.02
    )
    listener.open()
    try:
        assert len(created) == 1
        # 触发串口读取异常 → 应自动重连
        created[0].push(FakeSerialException("USB -71 disconnected"))

        deadline = time.monotonic() + 1.0
        while len(created) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(created) >= 2
        assert created[0].closed

        # 静默无帧超过 heartbeat_timeout → 应再次触发重连
        before = len(created)
        deadline = time.monotonic() + 1.0
        while len(created) <= before and time.monotonic() < deadline:
            time.sleep(0.02)
        assert len(created) > before
    finally:
        listener.close()


def test_wait_for_wake_clear_first_false_preserves_event_between_polls():
    listener = wake.WakeListener(port="/dev/ttyFAKE")
    listener._wake_info = {"keyword": "xiao3 yao4"}

    # 第一次轮询超时，不应清空随后到来的唤醒事件
    assert listener.wait_for_wake(timeout=0.01, clear_first=False) is None
    listener._wake_event.set()
    info = listener.wait_for_wake(timeout=0.05, clear_first=False)
    assert info == {"keyword": "xiao3 yao4"}
    # 消费后事件被清空
    assert listener.wait_for_wake(timeout=0.01, clear_first=False) is None
    # 两次轮询之间到来的事件不会丢失
    listener._wake_event.set()
    assert listener.wait_for_wake(timeout=0.05, clear_first=False) == {
        "keyword": "xiao3 yao4"
    }


def test_close_stops_reconnecting_promptly(monkeypatch):
    def always_fail(*a, **kw):
        raise FakeSerialException("device missing")

    monkeypatch.setattr(wake, "serial", _make_fake_serial_module(always_fail))

    listener = wake.WakeListener(
        port="/dev/ttyMISSING", open_timeout=0.08, reconnect_interval=0.02
    )
    with pytest.raises(TimeoutError):
        listener.open()
    assert listener._running is False


def test_set_wakeword_writes_and_flushes(monkeypatch):
    fake_ser = FakeSerial([b"OK"])
    monkeypatch.setattr(
        wake, "serial", _make_fake_serial_module(lambda *a, **kw: fake_ser)
    )
    wake.set_wakeword(port="/dev/ttyFAKE", wake_word="xiao3 yao4", threshold="850")
    assert len(fake_ser.written) == 1
    assert fake_ser.flushed == 1
    assert fake_ser.closed
    frames = wake.parse_frames(bytearray(fake_ser.written[0]))
    assert len(frames) == 1
    msg_type, _, payload = frames[0]
    assert msg_type == wake.MSG_CMD
    body = json.loads(payload.decode("utf-8"))
    assert body["content"] == {"keyword": "xiao3 yao4", "threshold": "850"}
