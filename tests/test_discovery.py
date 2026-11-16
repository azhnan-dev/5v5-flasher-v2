"""Unit test untuk penemuan ONT via multicast (tanpa jaringan sungguhan)."""
import socket
import struct

import pytest

from steps import discovery


# --- Packet ----------------------------------------------------------------
def test_build_packet_size_and_magic():
    pkt = discovery.build_control_packet()
    assert len(pkt) == discovery.PACKET_SIZE == 244
    assert pkt[:4] == b"WAPP"
    assert pkt[-4:] == b"ENDC"


def test_build_packet_fields():
    pkt = discovery.build_control_packet(version="1.1", frames=7, frame_size=512)
    assert pkt[discovery.OFF_VERSION_STR:discovery.OFF_VERSION_STR + 3] == b"1.1"
    assert pkt[discovery.OFF_DESCRIPTION:discovery.OFF_DESCRIPTION + 5] == b"This "
    assert struct.unpack_from("<I", pkt, discovery.OFF_TOTAL_FRAMES)[0] == 7
    assert struct.unpack_from("<I", pkt, discovery.OFF_FRAME_SIZE)[0] == 512


def test_parse_packet_roundtrip():
    info = discovery.parse_packet(discovery.build_control_packet(version="R022"))
    assert info["version"] == "R022"
    assert info["description"] == discovery.DESCRIPTION.decode()
    assert info["frames"] == 0
    assert info["frame_size"] == 0


def test_parse_packet_rejects_bad_magic():
    assert discovery.parse_packet(b"NOPE" + b"\x00" * 240 + b"ENDC") is None
    assert discovery.parse_packet(b"WAPP" + b"\x00" * 240 + b"NOPE") is None
    assert discovery.parse_packet(b"") is None


def test_parse_reply_extracts_ip_mac():
    payload = bytearray(discovery.build_control_packet())
    text = b"192.168.18.1 00:11:22:33:44:55".ljust(0x48, b"\x00")
    payload[0x4:0x4 + len(text)] = text  # area sebelum versi tidak dipakai parse
    info = discovery.parse_reply(bytes(payload))
    assert info["ip"] == "192.168.18.1"
    assert info["mac"] == "00:11:22:33:44:55"


# --- IP lokal --------------------------------------------------------------
def test_preferred_source_ip_prioritizes_192_168():
    ips = ["10.0.0.5", "172.16.0.2", "192.168.18.2"]
    assert discovery.preferred_source_ip(ips) == "192.168.18.2"


def test_preferred_source_ip_fallback_private_then_first():
    assert discovery.preferred_source_ip(["10.1.2.3", "172.20.0.9"]) == "10.1.2.3"
    assert discovery.preferred_source_ip(["8.8.8.8", "1.1.1.1"]) == "8.8.8.8"
    assert discovery.preferred_source_ip([]) is None


# --- Discovery dengan socket palsu ----------------------------------------
class FakeClock:
    def __init__(self, step=1.0):
        self.t = 0.0
        self.step = step

    def time(self):
        self.t += self.step
        return self.t

    def sleep(self, _):
        pass


class FakeDiscoverSocket:
    """Merekam sendto, lalu mengembalikan satu balasan ONT."""

    instances = []

    def __init__(self, *args):
        self.sent = []
        self.closed = False
        self.opts = []
        self.replies = list(self.__class__.replies)
        FakeDiscoverSocket.instances.append(self)

    def setsockopt(self, *a):
        self.opts.append(a)

    def bind(self, addr):
        self.bound = addr

    def settimeout(self, _):
        pass

    def sendto(self, data, addr):
        self.sent.append((data, addr))

    def recvfrom(self, _):
        if self.replies:
            return self.replies.pop(0)
        raise socket.timeout

    def close(self):
        self.closed = True


def test_discover_sends_probe_and_collects_device(monkeypatch):
    reply = bytearray(discovery.build_control_packet())
    text = b"192.168.18.1 00:11:22:33:44:55".ljust(0x48, b"\x00")
    reply[0x4:0x4 + len(text)] = text

    FakeDiscoverSocket.replies = [(bytes(reply), ("192.168.18.1", 9999))]
    FakeDiscoverSocket.instances = []
    monkeypatch.setattr(discovery.socket, "socket", FakeDiscoverSocket)

    found = discovery.discover(timeout=2, interval_ms=100,
                               source_ip="192.168.18.2",
                               clock=FakeClock(step=0.3))

    assert len(found) == 1
    assert found[0]["ip"] == "192.168.18.1"
    assert found[0]["mac"] == "00:11:22:33:44:55"

    sock = FakeDiscoverSocket.instances[0]
    assert sock.closed
    assert sock.bound == ("192.168.18.2", 0)
    assert sock.sent
    assert sock.sent[0][1] == (discovery.DEFAULT_MULTICAST_IP,
                               discovery.DEFAULT_PORT)
    assert sock.sent[0][0][:4] == b"WAPP"


def test_discover_deduplicates(monkeypatch):
    reply = bytearray(discovery.build_control_packet())
    text = b"192.168.18.1 00:11:22:33:44:55".ljust(0x48, b"\x00")
    reply[0x4:0x4 + len(text)] = text

    FakeDiscoverSocket.replies = [
        (bytes(reply), ("192.168.18.1", 1)),
        (bytes(reply), ("192.168.18.1", 2)),
    ]
    FakeDiscoverSocket.instances = []
    monkeypatch.setattr(discovery.socket, "socket", FakeDiscoverSocket)

    found = discovery.discover(timeout=2, interval_ms=100,
                               source_ip="192.168.18.2",
                               clock=FakeClock(step=0.3))
    assert len(found) == 1


def test_discover_ignores_non_protocol_packets(monkeypatch):
    FakeDiscoverSocket.replies = [(b"random noise", ("1.2.3.4", 1))]
    FakeDiscoverSocket.instances = []
    monkeypatch.setattr(discovery.socket, "socket", FakeDiscoverSocket)

    found = discovery.discover(timeout=1, interval_ms=100,
                               source_ip="192.168.18.2",
                               clock=FakeClock(step=0.3))
    assert found == []
