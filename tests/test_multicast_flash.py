"""Unit test untuk flash multicast OSBC (tanpa jaringan sungguhan)."""
import socket
import struct

import pytest

from steps import multicast_flash as mf


def test_build_data_packet_header():
    pkt = mf.build_data_packet(b"HALO", frame_index=3, session_id=9)
    assert len(pkt) == mf.DATA_HEADER_SIZE + 4
    magic, session, length, index = struct.unpack_from("<IIII", pkt)
    assert magic == mf.DATA_MAGIC
    assert (session, length, index) == (9, 4, 3)
    assert pkt[mf.DATA_HEADER_SIZE:] == b"HALO"


def test_parse_data_packet_roundtrip():
    info = mf.parse_data_packet(mf.build_data_packet(b"abc", frame_index=7))
    assert info["index"] == 7
    assert info["length"] == 3
    assert info["payload"] == b"abc"


def test_parse_data_packet_rejects_bad_magic():
    assert mf.parse_data_packet(b"NOPE" + b"\x00" * 16 + b"abc") is None
    assert mf.parse_data_packet(b"") is None


def test_frame_chunks_last_is_shorter():
    chunks = list(mf.frame_chunks(b"abcdefghi", frame_size=4))
    assert [c[0] for c in chunks] == [0, 1, 2]
    assert [c[1] for c in chunks] == [b"abcd", b"efgh", b"i"]


def test_firmware_info_hwnp():
    data = b"HWNP" + struct.pack(">I", 100) + b"\x00" * 40 + b"V5R022C10S164"
    info = mf.firmware_info(data)
    assert info["hw"] is True
    assert info["file_size"] == 100
    assert info["version"] == "V5R022C10S164"


def test_build_flash_control_packet_fields():
    info = {"hw": True, "file_size": 1000, "version": "V5R022C10S164", "version_num": 0}
    pkt = mf.build_flash_control_packet(info, frame_size=256)
    assert pkt[:4] == b"WAPP"
    assert pkt[-4:] == b"ENDC"
    assert struct.unpack_from("<I", pkt, mf.discovery.OFF_TOTAL_FRAMES)[0] == 4
    assert struct.unpack_from("<I", pkt, mf.discovery.OFF_FRAME_SIZE)[0] == 256


class FakeClock:
    def __init__(self):
        self.t = 0.0
    def time(self):
        return self.t
    def sleep(self, s):
        self.t += s


class FakeSocket:
    instances = []
    def __init__(self, *a):
        self.sent = []
        self.closed = False
        FakeSocket.instances.append(self)
    def setsockopt(self, *a):
        pass
    def bind(self, a):
        self.bound = a
    def settimeout(self, a):
        pass
    def sendto(self, data, addr):
        self.sent.append(data)
    def recvfrom(self, n):
        raise socket.timeout
    def close(self):
        self.closed = True


def test_flash_sends_all_frames(monkeypatch, tmp_path):
    fw = tmp_path / "fw.bin"
    fw.write_bytes(b"A" * 1000)
    monkeypatch.setattr(mf.socket, "socket", FakeSocket)
    FakeSocket.instances = []
    res = mf.flash(str(fw), frame_size=256, control_interval_ms=100,
                   data_interval_ms=60, tail=0.2, timeout=10,
                   source_ip="192.168.100.22", clock=FakeClock())
    assert res["sent"] == 4
    sock = FakeSocket.instances[0]
    data_pkts = [d for d in sock.sent if d[:4] == struct.pack("<I", mf.DATA_MAGIC)]
    assert len(data_pkts) == 4
    idx = [struct.unpack_from("<IIII", d)[3] for d in data_pkts]
    assert idx == [0, 1, 2, 3]
