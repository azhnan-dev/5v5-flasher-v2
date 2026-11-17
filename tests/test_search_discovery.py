"""Test untuk default protokol & pengiriman ganda (multicast + broadcast).

Fokus pada perbaikan `search`: nilai asli dari biner (224.0.0.99:6877) dan
fakta bahwa CtlPacketSender melakukan broadcast ke 255.255.255.255.
"""
import socket

from steps import discovery


class FakeClock:
    def __init__(self, step=0.3):
        self.t = 0.0
        self.step = step

    def time(self):
        self.t += self.step
        return self.t

    def sleep(self, _):
        pass


class FakeSock:
    instances = []
    replies = []

    def __init__(self, *args):
        self.sent = []
        self.opts = []
        self.bound = None
        self.closed = False
        self.replies = list(self.__class__.replies)
        FakeSock.instances.append(self)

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


def _reply(ip="192.168.18.1", mac="00:11:22:33:44:55"):
    pkt = bytearray(discovery.build_control_packet())
    text = f"{ip} {mac}".encode().ljust(0x48, b"\x00")
    pkt[0x4:0x4 + len(text)] = text
    return bytes(pkt), (ip, 9999)


def _setup(monkeypatch, replies=None):
    FakeSock.instances = []
    FakeSock.replies = list(replies or [])
    monkeypatch.setattr(discovery.socket, "socket", FakeSock)


def test_defaults_match_binary():
    assert discovery.DEFAULT_MULTICAST_IP == "224.0.0.99"
    assert discovery.DEFAULT_PORT == 6877
    assert discovery.BROADCAST_IP == "255.255.255.255"


def test_preferred_source_ip_prioritizes_ont_network():
    ips = ["192.168.111.7", "192.168.18.2", "192.168.100.22"]
    assert discovery.preferred_source_ip(ips) == "192.168.100.22"


def test_preferred_source_ip_falls_back_to_18_network():
    ips = ["192.168.111.7", "192.168.18.2"]
    assert discovery.preferred_source_ip(ips) == "192.168.18.2"


def test_preferred_source_ip_then_other_private():
    assert discovery.preferred_source_ip(["192.168.111.7", "10.0.0.5"]) == \
        "192.168.111.7"
    assert discovery.preferred_source_ip(["10.0.0.5", "172.20.0.9"]) == "10.0.0.5"
    assert discovery.preferred_source_ip([]) is None


def test_discover_sends_multicast_and_broadcast_by_default(monkeypatch):
    _setup(monkeypatch)
    discovery.discover(timeout=1.5, interval_ms=100, source_ip="192.168.18.2",
                       clock=FakeClock())
    sock = FakeSock.instances[0]
    targets = {addr for _, addr in sock.sent}
    assert targets == {("224.0.0.99", 6877), ("255.255.255.255", 6877)}
    assert sock.closed


def test_discover_no_broadcast_sends_only_multicast(monkeypatch):
    _setup(monkeypatch)
    discovery.discover(timeout=1.5, interval_ms=100, source_ip="192.168.18.2",
                       broadcast=False, clock=FakeClock())
    targets = {addr for _, addr in FakeSock.instances[0].sent}
    assert targets == {("224.0.0.99", 6877)}


def test_discover_explicit_broadcast_group_sends_once(monkeypatch):
    _setup(monkeypatch)
    discovery.discover(group="255.255.255.255", timeout=1.5, interval_ms=100,
                       source_ip="192.168.18.2", clock=FakeClock())
    targets = {addr for _, addr in FakeSock.instances[0].sent}
    assert targets == {("255.255.255.255", 6877)}


def test_discover_sets_broadcast_and_joins_multicast(monkeypatch):
    _setup(monkeypatch)
    discovery.discover(timeout=1.5, interval_ms=100, source_ip="192.168.18.2",
                       clock=FakeClock())
    opts = FakeSock.instances[0].opts
    levels = {(a[0], a[1]) for a in opts}
    assert (socket.SOL_SOCKET, socket.SO_BROADCAST) in levels
    assert (socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP) in levels


def test_discover_collects_reply(monkeypatch):
    _setup(monkeypatch, [_reply()])
    found = discovery.discover(timeout=1.5, interval_ms=100,
                               source_ip="192.168.18.2", clock=FakeClock())
    assert len(found) == 1
    assert found[0]["ip"] == "192.168.18.1"
    assert found[0]["mac"] == "00:11:22:33:44:55"
