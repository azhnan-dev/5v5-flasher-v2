"""
Test mode stasiun otomatis (steps/batch.py) - dengan HTTP/telnet palsu.

Tidak ada modem, tidak ada jaringan: semua fungsi I/O di-monkeypatch.
"""
import argparse

import pytest

import steps.batch as batch
from helpers import FakeClock, NoSleepTime, RekamLog

DEVINFO = {
    "SerialNumber": "485754439A1892AF",
    "ModelName": "EG8145V5",
    "SoftwareVersion": "V5R022C10S167",
    "Mac": "08:02:05:E9:79:34",
}


# --- wait_for_removal -----------------------------------------------------

def test_wait_for_removal_selesai_setelah_stabil(monkeypatch):
    monkeypatch.setattr(batch, "detect_modem", lambda hosts=None, timeout=None, verbose=True: [])
    monkeypatch.setattr(batch, "time", FakeClock(step=3))
    assert batch.wait_for_removal(hosts=["h"], stable=8, poll=2, quiet=True) is True


def test_wait_for_removal_menunggu_modem_baru_hilang(monkeypatch):
    state = {"n": 0}

    def fake_detect(hosts=None, timeout=None, verbose=True):
        state["n"] += 1
        return ["h"] if state["n"] <= 2 else []

    monkeypatch.setattr(batch, "detect_modem", fake_detect)
    monkeypatch.setattr(batch, "time", FakeClock(step=1))
    assert batch.wait_for_removal(hosts=["h"], stable=2, poll=1, quiet=True) is True
    assert state["n"] >= 4


# --- login_wait -----------------------------------------------------------

def test_login_wait_berhasil_setelah_beberapa_retry(monkeypatch):
    seq = iter([(False, ""), (False, ""), (True, "cookie=abc")])
    monkeypatch.setattr(batch, "login_host", lambda host, verbose=True: next(seq))
    monkeypatch.setattr(batch, "time", FakeClock())
    ok, cookie = batch.login_wait("h", timeout=100, poll=1, quiet=True)
    assert ok is True
    assert cookie == "cookie=abc"


def test_login_wait_menyerah_setelah_timeout(monkeypatch):
    monkeypatch.setattr(batch, "login_host", lambda host, verbose=True: (False, ""))
    monkeypatch.setattr(batch, "time", FakeClock(step=50))
    ok, cookie = batch.login_wait("h", timeout=100, poll=1, quiet=True)
    assert ok is False
    assert cookie == ""


# --- log CSV --------------------------------------------------------------

def test_csv_append_menulis_header_sekali(tmp_path):
    root = str(tmp_path / "backup")
    batch._csv_append(root, {"host": "h1", "status": "ok"})
    batch._csv_append(root, {"host": "h1", "status": "ok"})
    lines = (tmp_path / "backup" / "batch_log.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "host,status"
    assert len(lines) == 3


def test_csv_append_tanpa_backup_root_tidak_error():
    batch._csv_append(None, {"host": "h1"})


# --- process_one ----------------------------------------------------------

def test_process_one_dry_run_hanya_login_dan_backup(monkeypatch, tmp_path):
    monkeypatch.setattr(batch, "login_wait",
                        lambda host, timeout=180, quiet=False: (True, "cookie"))
    monkeypatch.setattr(batch, "get_device_info", lambda host, cookie: dict(DEVINFO))

    def fake_download(host, cookie, out, verbose=True):
        with open(out, "wb") as f:
            f.write(b"config-biner")
        return True, "ok 12 byte"

    monkeypatch.setattr(batch, "download_config", fake_download)

    res = batch.process_one("192.168.100.1", None, None,
                            backup_root=str(tmp_path), dry_run=True, quiet=True)
    assert res["status"] == "dry-run"
    assert res["serial_short"] == "HWTC9A1892AF"
    assert res["model"] == "EG8145V5"
    assert res["software"] == "V5R022C10S167"
    d = tmp_path / "HWTC9A1892AF"
    assert d.is_dir()
    assert len(list(d.glob("hw_ctree_awal_*.bin"))) == 1


def test_process_one_login_gagal(monkeypatch):
    monkeypatch.setattr(batch, "login_wait",
                        lambda host, timeout=180, quiet=False: (False, ""))
    res = batch.process_one("192.168.100.1", None, None, dry_run=True, quiet=True)
    assert res["status"] == "failed"
    assert "login" in res["note"]


def test_process_one_upload_config_ditolak(monkeypatch, tmp_path):
    monkeypatch.setattr(batch, "login_wait",
                        lambda host, timeout=180, quiet=False: (True, "cookie"))
    monkeypatch.setattr(batch, "get_device_info", lambda host, cookie: dict(DEVINFO))
    monkeypatch.setattr(batch, "download_config", lambda *a, **k: (True, "n/a"))
    monkeypatch.setattr(batch, "upload_xml_auto", lambda *a, **k: False)
    monkeypatch.setattr(batch, "time", NoSleepTime())

    res = batch.process_one("192.168.100.1", "1_1010.xml", None,
                            backup_root=str(tmp_path), quiet=True)
    assert res["status"] == "failed"
    assert res["note"] == "upload config gagal"


def test_process_one_firmware_ditolak(monkeypatch, tmp_path):
    monkeypatch.setattr(batch, "login_wait",
                        lambda host, timeout=180, quiet=False: (True, "cookie"))
    monkeypatch.setattr(batch, "get_device_info", lambda host, cookie: dict(DEVINFO))
    monkeypatch.setattr(batch, "download_config", lambda *a, **k: (True, "n/a"))
    monkeypatch.setattr(batch, "upload_xml_auto", lambda *a, **k: True)
    monkeypatch.setattr(batch, "wait_for_modem",
                        lambda hosts=None, poll=3, timeout=None, quiet=False: "192.168.100.1")
    monkeypatch.setattr(batch, "upload_firmware", lambda *a, **k: (False, "ditolak"))
    monkeypatch.setattr(batch, "wait_for_down", lambda *a, **k: True)
    monkeypatch.setattr(batch, "wait_for_link",
                        lambda hosts=None, timeout=None, poll=1, quiet=False: "192.168.100.1")
    monkeypatch.setattr(batch, "time", NoSleepTime())

    res = batch.process_one("192.168.100.1", "1_1010.xml", "2 - R022.bin",
                            backup_root=str(tmp_path), quiet=True)
    assert res["status"] == "failed"
    assert res["note"] == "firmware ditolak web"


# --- run_batch (loop station) --------------------------------------------

def _ok_result(serial="485754439A1892AF"):
    return {
        "time": "2026-01-01T00:00:00", "host": "192.168.100.1",
        "serial": serial, "serial_short": "HWTC9A1892AF",
        "model": "EG8145V5", "software": "V5R022C10S167",
        "mac": "08:02:05:E9:79:34", "upport_mode": "2",
        "status": "ok", "note": "EPON aktif (mode=2)",
    }


def test_run_batch_anti_dobel_serial_yang_sama(monkeypatch):
    """Modem dengan Serial Number yang sama TIDAK boleh diproses dua kali."""
    calls = {"process": 0, "removal": 0}

    monkeypatch.setattr(batch, "wait_for_modem", lambda hosts=None, poll=3: "192.168.100.1")
    monkeypatch.setattr(batch, "login_wait",
                        lambda host, timeout=180, quiet=False: (True, "cookie"))
    monkeypatch.setattr(batch, "get_device_info", lambda host, cookie: dict(DEVINFO))
    monkeypatch.setattr(batch, "_csv_append", lambda root, row: None)

    def fake_process(*a, **k):
        calls["process"] += 1
        return _ok_result()

    monkeypatch.setattr(batch, "process_one", fake_process)

    def fake_removal(hosts=None, stable=8, poll=2, quiet=False):
        calls["removal"] += 1
        if calls["removal"] >= 2:
            raise KeyboardInterrupt  # hentikan loop tak terbatas
        return True

    monkeypatch.setattr(batch, "wait_for_removal", fake_removal)

    with pytest.raises(KeyboardInterrupt):
        batch.run_batch(xml=None, bin_path=None, backup_root=None, quiet=True)

    assert calls["process"] == 1, "modem kedua (SN sama) seharusnya dilewati"
    assert calls["removal"] == 2


def test_run_batch_once_menulis_log_csv(monkeypatch, tmp_path):
    monkeypatch.setattr(batch, "wait_for_modem", lambda hosts=None, poll=3: "192.168.100.1")
    monkeypatch.setattr(batch, "login_wait",
                        lambda host, timeout=180, quiet=False: (True, "cookie"))
    monkeypatch.setattr(batch, "get_device_info", lambda host, cookie: dict(DEVINFO))

    dry = _ok_result()
    dry.update({"status": "dry-run", "note": "hanya login+backup (dry-run)"})
    monkeypatch.setattr(batch, "process_one", lambda *a, **k: dict(dry))

    rc = batch.run_batch(xml=None, bin_path=None, backup_root=str(tmp_path),
                         once=True, dry_run=True, quiet=True)
    assert rc == 0
    log = tmp_path / "batch_log.csv"
    assert log.is_file()
    assert "HWTC9A1892AF" in log.read_text(encoding="utf-8")


# --- wait_for_modem / wait_for_telnet (anti-stuck) ------------------------

def test_wait_for_modem_langsung_kembali_kalau_ada(monkeypatch):
    monkeypatch.setattr(batch, "detect_modem", lambda hosts=None, timeout=None, verbose=True: ["192.168.100.1"])
    monkeypatch.setattr(batch, "time", FakeClock())
    assert batch.wait_for_modem(hosts=["h"], quiet=True) == "192.168.100.1"


def test_wait_for_modem_timeout_tidak_menggantung(monkeypatch):
    """Regresi: dulu `while True` TANPA timeout -> batch stuck selamanya."""
    monkeypatch.setattr(batch, "detect_modem", lambda hosts=None, timeout=None, verbose=True: [])
    monkeypatch.setattr(batch, "time", FakeClock(step=1))
    assert batch.wait_for_modem(hosts=["h"], poll=1, timeout=5, quiet=True) is None


def test_wait_for_telnet_deteksi_port_23(monkeypatch):
    def fake_port_open(host, port, timeout=2):
        return host == "192.168.100.1" and port == 23

    monkeypatch.setattr(batch, "port_open", fake_port_open)
    monkeypatch.setattr(batch, "time", FakeClock())
    host = batch.wait_for_telnet(hosts=["192.168.18.1", "192.168.100.1"],
                                 timeout=30, quiet=True)
    assert host == "192.168.100.1"


def test_wait_for_telnet_timeout_return_none(monkeypatch):
    monkeypatch.setattr(batch, "port_open", lambda host, port, timeout=2: False)
    monkeypatch.setattr(batch, "time", FakeClock(step=1))
    assert batch.wait_for_telnet(hosts=["h"], timeout=5, poll=1, quiet=True) is None


# --- pemilihan firmware sesuai versi modem --------------------------------

@pytest.mark.parametrize("version,fam", [
    ("V5R020C10S195", "R020"),
    ("V500R022C10SPC167A2309140182", "R022"),
    ("V300R020C10SPC212A2206210275", "R020"),
    ("tidak-ada-versi", ""),
    ("", ""),
    (None, ""),
])
def test_fw_family(version, fam):
    assert batch.fw_family(version) == fam


def test_pick_bin_pilih_sesuai_keluarga():
    m = {"R020": "R020.bin", "R022": "2 - R022.bin"}
    assert batch.pick_bin("V5R020C10S195", "default.bin", m)[0] == "R020.bin"
    assert batch.pick_bin("V500R022C10SPC167", "default.bin", m)[0] == "2 - R022.bin"


def test_pick_bin_fallback_kalau_file_keluarga_tidak_ada():
    path, why = batch.pick_bin("V5R020C10S195", "default.bin", {"R022": "x.bin"})
    assert path == "default.bin"
    assert "R020" in why


# --- log CSV: migrasi kolom baru -----------------------------------------

def test_csv_append_migrasi_kolom_baru(tmp_path):
    root = str(tmp_path / "backup")
    batch._csv_append(root, {"host": "h1", "status": "ok"})
    batch._csv_append(root, {"host": "h2", "status": "ok", "software_final": "V5R020"})
    lines = (tmp_path / "backup" / "batch_log.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "host,status,software_final"
    assert len(lines) == 3
    assert lines[1] == "h1,ok,"
    assert lines[2] == "h2,ok,V5R020"


# --- regresi: step 5-8 tidak boleh stuck ---------------------------------

def _full_fakes(monkeypatch, calls, mode="2", software="V5R022C10S167"):
    monkeypatch.setattr(batch, "login_wait",
                        lambda host, timeout=180, quiet=False: (True, "cookie"))
    monkeypatch.setattr(batch, "get_device_info",
                        lambda host, cookie: dict(DEVINFO, SoftwareVersion=software))
    monkeypatch.setattr(batch, "download_config", lambda *a, **k: (True, "n/a"))
    monkeypatch.setattr(batch, "upload_xml_auto", lambda *a, **k: True)
    monkeypatch.setattr(batch, "upload_firmware", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(batch, "wait_for_up", lambda *a, **k: True)

    def fake_down(*a, **k):
        calls["down"] = calls.get("down", 0) + 1
        return True

    monkeypatch.setattr(batch, "wait_for_down", fake_down)
    monkeypatch.setattr(batch, "wait_for_port", lambda *a, **k: True)
    monkeypatch.setattr(batch, "run_sequence", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(batch, "get_upport_mode", lambda host, cookie: mode)
    monkeypatch.setattr(batch, "time", NoSleepTime())

    def fake_wait_modem(hosts=None, poll=3, timeout=None, quiet=False):
        calls.setdefault("modem_timeouts", []).append(timeout)
        return "192.168.100.1"

    def fake_wait_telnet(hosts=None, timeout=300, poll=3, quiet=False):
        calls["telnet"] = calls.get("telnet", 0) + 1
        return "192.168.100.1"

    monkeypatch.setattr(batch, "wait_for_modem", fake_wait_modem)

    def fake_link(hosts=None, timeout=None, poll=1, quiet=False):
        calls["link"] = calls.get("link", 0) + 1
        return (hosts or ["192.168.100.1"])[0]

    monkeypatch.setattr(batch, "wait_for_link", fake_link)
    monkeypatch.setattr(batch, "wait_for_telnet", fake_wait_telnet)


def test_process_one_selesai_tanpa_stuck_di_equipmode(monkeypatch, tmp_path):
    """
    Regresi bug nyata: di equip mode web UI MATI, jadi menunggu `wait_for_modem()`
    (HTTP port 80) = stuck selamanya. Step 6 & 7 wajib menunggu lewat TELNET.
    """
    calls = {}
    _full_fakes(monkeypatch, calls)

    res = batch.process_one("192.168.100.1", "1_1010.xml", "2 - R022.bin",
                            backup_root=str(tmp_path), quiet=True)

    assert res["status"] == "ok", res
    assert res["upport_mode"] == "2"
    assert calls.get("telnet", 0) >= 2, "step 6 & 7 harus menunggu via telnet"
    assert all(t is not None for t in calls.get("modem_timeouts", [])), \
        "setiap wait_for_modem() wajib punya timeout"


def test_process_one_peringat_kalau_versi_firmware_tidak_berubah(monkeypatch, tmp_path):
    """Kalau flash tidak berefek (versi tetap sama), note harus memberi peringatan."""
    calls = {}
    _full_fakes(monkeypatch, calls, software="V5R020C10S195")

    res = batch.process_one("192.168.100.1", "1_1010.xml", "R020.bin",
                            backup_root=str(tmp_path), quiet=True)

    assert res["status"] == "ok"
    assert res["software"] == res["software_final"] == "V5R020C10S195"
    assert "tidak berubah" in res["note"]


def test_process_one_pakai_bin_map_sesuai_versi_modem(monkeypatch, tmp_path):
    calls = {}
    used = {}

    def fake_upload(host, cookie, path, verbose=False):
        used["bin"] = path
        return True, "ok"

    _full_fakes(monkeypatch, calls, software="V5R020C10S195")
    monkeypatch.setattr(batch, "upload_firmware", fake_upload)

    res = batch.process_one("192.168.100.1", "1_1010.xml", "default.bin",
                            backup_root=str(tmp_path), quiet=True,
                            bin_map={"R020": "R020.bin", "R022": "2 - R022.bin"})

    assert res["status"] == "ok"
    assert used["bin"] == "R020.bin"


def test_bin_map_firmware_kembar_diinfokan_bukan_diperingatkan(monkeypatch, tmp_path):
    """
    Di lapangan `R020.bin` sering cuma salinan `2 - R022.bin` (1 paket, 2 nama).
    Dulu tool mencetak 'PERHATIAN ... IDENTIK' yang bikin panik. Sekarang harus
    jadi info netral - tapi tetap diberi tahu.
    """
    import flasher as cli
    from steps import ui

    isi = b"firmware-sama-persis"
    (tmp_path / "R020.bin").write_bytes(isi)
    (tmp_path / "2 - R022.bin").write_bytes(isi)

    rekam = RekamLog()
    monkeypatch.setattr(ui, "log", rekam)

    hasil = cli._build_bin_map(argparse.Namespace(bin_r020=None, bin_r022=None),
                               (str(tmp_path),))

    assert set(hasil) == {"R020", "R022"}          # pemetaan tetap jalan
    teks = rekam.teks()
    assert "PERHATIAN" not in teks                 # tidak lagi alarm
    assert rekam.level_dari("isinya SAMA") == ["INFO"]
    assert "2 - R022.bin" in teks


def test_process_one_gagal_kalau_modem_tidak_kembali_setelah_equipmode(monkeypatch, tmp_path):
    """Dulu di sini batch menggantung. Sekarang harus failed dengan catatan jelas."""
    calls = {}
    state = {"n": 0}

    def fake_telnet(hosts=None, timeout=300, poll=3, quiet=False):
        state["n"] += 1
        # percobaan ke-1 = habis flash (lolos), setelah itu (equipmode) tidak kembali
        return "192.168.100.1" if state["n"] == 1 else None

    _full_fakes(monkeypatch, calls)
    monkeypatch.setattr(batch, "wait_for_telnet", fake_telnet)

    res = batch.process_one("192.168.100.1", "1_1010.xml", "2 - R022.bin",
                            backup_root=str(tmp_path), quiet=True)

    assert res["status"] == "failed"
    assert "equipmode" in res["note"]



# --- regresi: `set upport` beda-beda antar firmware ----------------------

def test_telnet_rejected_kenali_command_is_not_right():
    """Firmware lapangan membalas 'ERROR::Command is not right' - dulu lolos deteksi."""
    assert batch._telnet_rejected("ERROR::Command is not right")
    assert batch._telnet_rejected("Task error: command is not right")
    assert batch._telnet_rejected("ERROR::Command is not existed")
    assert not batch._telnet_rejected("success!")


def test_set_upport_telnet_fallback_ke_bentuk_polos(monkeypatch):
    """`... upportid ...` ditolak -> otomatis coba `set upport mode 2` polos."""
    seen = []

    def fake_run(host, user, password, commands, verbose=True, retries=3):
        cmd = commands[-1]
        seen.append(cmd)
        if cmd == "set upport mode 2 upportid 0x102001":
            return True, {cmd: (True, "ERROR::Command is not right")}
        return True, {cmd: (True, "success!\r\nSU_WAP>")}

    monkeypatch.setattr(batch, "run_sequence", fake_run)
    ok, out = batch.set_upport_telnet("h", mode=2, teardown=False)

    assert ok is True
    assert seen == ["set upport mode 2 upportid 0x102001", "set upport mode 2"]
    assert "success" in out


def test_set_upport_telnet_langsung_sukses_tanpa_fallback(monkeypatch):
    seen = []

    def fake_run(host, user, password, commands, verbose=True, retries=3):
        seen.extend(commands)
        return True, {commands[-1]: (True, "success!")}

    monkeypatch.setattr(batch, "run_sequence", fake_run)
    ok, _ = batch.set_upport_telnet("h", mode=2, teardown=True)

    assert ok is True
    assert seen.count("set upport mode 2 upportid 0x102001") == 1
    assert "set upport mode 2" not in seen        # varian polos tidak dicoba
    assert "EquipMode.sh off" in seen             # perintah penutup tetap jalan


def test_set_upport_telnet_sukses_walau_perintah_penutup_gagal(monkeypatch):
    """Reboot/exit memutus koneksi -> dulu `oke=False` dan memaksa fallback web."""
    def fake_run(host, user, password, commands, verbose=True, retries=3):
        if commands[-1].startswith("set upport"):
            return True, {commands[-1]: (True, "success!\r\nSU_WAP>")}
        return False, "koneksi putus (normal)"

    monkeypatch.setattr(batch, "run_sequence", fake_run)
    ok, _ = batch.set_upport_telnet("h", mode=2, teardown=True)
    assert ok is True


def test_set_upport_telnet_gagal_semua_varian(monkeypatch):
    def fake_run(host, user, password, commands, verbose=True, retries=3):
        return True, {commands[-1]: (True, "ERROR::Command is not right")}

    monkeypatch.setattr(batch, "run_sequence", fake_run)
    ok, out = batch.set_upport_telnet("h", mode=2, teardown=True)

    assert ok is False
    assert "set upport mode 2" in out


# --- regresi: koneksi HTTP modem putus sesaat ----------------------------

def test_read_info_ulang_kalau_koneksi_modem_putus(monkeypatch):
    """RemoteDisconnected sesaat tidak boleh mematikan station mode."""
    state = {"n": 0}

    def flaky(host, cookie):
        state["n"] += 1
        if state["n"] == 1:
            raise ConnectionError("Remote end closed connection without response")
        return dict(DEVINFO)

    monkeypatch.setattr(batch, "get_device_info", flaky)
    monkeypatch.setattr(batch, "time", NoSleepTime())

    info = batch._read_info("h", "cookie")
    assert info["SerialNumber"] == DEVINFO["SerialNumber"]
    assert state["n"] == 2


def test_read_info_tetap_lanjut_kalau_semua_percobaan_gagal(monkeypatch):
    def selalu_gagal(host, cookie):
        raise ConnectionError("mati")

    monkeypatch.setattr(batch, "get_device_info", selalu_gagal)
    monkeypatch.setattr(batch, "time", NoSleepTime())

    assert batch._read_info("h", "cookie") == {}


# --- regresi: station mode tidak boleh mati karena satu error -------------

def test_run_batch_tetap_hidup_kalau_process_one_error(monkeypatch, tmp_path):
    """Satu modem error tak terduga -> dicatat gagal, loop station tetap jalan."""
    monkeypatch.setattr(batch, "wait_for_modem", lambda hosts=None, poll=3: "192.168.100.1")
    monkeypatch.setattr(batch, "login_wait",
                        lambda host, timeout=180, quiet=False: (True, "cookie"))
    monkeypatch.setattr(batch, "get_device_info", lambda host, cookie: dict(DEVINFO))

    def meledak(*a, **k):
        raise ConnectionError("Remote end closed connection without response")

    monkeypatch.setattr(batch, "process_one", meledak)

    rc = batch.run_batch(xml=None, bin_path=None, backup_root=str(tmp_path),
                         once=True, quiet=True)

    assert rc == 0
    rows = (tmp_path / "batch_log.csv").read_text(encoding="utf-8").splitlines()
    assert "failed" in rows[-1]
    assert "ConnectionError" in rows[-1]


def test_process_one_tetap_selesai_kalau_baca_upport_mode_error(monkeypatch, tmp_path):
    """Gangguan HTTP saat verifikasi = warning, bukan crash."""
    calls = {}
    _full_fakes(monkeypatch, calls)

    def meledak(host, cookie):
        raise ConnectionError("mati")

    monkeypatch.setattr(batch, "get_upport_mode", meledak)

    res = batch.process_one("192.168.100.1", "1_1010.xml", "2 - R022.bin",
                            backup_root=str(tmp_path), quiet=True)

    assert res["status"] == "warning"
    assert res["upport_mode"] == "?"


# --- set EPON hanya lewat telnet (jalur web dihapus) ---------------------

def test_process_one_set_epon_gagal_tanpa_fallback_web(monkeypatch, tmp_path):
    """Kalau telnet menolak, langkah EPON gagal - tidak boleh coba web lagi."""
    calls = {}
    _full_fakes(monkeypatch, calls)
    monkeypatch.setattr(batch, "set_upport_telnet",
                        lambda *a, **k: (False, "ERROR::Command is not right"))

    res = batch.process_one("192.168.100.1", "1_1010.xml", "2 - R022.bin",
                            backup_root=str(tmp_path), quiet=True)

    assert res["status"] == "failed"
    assert "telnet" in res["note"]
    assert res["upport_mode"] == ""


# --- equipmode: sudo tidak ada & permission denied -----------------------

def test_telnet_rejected_kenali_permission_denied_dan_file_hilang():
    assert batch._telnet_rejected(
        "/usr/bin/EquipMode.sh: line 45: can't create /mnt/jffs2/Equip.sh: Permission denied")
    assert batch._telnet_rejected("ls: /usr/bin/restorehwmode.sh: No such file or directory")
    assert not batch._telnet_rejected("on\r\nWAP(Dopra Linux) #")


def test_first_error_line_ambil_baris_penyebab():
    out = ("can't create /mnt/jffs2/Equip.sh: Permission denied\r\n"
           "on\r\nWAP(Dopra Linux) #")
    assert "Permission denied" in batch._first_error_line(out)


def test_equipmode_fallback_tanpa_sudo(monkeypatch, tmp_path):
    """`sudo` tidak ada -> restorehwmode.sh dicoba tanpa sudo."""
    calls = {}
    seen = []

    def fake_run(host, user, password, commands, verbose=True, retries=3):
        if "EquipMode.sh on" in commands:
            return True, {c: (True, "ok") for c in commands}
        if "sudo restorehwmode.sh" in commands:
            seen.append("sudo")
            return True, {c: (True, "ERROR::Command is not existed") if "sudo" in c
                          else (True, "ok") for c in commands}
        if "restorehwmode.sh" in commands:
            seen.append("nosudo")
            return True, {c: (True, "success!") for c in commands}
        return True, {c: (True, "success!") for c in commands}

    _full_fakes(monkeypatch, calls)
    monkeypatch.setattr(batch, "run_sequence", fake_run)

    res = batch.process_one("192.168.100.1", "1_1010.xml", "2 - R022.bin",
                            backup_root=str(tmp_path), quiet=True)

    assert seen == ["sudo", "nosudo"]
    assert res["status"] == "ok", res
    assert "equipmode dilewati" not in res["note"]


def test_equipmode_dilewati_dengan_alasan_yang_benar(monkeypatch, tmp_path):
    """Kalau EquipMode.sh gagal nulis flag, log/note sebut alasan aslinya."""
    calls = {}

    def fake_run(host, user, password, commands, verbose=True, retries=3):
        if "EquipMode.sh on" in commands:
            return True, {"EquipMode.sh on": (
                True,
                "/usr/bin/EquipMode.sh: line 45: can't create "
                "/mnt/jffs2/Equip.sh: Permission denied\r\non\r\n")}
        return True, {c: (True, "success!") for c in commands}

    _full_fakes(monkeypatch, calls)
    monkeypatch.setattr(batch, "run_sequence", fake_run)

    res = batch.process_one("192.168.100.1", "1_1010.xml", "2 - R022.bin",
                            backup_root=str(tmp_path), quiet=True)

    assert "equipmode dilewati" in res["note"]
    assert "EquipMode.sh on" in res["note"]


# --- verifikasi via telnet (`display deviceinfo`) ------------------------

DEVINFO_TELNET = (
    "display deviceinfo\r\n"
    "*************** device information ***************\r\n"
    "ModelName        = EG8145V5\r\n"
    "Description      = EchoLife EG8145V5 EPON Terminal\r\n"
    "UpTime           = 3352 seconds\r\n"
    "UpPort mode      = 2\r\n"
    "HardwareInfo     = EPON 4*GE + 2.4G/5G Wi-Fi\r\n"
    "*************************************************\r\n"
    "success!\r\nSU_WAP>"
)


def test_read_deviceinfo_telnet_parse(monkeypatch):
    monkeypatch.setattr(batch, "run_sequence", lambda *a, **k: (
        True, {"display deviceinfo": (True, DEVINFO_TELNET)}))

    di = batch.read_deviceinfo_telnet("h")
    assert di["ModelName"] == "EG8145V5"
    assert di["UpPort mode"] == "2"
    assert batch.UPPORT_NAMES[di["UpPort mode"]] == "EPON"


def test_read_deviceinfo_telnet_none_kalau_tidak_ada_balasan(monkeypatch):
    monkeypatch.setattr(batch, "run_sequence", lambda *a, **k: (False, "timed out"))
    assert batch.read_deviceinfo_telnet("h") is None


def _web_gagal_di_verifikasi(monkeypatch, calls):
    """login web sukses di awal, tapi gagal saat verifikasi (timeout=120)."""
    _full_fakes(monkeypatch, calls)
    monkeypatch.setattr(batch, "login_wait",
                        lambda host, timeout=180, quiet=False:
                        (False, "") if timeout == 120 else (True, "cookie"))


def test_verifikasi_fallback_telnet_saat_web_login_gagal(monkeypatch, tmp_path):
    calls = {}
    _web_gagal_di_verifikasi(monkeypatch, calls)
    monkeypatch.setattr(batch, "read_deviceinfo_telnet",
                        lambda host: {"ModelName": "EG8145V5", "UpPort mode": "2"})

    res = batch.process_one("192.168.100.1", "1_1010.xml", "2 - R022.bin",
                            backup_root=str(tmp_path), quiet=True)

    assert res["status"] == "ok", res
    assert res["upport_mode"] == "2"
    assert "telnet" in res["note"]


def test_verifikasi_telnet_mode_bukan_epon_jadi_warning(monkeypatch, tmp_path):
    calls = {}
    _web_gagal_di_verifikasi(monkeypatch, calls)
    monkeypatch.setattr(batch, "read_deviceinfo_telnet",
                        lambda host: {"UpPort mode": "1"})

    res = batch.process_one("192.168.100.1", "1_1010.xml", "2 - R022.bin",
                            backup_root=str(tmp_path), quiet=True)

    assert res["status"] == "warning"
    assert res["upport_mode"] == "1"
    assert "bukan 2" in res["note"]


# --- reboot ditunggu lewat ping, bukan sleep buta -----------------------

def test_reboot_start_ditunggu_lewat_ping_down(monkeypatch, tmp_path):
    """Dulu tiap titik reboot pakai time.sleep(10) - sekarang tunggu ping hilang."""
    calls = {}
    _full_fakes(monkeypatch, calls)

    batch.process_one("192.168.100.1", "1_1010.xml", "2 - R022.bin",
                      backup_root=str(tmp_path), quiet=True)

    # minimal: sesudah upload config + sesudah set EPON
    assert calls.get("down", 0) >= 2


def test_wait_reboot_start_tahan_error_ping(monkeypatch):
    def meledak(*a, **k):
        raise RuntimeError("ping error")

    monkeypatch.setattr(batch, "wait_for_down", meledak)
    batch._wait_reboot_start("h")      # tidak boleh melempar


# --- fallback web SEMPIT (hanya kalau CLI tidak punya perintahnya) --------

def test_telnet_missing_hanya_untuk_command_is_not_existed():
    assert batch._telnet_missing("set upport mode 2: ERROR::Command is not existed")
    assert not batch._telnet_missing("Permission denied")
    assert not batch._telnet_missing("ERROR::Command is not right")
    assert not batch._telnet_missing("login gagal")


def test_fallback_web_tidak_dipakai_kalau_telnet_sukses(monkeypatch):
    monkeypatch.setattr(batch, "set_upport_telnet",
                        lambda *a, **k: (True, "success!"))
    monkeypatch.setattr(batch, "set_upport_mode_http",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("web dipanggil")))

    ok, _ = batch.set_upport_with_fallback("h", mode=2)
    assert ok is True


def test_fallback_web_tidak_dipakai_kalau_error_bukan_missing(monkeypatch):
    monkeypatch.setattr(batch, "set_upport_telnet",
                        lambda *a, **k: (False, "ERROR::Command is not right"))
    monkeypatch.setattr(batch, "set_upport_mode_http",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("web dipanggil")))

    ok, detail = batch.set_upport_with_fallback("h", mode=2)
    assert ok is False
    assert "not right" in detail


def test_fallback_web_dipakai_kalau_command_is_not_existed(monkeypatch):
    monkeypatch.setattr(batch, "set_upport_telnet",
                        lambda *a, **k: (False, "set upport mode 2: ERROR::Command is not existed"))
    monkeypatch.setattr(batch, "wait_for_port", lambda *a, **k: True)
    monkeypatch.setattr(batch, "login_wait",
                        lambda host, timeout=180, quiet=False: (True, "cookie"))
    monkeypatch.setattr(batch, "set_upport_mode_http",
                        lambda host, cookie, mode, upportid=None, reboot=True, verbose=True:
                        (True, '{"result": 0}'))

    ok, detail = batch.set_upport_with_fallback("h", mode=2)
    assert ok is True
    assert "web" in detail


def test_fallback_web_login_gagal_jadi_gagal(monkeypatch):
    monkeypatch.setattr(batch, "set_upport_telnet",
                        lambda *a, **k: (False, "ERROR::Command is not existed"))
    monkeypatch.setattr(batch, "wait_for_port", lambda *a, **k: True)
    monkeypatch.setattr(batch, "login_wait",
                        lambda host, timeout=180, quiet=False: (False, ""))

    ok, detail = batch.set_upport_with_fallback("h", mode=2)
    assert ok is False
    assert "login gagal" in detail


# --- wait_for_link: pakai sinyal paling awal (ping / port 80) ------------

def test_wait_for_link_langsung_kembali_kalau_ping_hidup(monkeypatch):
    monkeypatch.setattr(batch, "ping_once", lambda h, timeout=1: h == "192.168.100.1")
    monkeypatch.setattr(batch, "port_open", lambda h, p, timeout=1: False)
    monkeypatch.setattr(batch, "time", FakeClock())
    assert batch.wait_for_link(hosts=["192.168.18.1", "192.168.100.1"], quiet=True) == "192.168.100.1"


def test_wait_for_link_pakai_port_80_kalau_ping_diblok(monkeypatch):
    monkeypatch.setattr(batch, "ping_once", lambda h, timeout=1: False)
    monkeypatch.setattr(batch, "port_open", lambda h, p, timeout=1: h == "192.168.18.254")
    monkeypatch.setattr(batch, "time", FakeClock())
    assert batch.wait_for_link(hosts=["192.168.18.254"], quiet=True) == "192.168.18.254"


def test_wait_for_link_timeout(monkeypatch):
    monkeypatch.setattr(batch, "ping_once", lambda h, timeout=1: False)
    monkeypatch.setattr(batch, "port_open", lambda h, p, timeout=1: False)
    monkeypatch.setattr(batch, "time", FakeClock(step=1))
    assert batch.wait_for_link(hosts=["h"], timeout=5, quiet=True) is None


# --- equipmode best-effort: timeout tidak boleh menggagalkan modem ------

def test_equipmode_timeout_tetap_lanjut_set_epon(monkeypatch, tmp_path):
    """Regresi HWTC8F93CAB5: equipmode timeout dulu -> failed, EPON tak pernah dicoba."""
    calls = {}

    def fake_run(host, user, password, commands, verbose=True, retries=3):
        if any(c.startswith("EquipMode") or "restorehwmode" in c for c in commands):
            return False, {c: (False, "timeout, prompt tidak balik") for c in commands}
        return True, {c: (True, "success!") for c in commands}

    _full_fakes(monkeypatch, calls)
    monkeypatch.setattr(batch, "run_sequence", fake_run)

    res = batch.process_one("192.168.100.1", "1_1010.xml", "2 - R022.bin",
                            backup_root=str(tmp_path), quiet=True)

    assert res["status"] == "ok", res
    assert res["upport_mode"] == "2"
    assert "tidak terkonfirmasi" in res["note"]
