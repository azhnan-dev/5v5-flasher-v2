"""Penemuan ONT via multicast UDP.

Modul ini adalah reimplementasi *konsep* "Search/Refresh -> ONT's" dari
``TOOLS FLASHER.exe`` (internal name: ``ONT brxace FLASHER 2021`` /
``OntSoftwareBroadcaster``). Rincian protokol yang dipakai di sini berasal dari
analisis statis biner dengan REA/Ghidra; lihat
``docs/evidence-search-reverse-engineering.md`` di root repo.

Yang diamati dari biner:

* ``WapPackageParser.cpp`` membangun packet kontrol 244 byte (0xf4):
  magic ``WAPP`` di offset 0x00, string versi 64 byte di 0x58,
  deskripsi ``This is a multicast wap package control info packet.``
  di 0xa0, jumlah frame di 0xe0, ukuran frame di 0xe4, dan magic
  ``ENDC`` di 0xf0.
* ``CtlPacketSender.cpp`` mengirim packet itu lewat UDP dengan interval
  (default 1000 ms) ke alamat multicast yang bisa diatur di UI.
* ``MachineManage.cpp`` menerima balasan, memeriksa magic ``WAPP``/``ENDC``,
  lalu mengisi daftar ONT (IP, MAC, versi).
* ``OntSoftwareBroadcasterDlg.cpp`` memilih kartu jaringan aktif dan
  memprioritaskan alamat yang diawali ``192.168.``.

Modul ini sengaja memakai `stdlib` saja dan tidak mengubah modem.
"""

import re
import socket
import struct
import time

# --- Konstanta protokol (diamati dari biner) -------------------------------
MAGIC_REQUEST = b"WAPP"   # 0x57415050
MAGIC_RESPONSE = b"ENDC"  # 0x43454e44
DESCRIPTION = b"This is a multicast wap package control info packet."
PACKET_SIZE = 0xF4        # 244 byte, panjang sendto() di CtlPacketSender.cpp

# Offset field di dalam packet (dari WapPackageParser.cpp).
OFF_FLAG = 0x48
OFF_VERSION_NUM = 0x50
OFF_VERSION_STR = 0x58
OFF_DESCRIPTION = 0xA0
OFF_TOTAL_FRAMES = 0xE0
OFF_FRAME_SIZE = 0xE4
OFF_TRAILER = 0xF0
STRING_SIZE = 64

# Nilai asli dari biner (bukan tebakan):
#   * Dialog OnInitDialog: IPM_SETADDRESS dengan 0xe0000063 = 224.0.0.99
#     (disassembly 0x43672a).
#   * CtlPacketSender: sendto ke 0xffffffff (255.255.255.255) dengan
#     SO_BROADCAST, port = htons(0x1add) = 6877 (disassembly 0x404fd1).
DEFAULT_MULTICAST_IP = "224.0.0.99"
DEFAULT_PORT = 6877
BROADCAST_IP = "255.255.255.255"
DEFAULT_INTERVAL_MS = 1000  # sama dengan default Sleep() di CtlPacketSender.cpp
DEFAULT_TIMEOUT = 4.0
RECV_TIMEOUT = 0.25

_MAC_RE = re.compile(r"(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}")
_IPV4_RE = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")


# --- Konstruksi / parsing packet ------------------------------------------
def _ascii(buf, offset, size=STRING_SIZE):
    """Ambil string ASCII NUL-terminated dari sebuah buffer bytes."""
    raw = bytes(buf[offset:offset + size])
    return raw.split(b"\x00", 1)[0].decode("ascii", "replace").strip()


def build_control_packet(version="1.1", frame_size=0, frames=0,
                         description=DESCRIPTION):
    """Bangun packet kontrol 244 byte dengan format WAPP ... ENDC.

    Args:
        version: string versi software (field 0x58).
        frame_size: ukuran frame, field 0xe4.
        frames: jumlah frame, field 0xe0.
        description: teks deskripsi, field 0xa0.

    Returns:
        bytes sepanjang ``PACKET_SIZE``.
    """
    pkt = bytearray(PACKET_SIZE)
    pkt[0:4] = MAGIC_REQUEST
    struct.pack_into("<I", pkt, OFF_FLAG, 1)
    struct.pack_into("<I", pkt, OFF_VERSION_NUM, 0)
    struct.pack_into("<I", pkt, OFF_VERSION_NUM + 4, 0)

    v = version.encode("ascii", "replace")[:STRING_SIZE - 1]
    pkt[OFF_VERSION_STR:OFF_VERSION_STR + len(v)] = v

    d = bytes(description)[:STRING_SIZE - 1]
    pkt[OFF_DESCRIPTION:OFF_DESCRIPTION + len(d)] = d

    struct.pack_into("<I", pkt, OFF_TOTAL_FRAMES, int(frames) & 0xFFFFFFFF)
    struct.pack_into("<I", pkt, OFF_FRAME_SIZE, int(frame_size) & 0xFFFFFFFF)
    pkt[OFF_TRAILER:OFF_TRAILER + 4] = MAGIC_RESPONSE
    return bytes(pkt)


def parse_packet(data):
    """Parse packet WAPP ... ENDC.

    Mengembalikan dict dengan field yang dikenal, atau ``None`` bila magic
    tidak cocok. Field opsional diisi ``None`` bila packet terlalu pendek.
    """
    if not data or len(data) < 8:
        return None
    if bytes(data[:4]) != MAGIC_REQUEST:
        return None
    if bytes(data[-4:]) != MAGIC_RESPONSE:
        return None

    info = {
        "version": None,
        "description": None,
        "frames": None,
        "frame_size": None,
        "ip": None,
        "mac": None,
    }
    if len(data) >= OFF_VERSION_STR + STRING_SIZE:
        info["version"] = _ascii(data, OFF_VERSION_STR) or None
    if len(data) >= OFF_DESCRIPTION + STRING_SIZE:
        info["description"] = _ascii(data, OFF_DESCRIPTION) or None
    if len(data) >= OFF_FRAME_SIZE + 4:
        info["frames"] = struct.unpack_from("<I", data, OFF_TOTAL_FRAMES)[0]
        info["frame_size"] = struct.unpack_from("<I", data, OFF_FRAME_SIZE)[0]

    text = bytes(data).decode("ascii", "replace")
    m = _MAC_RE.search(text)
    if m:
        info["mac"] = m.group(0).replace("-", ":").upper()
    m = _IPV4_RE.search(text)
    if m:
        info["ip"] = m.group(0)
    return info


parse_reply = parse_packet  # alias deskriptif untuk balasan ONT


# --- Alamat lokal ----------------------------------------------------------
def local_ipv4_addresses():
    """Kumpulkan alamat IPv4 lokal tanpa dependensi eksternal.

    Memakai dua sumber: getaddrinfo(hostname) dan trik UDP connect (yang
    *tidak* mengirim packet) untuk mendapatkan alamat rute default.
    """
    found = []

    def add(ip):
        if ip and ip != "127.0.0.1" and ip not in found:
            found.append(ip)

    try:
        for res in socket.getaddrinfo(socket.gethostname(), None,
                                      socket.AF_INET, socket.SOCK_DGRAM):
            add(res[4][0])
    except OSError:
        pass

    probe = None
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("198.51.100.1", 9))  # TEST-NET-3: tidak dikirim apa pun
        add(probe.getsockname()[0])
    except OSError:
        pass
    finally:
        if probe is not None:
            probe.close()
    return found


def preferred_source_ip(addresses=None):
    """Pilih IP sumber yang satu subnet dengan modem.

    Prioritas: ``192.168.100.`` (jaringan ONT/batch), lalu ``192.168.18.``
    (jaringan ONT alternatif), lalu 192.168.x.x lain, baru private. WiFi
    seperti 192.168.111.x tidak boleh menang hanya karena lebih dulu
    terdeteksi — probe harus keluar lewat adapter LAN yang terhubung modem.
    """
    addresses = addresses if addresses is not None else local_ipv4_addresses()
    for prefix in ("192.168.100.", "192.168.18."):
        for ip in addresses:
            if ip.startswith(prefix):
                return ip
    for ip in addresses:
        if ip.startswith("192.168."):
            return ip
    for ip in addresses:
        if ip.startswith("10.") or (
            ip.startswith("172.") and 16 <= int(ip.split(".")[1]) <= 31
        ):
            return ip
    return addresses[0] if addresses else None


# --- Discovery -------------------------------------------------------------
def discover(group=DEFAULT_MULTICAST_IP, port=DEFAULT_PORT,
             timeout=DEFAULT_TIMEOUT, interval_ms=DEFAULT_INTERVAL_MS,
             source_ip=None, packet=None, sock_factory=None, clock=None,
             broadcast=True):
    """Kirim probe multicast + broadcast dan kumpulkan balasan ONT.

    Biner asli mengirim packet kontrol ke grup multicast (224.0.0.99) dan
    sekaligus me-broadcast ke 255.255.255.255. Keduanya dipakai default di
    sini. Set ``broadcast=False`` untuk hanya multicast.

    Fungsi ini tidak pernah menulis ke modem. ``sock_factory`` dan ``clock``
    bisa diganti di test supaya tidak memakai jaringan sungguhan.

    Returns:
        list[dict]: setiap ONT punya keys ``ip``, ``mac``, ``version``,
        ``description``, ``frames``, ``frame_size``.
    """
    if sock_factory is None:
        sock_factory = socket.socket
    if clock is None:
        clock = time
    if packet is None:
        packet = build_control_packet()
    if source_ip is None:
        source_ip = preferred_source_ip()

    sock = sock_factory(socket.AF_INET, socket.SOCK_DGRAM)
    devices = []
    seen = set()
    deadline = clock.time() + float(timeout)
    interval = max(0.01, float(interval_ms) / 1000.0)
    next_send = 0.0

    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # CtlPacketSender.cpp mengirim ke 0xffffffff (255.255.255.255)
        # dengan SO_BROADCAST, di samping grup multicast dari UI.
        if broadcast or str(group) == BROADCAST_IP:
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            except OSError:
                pass
        if str(group) != BROADCAST_IP:
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            except OSError:
                pass
        sock.bind((source_ip or "0.0.0.0", 0))
        if source_ip:
            try:
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                                socket.inet_aton(source_ip))
            except OSError:
                pass
        # Gabung grup multicast supaya balasan ONT ikut tertangkap.
        if str(group) != BROADCAST_IP:
            try:
                mreq = socket.inet_aton(group) + socket.inet_aton(
                    source_ip or "0.0.0.0")
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            except (OSError, AttributeError):
                pass
        sock.settimeout(RECV_TIMEOUT)

        while clock.time() < deadline:
            if clock.time() >= next_send:
                targets = [(group, int(port))]
                if broadcast and str(group) != BROADCAST_IP:
                    targets.append((BROADCAST_IP, int(port)))
                for target in targets:
                    try:
                        sock.sendto(packet, target)
                    except OSError:
                        pass
                next_send = clock.time() + interval

            try:
                data, addr = sock.recvfrom(0x1000)
            except socket.timeout:
                continue
            except OSError:
                continue

            info = parse_reply(data)
            if info is None:
                continue
            ip = info.get("ip") or addr[0]
            key = (ip, info.get("mac"))
            if key in seen:
                continue
            seen.add(key)
            info["ip"] = ip
            devices.append(info)
    finally:
        sock.close()

    return devices
