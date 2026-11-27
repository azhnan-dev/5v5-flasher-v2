"""Flash firmware ONT lewat jalur UDP multicast (OSBC / CDataPacketSender).

Reimplementasi dari `TOOLS FLASHER.exe` (internal: OntSoftwareBroadcaster),
berdasarkan analisis statis REA/Ghidra. Lihat:
  * docs/evidence-search-reverse-engineering.md  (control packet / discovery)
  * docs/evidence-multicast-flash.md             (data sender, jika tersedia)

Yang diamati dari biner (bukan source asli):

* `WapPackageParser.cpp` (FUN_00406bb0) membangun packet kontrol 244 byte:
  `WAPP` (+0x00), version number (+0x50), file size (+0x54), version string
  (+0x58, 64 B), deskripsi tetap (+0xa0, 64 B), jumlah frame (+0xe0),
  ukuran frame (+0xe4), `ENDC` (+0xf0).
* `CtlPacketSender.cpp` (FUN_00404ef0) mengirim packet kontrol berulang
  (default tiap 1000 ms) ke grup/port multicast.
* `CDataPacketSender` (FUN_004052f0 + FUN_00407a50) memecah file firmware
  menjadi frame sebesar ``frame_size``. Tiap frame dikirim sebagai UDP
  dengan header 20 byte:

      +0x00  0x4D554C44   magic "DLUM" (little-endian: 44 4C 55 4D)
      +0x04  session id   dword dari konfigurasi service
      +0x08  frame len    dword, panjang payload frame ini
      +0x0c  frame index  dword, mulai 0
      +0x10  reserved     4 byte (nol)
      +0x14  payload      ``frame_len`` byte

  Urutan field dikoreksi dari assembly: `[ESP+0x54] = EAX (panjang frame)`
  dan `[ESP+0x58] = EBX (index frame)`, jadi panjang DIDAHULUKAN.

  Interval default 50 ms. Kalau interval < 30 ms, tool mengirim
  ``30 // interval`` frame per kali Sleep agar tetap ~30 ms.
* Port `0x131b` (4891) memang ditulis ke struktur service sebagai port
  data sender (FUN_00402890). Grup multicast tidak ada sebagai literal —
  diambil dari UI/registry, jadi di sini bisa diubah lewat CLI.

MODUL INI MENGUBAH MODEM. Analisis bersifat statis (tanpa packet capture),
jadi gunakan dengan hati-hati dan pastikan firmware yang dikirim benar.
"""

import os
import socket
import struct
import time

from steps import discovery

# --- Konstanta (diamati dari biner) ----------------------------------------
DATA_MAGIC = 0x4D554C44          # "DLUM" (bytes: 44 4C 55 4D)
DATA_HEADER_SIZE = 0x14          # 20 byte
DEFAULT_FRAME_SIZE = 512        # pilihan implementasi (UI asli bisa diubah)
DEFAULT_CONTROL_INTERVAL_MS = 1000
DEFAULT_DATA_INTERVAL_MS = 50
DEFAULT_TAIL_SECONDS = 3.0      # terus kirim kontrol setelah frame habis
DEFAULT_TIMEOUT = 180.0
MAX_FRAME_SIZE = 1504            # buffer 1504 byte di FUN_004052f0
HWNP_MAGIC = b"HWNP"


def build_data_packet(payload, frame_index=0, session_id=0):
    """Bangun packet data 20-byte header + payload (format CDataPacketSender)."""
    payload = bytes(payload)
    # assembly: +0x04 = session, +0x08 = panjang frame, +0x0c = index frame
    header = struct.pack("<IIII", DATA_MAGIC, int(session_id) & 0xFFFFFFFF,
                         len(payload), int(frame_index) & 0xFFFFFFFF)
    header += b"\x00" * (DATA_HEADER_SIZE - len(header))
    return header + payload


def parse_data_packet(data):
    """Parse packet data. Return dict atau None bila magic tidak cocok."""
    if not data or len(data) < DATA_HEADER_SIZE:
        return None
    magic, session, length, index = struct.unpack_from("<IIII", data, 0)
    if magic != DATA_MAGIC:
        return None
    return {
        "session": session,
        "index": index,
        "length": length,
        "payload": bytes(data[DATA_HEADER_SIZE:DATA_HEADER_SIZE + length]),
    }


def frame_chunks(data, frame_size=DEFAULT_FRAME_SIZE):
    """Pecah firmware menjadi frame (frame terakhir boleh lebih pendek)."""
    frame_size = max(1, min(int(frame_size), MAX_FRAME_SIZE))
    data = bytes(data)
    for i in range(0, len(data), frame_size):
        yield i // frame_size, data[i:i + frame_size]


def firmware_info(data):
    """Ambil metadata dari paket HWNP. Fallback aman bila format tidak dikenal.

    HWNP: magic 4 byte di +0, panjang file (big-endian) di +4,
    CRC32 di +8, lalu tabel item. Kita hanya butuh perkiraan versi & ukuran
    supaya packet kontrol bisa diisi.
    """
    data = bytes(data)
    info = {"hw": data[:4] == HWNP_MAGIC, "size": len(data), "version": "R022",
            "version_num": 0}
    if info["hw"] and len(data) >= 0x20:
        try:
            info["file_size"] = struct.unpack_from(">I", data, 4)[0]
        except struct.error:
            info["file_size"] = len(data)
        # cari string versi V5RxxxCxxSxxx di 4 KB pertama
        import re
        m = re.search(rb"V\d+R\d{3}C\d{2}S\d{3,4}", data[:4096])
        if m:
            info["version"] = m.group(0).decode("ascii", "replace")
    info.setdefault("file_size", len(data))
    return info


def build_flash_control_packet(info, frame_size, version=None):
    """Packet kontrol untuk flash: versi & jumlah frame diisi dari firmware."""
    frames = (info["file_size"] + frame_size - 1) // frame_size
    ver = version or info["version"]
    pkt = bytearray(discovery.build_control_packet(
        version=ver, frames=frames, frame_size=frame_size))
    # FUN_00406bb0: +0x50 = version number, +0x54 = file size
    struct.pack_into("<I", pkt, discovery.OFF_VERSION_NUM,
                     int(info.get("version_num", 0)) & 0xFFFFFFFF)
    struct.pack_into("<I", pkt, discovery.OFF_VERSION_NUM + 4,
                     int(info["file_size"]) & 0xFFFFFFFF)
    return bytes(pkt)


def flash(firmware_path, group=discovery.DEFAULT_MULTICAST_IP,
          port=discovery.DEFAULT_PORT, source_ip=None, frame_size=DEFAULT_FRAME_SIZE,
          control_interval_ms=DEFAULT_CONTROL_INTERVAL_MS,
          data_interval_ms=DEFAULT_DATA_INTERVAL_MS, tail=DEFAULT_TAIL_SECONDS,
          timeout=DEFAULT_TIMEOUT, version=None, sock_factory=None, clock=None,
          progress=None):
    """Kirim firmware lewat UDP multicast ala OSBC.

    Returns:
        dict: ``sent`` (jumlah frame), ``replies`` (daftar ONT yang membalas),
        ``bytes_sent``, ``info`` (metadata firmware).

    ``sock_factory`` dan ``clock`` bisa diganti di test (tanpa jaringan).
    """
    if not os.path.isfile(firmware_path):
        raise FileNotFoundError(firmware_path)
    frame_size = max(1, min(int(frame_size), MAX_FRAME_SIZE))
    if sock_factory is None:
        sock_factory = socket.socket
    if clock is None:
        clock = time
    if source_ip is None:
        source_ip = discovery.preferred_source_ip()

    with open(firmware_path, "rb") as f:
        firmware = f.read()
    info = firmware_info(firmware)
    control = build_flash_control_packet(info, frame_size, version=version)
    total_frames = (len(firmware) + frame_size - 1) // frame_size

    # Seperti CDataPacketSender: kalau interval < 30 ms, kirim beberapa frame
    # per Sleep supaya tetap sekitar 30 ms.
    interval = max(1, int(data_interval_ms))
    burst = 1
    if interval < 30:
        burst = max(1, 30 // interval)
    sleep_s = (interval * burst) / 1000.0

    sock = sock_factory(socket.AF_INET, socket.SOCK_DGRAM)
    replies = []
    seen = set()
    sent = 0
    start = clock.time()
    deadline = start + float(timeout)
    next_control = start

    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if str(group) == "255.255.255.255":
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            except OSError:
                pass
        else:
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
        sock.settimeout(0.05)

        # Kirim frame. Packet kontrol dikirim ulang selagi frame berjalan.
        for index, chunk in frame_chunks(firmware, frame_size):
            now = clock.time()
            if now >= deadline:
                break
            if now >= next_control:
                try:
                    sock.sendto(control, (group, int(port)))
                except OSError:
                    pass
                next_control = now + max(0.01, control_interval_ms / 1000.0)
            try:
                sock.sendto(build_data_packet(chunk, index), (group, int(port)))
                sent += 1
            except OSError:
                pass
            if progress:
                progress(sent, total_frames)
            # kumpulkan balasan ONT (non-blocking)
            try:
                data, addr = sock.recvfrom(0x1000)
                parsed = discovery.parse_reply(data)
                if parsed:
                    ip = parsed.get("ip") or addr[0]
                    key = (ip, parsed.get("mac"))
                    if key not in seen:
                        seen.add(key)
                        parsed["ip"] = ip
                        replies.append(parsed)
            except (socket.timeout, OSError):
                pass
            if sent % burst == 0:
                clock.sleep(sleep_s)

        # Ekornya: tetap kirim kontrol beberapa detik supaya ONT selesai.
        tail_end = clock.time() + float(tail)
        while clock.time() < tail_end and clock.time() < deadline:
            try:
                sock.sendto(control, (group, int(port)))
            except OSError:
                pass
            try:
                data, addr = sock.recvfrom(0x1000)
                parsed = discovery.parse_reply(data)
                if parsed:
                    ip = parsed.get("ip") or addr[0]
                    key = (ip, parsed.get("mac"))
                    if key not in seen:
                        seen.add(key)
                        parsed["ip"] = ip
                        replies.append(parsed)
            except (socket.timeout, OSError):
                pass
            clock.sleep(0.2)
    finally:
        sock.close()

    return {
        "sent": sent,
        "total_frames": total_frames,
        "bytes_sent": sent * frame_size,
        "replies": replies,
        "info": info,
    }
