"""
batch.py - Mode STATION OTOMATIS.

Alur per modem (mengikuti step.md, sepenuhnya via HTTP + telnet):
  tunggu modem terpasang
    -> login
    -> baca identitas (Serial Number)  <- kunci anti-dobel
    -> backup config awal
    -> upload config default (1_1010.xml)
    -> flash firmware via web (2 - R022.bin)  [telnet jadi aktif]
    -> equipmode (EquipMode.sh on + restorehwmode.sh)
    -> set mode EPON (set upport mode 2 upportid 0x102001)
    -> verifikasi
  -> "SILAKAN CABUT MODEM INI, COLOK MODEM BERIKUTNYA"
  -> tunggu modem dicabut -> tunggu modem baru -> ulang

Tanpa dependensi eksternal (stdlib).
"""
import os
import re
import csv
import time
import datetime
from concurrent.futures import ThreadPoolExecutor

from steps.modem_http import (detect_modem, login_host, get_device_info, short_serial,
                              download_config, upload_xml_auto, upload_firmware,
                              get_upport_mode, set_upport_mode_http, DEFAULT_HOSTS)
from steps.wait_reboot import (wait_for_up, wait_for_down, wait_for_port,
                               port_open, ping_once)
from steps.telnet_client import run_sequence
from steps import ui


# urutan perintah telnet (persis seperti .bat asli)
SEQ_EQUIPMODE_1 = ["su", "shell", "EquipMode.sh on", "exit", "quit", "quit"]
SEQ_EQUIPMODE_2 = ["su", "shell", "sudo restorehwmode.sh", "exit", "reset"]
# Sebagian firmware (mis. R022) tidak punya `sudo` -> `ERROR::Command is not existed`.
# Varian tanpa sudo dipakai sebagai fallback sebelum menyerah.
SEQ_EQUIPMODE_2_NOSUDO = ["su", "shell", "restorehwmode.sh", "exit", "reset"]
SEQ_REBOOT = ["reboot"]

# Bentuk perintah `set upport` dicoba berurutan: bentuk .bat asli dulu (paling
# spesifik), lalu bentuk polos. Sebagian firmware (mis. R022 yang diuji di
# lapangan) membalas "ERROR::Command is not right" untuk `... upportid ...`,
# tapi `set upport mode 2` polos justru menjawab "success!".
SEQ_EPON_SET_VARIANTS = ["set upport mode {mode} upportid {upportid}",
                         "set upport mode {mode}"]

# Perintah penutup SESUDAH mode berhasil diset: matikan equip mode lalu reboot.
SEQ_EPON_TEARDOWN = ["su", "shell", "EquipMode.sh off", "reboot", "exit", "reset"]

# Bentuk lama (satu rangkaian utuh) - dipertahankan untuk kompatibilitas.
SEQ_EPON_EPON = (["su", SEQ_EPON_SET_VARIANTS[0].format(mode=2, upportid="0x102001")]
                 + SEQ_EPON_TEARDOWN[1:])


def log(msg, level="INFO"):
    """Log dengan tampilan dari steps/ui.py (warna, ikon, timestamp)."""
    ui.log(msg, level)


def wait_for_modem(hosts=None, poll=1, timeout=None, quiet=False):
    """
    Tunggu sampai ada modem yang WEB UI-nya hidup (port 80/HTTP). Return host.

    timeout=None -> tunggu tanpa batas (perilaku lama).
    timeout=<detik> -> return None kalau sampai timeout tidak ada.

    CATATAN: web UI MATI saat modem dalam equip mode (sesudah `EquipMode.sh on`).
    Untuk fase itu pakai `wait_for_telnet()`, jangan fungsi ini.
    """
    hosts = hosts or DEFAULT_HOSTS
    deadline = None if timeout is None else time.time() + timeout
    while True:
        found = detect_modem(hosts, timeout=1.5, verbose=False)
        if found:
            return found[0]
        if deadline is not None and time.time() >= deadline:
            if not quiet:
                log(f"Tidak ada modem dengan web UI hidup setelah {timeout}s "
                    f"(dicoba: {', '.join(hosts)})", "WARN")
            return None
        time.sleep(poll)


def wait_for_telnet(hosts=None, timeout=300, poll=1, quiet=False):
    """
    Tunggu sampai ada modem yang TELNET-nya (port 23) terbuka. Return host / None.

    Ini pengganti `wait_for_modem()` sesudah equipmode: pada fase itu
    `EquipMode.sh on` sengaja mematikan web UI, jadi menunggu port 80
    = menunggu selamanya (penyebab batch stuck di step 6).
    """
    hosts = hosts or DEFAULT_HOSTS
    deadline = time.time() + timeout
    while True:
        for h in hosts:
            if port_open(h, 23, timeout=1):
                if not quiet:
                    log(f"Telnet {h}:23 terbuka", "OK")
                return h
        if time.time() >= deadline:
            if not quiet:
                log(f"Telnet (port 23) tidak terbuka setelah {timeout}s "
                    f"(dicoba: {', '.join(hosts)})", "WARN")
            return None
        time.sleep(poll)


_FW_FAMILY_RE = re.compile(r"R(\d{3})", re.IGNORECASE)


def fw_family(version):
    """
    Ambil keluarga firmware dari string versi.
      'V5R020C10S195'        -> 'R020'
      'V500R022C10SPC167'    -> 'R022'
      'V300R020C10SPC212'    -> 'R020'
      '' / tidak dikenal     -> ''
    """
    m = _FW_FAMILY_RE.search(version or "")
    return ("R" + m.group(1)).upper() if m else ""


def pick_bin(version, bin_default=None, bin_map=None):
    """
    Pilih file firmware yang cocok dengan versi modem.

    bin_map contoh: {"R020": "R020.bin", "R022": "2 - R022.bin"}
    Return (path, keterangan).
    """
    fam = fw_family(version)
    if bin_map:
        if fam and bin_map.get(fam):
            return bin_map[fam], f"cocok {fam} (versi modem {version})"
        if fam:
            return bin_default, f"tidak ada file untuk {fam}, pakai default"
    return bin_default, "default"


def wait_for_link(hosts=None, timeout=240, poll=1, quiet=False):
    """
    Tunggu host mana pun yang "hidup" (ping balik ATAU port 80 terbuka).

    Lebih cepat daripada `wait_for_modem()` yang menunggu HTTP 200: di ONT,
    link/ping biasanya sudah hidup beberapa detik sebelum web UI benar-benar
    siap menjawab. Aman karena sesudah ini pemanggil selalu `login_wait()`
    yang mengulang sampai modenya benar-benar bisa login.
    """
    hosts = hosts or DEFAULT_HOSTS
    deadline = time.time() + timeout
    while True:
        with ThreadPoolExecutor(max_workers=max(1, len(hosts))) as ex:
            hasil = list(ex.map(lambda h: ping_once(h, timeout=1) or port_open(h, 80, timeout=1),
                                hosts))
        for h, up in zip(hosts, hasil):
            if up:
                return h
        if time.time() >= deadline:
            if not quiet:
                log(f"Tidak ada modem hidup setelah {timeout}s (dicoba: {', '.join(hosts)})", "WARN")
            return None
        time.sleep(poll)


def wait_for_removal(hosts=None, stable=2, poll=1, quiet=False):
    """Tunggu sampai modem benar-benar DICABUT (semua host mati selama `stable` detik)."""
    hosts = hosts or DEFAULT_HOSTS
    down_since = None
    while True:
        found = detect_modem(hosts, timeout=1.5, verbose=False)
        if not found:
            if down_since is None:
                down_since = time.time()
                if not quiet:
                    log("Modem tidak merespon, konfirmasi cabut...")
            elif time.time() - down_since >= stable:
                return True
        else:
            if down_since is not None and not quiet:
                log("Modem muncul lagi, masih menunggu dicabut...")
            down_since = None
        time.sleep(poll)


def _wait_reboot_start(host, timeout=10):
    """
    Tunggu modem benar-benar mulai reboot (ping hilang), lalu lanjut.

    Dulu kode memakai `time.sleep(10)` buta di setiap titik reboot. Kalau
    reboot-nya cepat, 10 detik itu terbuang; kalau lambat, tetap harus nunggu.
    Ping-down terdeteksi ~1-2 detik, jadi lebih cepat sekaligus lebih aman
    (tidak lanjut sebelum modem sempat reboot).
    """
    try:
        wait_for_down(host, timeout=timeout, poll=1, verbose=False)
    except Exception:
        pass


def login_wait(host, timeout=180, poll=1, quiet=False):
    """Coba login berulang sampai berhasil (modem kadang belum siap setelah reboot)."""
    t0 = time.time()
    while True:
        ok, cookie = login_host(host, verbose=False)
        if ok:
            return True, cookie
        if time.time() - t0 >= timeout:
            return False, ""
        if not quiet:
            log(f"Login belum siap di {host}, tunggu {poll}s...")
        time.sleep(poll)


def _retry_web(fn, attempts=3, delay=5, what="operasi web"):
    """Ulangi operasi web yang gagal transient (koneksi putus / halaman 'Waiting...').

    Return (ok, hasil_terakhir). `hasil_terakhir` bisa tuple dari fungsi aslinya
    atau exception terakhir - pemanggil hanya memakainya untuk pesan error.
    """
    last = None
    for i in range(attempts):
        try:
            value = fn()
            ok = bool(value[0]) if isinstance(value, tuple) else bool(value)
            if ok:
                return True, value
            last = value
        except Exception as e:
            last = e
        if i + 1 < attempts:
            log(f"{what} belum berhasil ({type(last).__name__ if isinstance(last, Exception) else last!r}), "
                f"ulang {i + 2}/{attempts}...", "WARN")
            time.sleep(delay)
    return False, last


def _read_info(host, cookie, attempts=2, delay=2):
    """
    Baca identitas modem dengan toleransi koneksi putus.

    Web UI modem kadang menutup koneksi tanpa balasan (RemoteDisconnected),
    terutama sesaat setelah reboot/equip mode. Kalau tidak ditangani, satu
    gangguan kecil mematikan seluruh mode stasiun.
    """
    for i in range(attempts):
        try:
            return get_device_info(host, cookie) or {}
        except Exception as e:
            if i + 1 >= attempts:
                log(f"Gagal baca identitas modem: {type(e).__name__}", "WARN")
                return {}
            time.sleep(delay)
    return {}


_ERR_HINTS = ("error::", "permission denied", "no such file", "not existed",
              "not right", "not found", "input para")


def _telnet_rejected(result):
    """True kalau shell telnet firmware menolak perintah (whitelist beda).

    `run_sequence` menganggap perintah 'sukses' selama prompt balik, walaupun
    modem menjawab ERROR::Command is not existed / Command is not right /
    Permission denied. Jadi harus cek isi hasilnya.
    """
    text = str(result).lower()
    return any(h in text for h in _ERR_HINTS)


def _first_error_line(result, limit=140):
    """Ambil satu baris yang paling menjelaskan kegagalan (untuk pesan log)."""
    text = str(result).replace("\r", "\n")
    for line in text.split("\n"):
        s = line.strip("\x07 \t")
        if s and any(h in s.lower() for h in _ERR_HINTS):
            return s[:limit]
    return text.strip().replace("\n", " ")[:limit]


def _seq_failures(result):
    """Kumpulkan perintah yang ditolak firmware: [(perintah, alasan), ...]."""
    if not isinstance(result, dict):
        return [("-", _first_error_line(result))] if _telnet_rejected(result) else []
    bad = []
    for cmd, item in result.items():
        out = item[1] if isinstance(item, tuple) and len(item) == 2 else str(item)
        if _telnet_rejected(out):
            bad.append((cmd, _first_error_line(out)))
    return bad


def _telnet_success(result):
    """True kalau firmware menjawab sukses (mis. `success!`)."""
    return "success" in str(result).lower()


def _seq_output(result, command):
    """Ambil output satu perintah dari hasil `run_sequence` (bentuk apa pun)."""
    if isinstance(result, dict):
        item = result.get(command)
        if isinstance(item, tuple) and len(item) == 2:
            return str(item[1])
        return "" if item is None else str(item)
    return str(result)


# Nama mode upstream menurut halaman/CLI Huawei.
UPPORT_NAMES = {"1": "GPON", "2": "EPON", "3": "LAN", "4": "XPON", "8": "WIFI"}


def _parse_kv(text):
    """Parse baris 'Key = Value' (format `display deviceinfo`) jadi dict."""
    info = {}
    for line in str(text).replace("\r", "\n").split("\n"):
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key, val = key.strip(), val.strip()
        if key:
            info[key] = val
    return info


def read_deviceinfo_telnet(host, user="root", password="admin"):
    """
    Baca identitas & mode upstream lewat telnet (`display deviceinfo`).

    Berguna saat web UI mati atau kredensial web bukan default (mis. ONT
    IndiHome ber-password khusus): perintah ini tetap memberi ModelName,
    Description, dan **UpPort mode** (1=GPON, 2=EPON, 3=LAN, 4=XPON, 8=WIFI).

    Return dict (mis. {'ModelName': 'EG8145V5', 'UpPort mode': '2', ...})
    atau None kalau telnet tidak bisa membaca apa pun.
    """
    ok, res = run_sequence(host, user, password,
                           ["su", "display deviceinfo", "quit"],
                           verbose=False, retries=2)
    out = _seq_output(res, "display deviceinfo")
    info = _parse_kv(out) if out.strip() else {}
    return info or None


def set_upport_telnet(host, mode=2, upportid="0x102001", teardown=True,
                      user="root", password="admin"):
    """
    Set upstream port mode lewat telnet, tahan beda firmware.

    Perintah `set upport mode 2 upportid 0x102001` (bentuk .bat asli) tidak
    diterima semua firmware - sebagian membalas `ERROR::Command is not right`,
    tapi `set upport mode 2` polos justru `success!`. Karena itu varian dicoba
    berurutan (lihat `SEQ_EPON_SET_VARIANTS`) sebelum menyerah ke fallback web.

    `ok` menilai PERINTAH SET-nya sendiri, bukan seluruh rangkaian: perintah
    penutup (`shell`/`EquipMode.sh off`/`reboot`) sering memutus koneksi dan
    dulu membuat hasil dianggap gagal padahal mode sudah terset.

    Return (ok, keterangan/output perintah yang dipakai).
    """
    tried = []
    for tmpl in SEQ_EPON_SET_VARIANTS:
        cmd = tmpl.format(mode=mode, upportid=upportid)
        ok, res = run_sequence(host, user, password, ["su", cmd], verbose=False)
        out = _seq_output(res, cmd)
        item = res.get(cmd) if isinstance(res, dict) else None
        confirmed = bool(item[0]) if isinstance(item, tuple) else bool(ok)
        if not _telnet_rejected(out) and (confirmed or _telnet_success(out)):
            if teardown:
                run_sequence(host, user, password, SEQ_EPON_TEARDOWN, verbose=False)
            return True, out
        tried.append(f"{cmd}: {(out or 'tidak ada balasan').strip()[-160:]}")
        if "command is not existed" in out.lower():
            # perintahnya memang tidak ada -> varian lain (prefix yang sama) pasti sama
            break

    return False, " | ".join(tried)


def _telnet_missing(result):
    """True kalau firmware JELAS tidak punya perintahnya (bukan timeout/izin)."""
    return "command is not existed" in str(result).lower()


def set_upport_with_fallback(host, mode=2, upportid="0x102001", teardown=True):
    """
    Set mode upstream: telnet dulu; web `set.cgi` HANYA kalau CLI tidak punya
    perintah `set upport` (`ERROR::Command is not existed`).

    Sebagian unit (mis. HWTCF177E9B8) whitelist telnet-nya tidak memuat
    `set upport` sama sekali, tapi web UI-nya bisa. Unit normal tetap murni
    telnet (cepat), jadi fallback ini tidak menambah waktu di jalur biasa.
    """
    ok, detail = set_upport_telnet(host, mode=mode, upportid=upportid,
                                   teardown=teardown)
    if ok:
        return True, detail
    if not _telnet_missing(detail):
        return False, detail

    log("CLI firmware ini tidak punya `set upport` - set EPON lewat web (set.cgi).", "WARN")
    if not wait_for_port(host, 80, timeout=60, verbose=False):
        return False, detail + " | web: port 80 tidak terbuka"
    okv, ckv = login_wait(host, timeout=60, quiet=True)
    if not okv:
        return False, detail + " | web: login gagal"
    try:
        oku, webresp = set_upport_mode_http(host, ckv, mode, upportid=upportid,
                                            reboot=True, verbose=False)
        return bool(oku), f"web set.cgi: {str(webresp)[:200]}"
    except Exception as e:
        # Modem reboot tepat setelah set.cgi -> koneksi putus. Ini normal.
        log(f"Web set.cgi terputus (modem reboot): {type(e).__name__}", "WARN")
        return True, "web set.cgi (koneksi putus saat reboot)"


def _csv_append(backup_root, row):
    """
    Tulis 1 baris ke backup/batch_log.csv.

    Kalau ada kolom baru (mis. software_after_flash) yang belum ada di file lama,
    header lama otomatis dimigrasi supaya history tetap utuh & terbaca.
    """
    if not backup_root:
        return
    try:
        os.makedirs(backup_root, exist_ok=True)
        path = os.path.join(backup_root, "batch_log.csv")
        old_rows = []
        old_cols = []
        if os.path.isfile(path):
            with open(path, newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                old_cols = list(reader.fieldnames or [])
                old_rows = list(reader)

        cols = old_cols + [c for c in row.keys() if c not in old_cols]
        if old_cols and old_rows and cols == old_cols:
            # skema sama -> cukup append
            with open(path, "a", newline="", encoding="utf-8") as f:
                csv.DictWriter(f, fieldnames=cols).writerow(row)
        else:
            # file baru / header berubah -> tulis ulang (header + baris lama + baris baru)
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=cols)
                w.writeheader()
                for r in old_rows:
                    w.writerow({k: (v if v is not None else "") for k, v in r.items()})
                w.writerow(row)
    except Exception as e:
        log(f"Gagal tulis log CSV: {e}", "WARN")


def process_one(host, xml, bin_path, backup_root=None, dry_run=False, quiet=False,
                bin_map=None):
    """Proses 1 modem. Return dict hasil."""
    res = {"time": datetime.datetime.now().isoformat(timespec="seconds"),
           "host": host, "serial": "", "serial_short": "", "model": "",
           "software": "", "mac": "", "upport_mode": "", "status": "started", "note": "",
           "software_after_flash": "", "software_final": "", "flash_resp": ""}

    # --- 1) login ---
    ui.step(1)
    with ui.Spinner(f"Login ke {host}"):
        ok, cookie = login_wait(host, timeout=180, quiet=True)
    if not ok:
        res["status"], res["note"] = "failed", "login gagal"
        return res
    log(f"Login berhasil di {host}", "OK")

    # --- 2) identitas ---
    ui.step(2)
    info = _read_info(host, cookie)
    sn = info.get("SerialNumber", "")
    res.update({"serial": sn, "serial_short": short_serial(sn),
                "model": info.get("ModelName", "?"),
                "software": info.get("SoftwareVersion", "?"),
                "mac": info.get("Mac", "?")})
    log(f"Modem {res['model']} | SN={res['serial_short']} | SW={res['software']} | MAC={res['mac']}", "OK")

    # --- 3) backup config awal ---
    ui.step(3)
    if backup_root:
        d = os.path.join(backup_root, res["serial_short"] or "unknown")
        os.makedirs(d, exist_ok=True)
        ts = time.strftime("%Y%m%d_%H%M%S")
        out = os.path.join(d, f"hw_ctree_awal_{ts}.bin")
        with ui.Spinner("Backup config asli"):
            okb, infob = download_config(host, cookie, out, verbose=False)
        log(f"Backup config awal: {infob}" if okb else f"Backup awal GAGAL: {infob}",
            "OK" if okb else "WARN")

    if dry_run:
        res["status"], res["note"] = "dry-run", "hanya login+backup (dry-run)"
        return res

    # --- 4) upload config default ---
    ui.step(4)
    if xml:
        with ui.Spinner(f"Upload config {os.path.basename(xml)}"):
            okx, _ = _retry_web(
                lambda: upload_xml_auto(xml, hosts=[host], verbose=False),
                what="Upload config")
        if not okx:
            res["status"], res["note"] = "failed", "upload config gagal"
            return res
        log("Config terupload, modem reboot ...", "OK")
        _t0 = time.time()
        _wait_reboot_start(host)
        with ui.Spinner("Menunggu modem hidup kembali"):
            host2 = wait_for_link(timeout=240, quiet=True)
        if not host2:
            res["status"], res["note"] = "failed", "modem tidak kembali setelah upload config (timeout 240s)"
            return res
        host = host2
        log(f"Modem hidup lagi di {host} (reboot {time.time() - _t0:.0f}s)", "OK")
        with ui.Spinner("Login ulang"):
            ok, cookie = login_wait(host, timeout=180, quiet=True)
        if not ok:
            res["status"], res["note"] = "failed", "login pasca config gagal"
            return res

    # --- 5) flash firmware via web ---
    ui.step(5)
    bin_use, why = bin_path, "default"
    if bin_path and bin_map:
        bin_use, why = pick_bin(res["software"], bin_path, bin_map)
    if bin_use:
        log(f"Firmware dipakai: {os.path.basename(str(bin_use))}  ({why})")
        with ui.Spinner(f"Upload firmware {os.path.basename(str(bin_use))}"):
            okf, resp = _retry_web(
                lambda: upload_firmware(host, cookie, bin_use, verbose=False),
                what="Upload firmware")
        res["flash_resp"] = " ".join(str(resp).split())[:120]
        if not okf:
            res["status"], res["note"] = "failed", "firmware ditolak web"
            return res
        log("Firmware diterima web. Menunggu telnet aktif ...", "OK")
        _t0 = time.time()
        _wait_reboot_start(host)
        with ui.Spinner("Menunggu telnet aktif (port 23)"):
            wait_for_up(host, timeout=180, verbose=False)
            host2 = wait_for_telnet(hosts=[host], timeout=180, quiet=True)
        if not host2:
            res["status"], res["note"] = "failed", "telnet tidak terbuka setelah flash"
            return res
        host = host2
        log(f"Telnet aktif (port 23 terbuka, reboot {time.time() - _t0:.0f}s)", "OK")

        # Cek apakah flash BENAR-BENAR mengubah versi firmware.
        # (web kadang belum hidup di titik ini -> cek dilewati, bukan gagal)
        if wait_for_port(host, 80, timeout=75, verbose=False):
            okv, ckv = login_wait(host, timeout=60, quiet=True)
            if okv:
                res["software_after_flash"] = _read_info(host, ckv).get(
                    "SoftwareVersion", "")
                if res["software_after_flash"]:
                    log(f"Versi setelah flash: {res['software_after_flash']}", "OK")

    # --- 6) equipmode ---
    ui.step(6)
    with ui.Spinner("EquipMode.sh on"):
        ok1, r1 = run_sequence(host, "root", "admin", SEQ_EQUIPMODE_1, verbose=False)
    failed = _seq_failures(r1)
    ok2 = False
    if not failed:
        time.sleep(2)
        with ui.Spinner("restorehwmode.sh (mode default pabrik)"):
            ok2, r2 = run_sequence(host, "root", "admin", SEQ_EQUIPMODE_2, verbose=False)
        failed = _seq_failures(r2)
        # Firmware tanpa `sudo` -> ulangi tanpa sudo (mis. R022: "Command is not existed").
        if failed and all("sudo" in cmd for cmd, _ in failed):
            log("`sudo` tidak tersedia di firmware ini - coba restorehwmode.sh tanpa sudo.", "WARN")
            with ui.Spinner("restorehwmode.sh (tanpa sudo)"):
                ok2, r2 = run_sequence(host, "root", "admin", SEQ_EQUIPMODE_2_NOSUDO,
                                       verbose=False)
            failed = _seq_failures(r2)
    if failed:
        # Tidak ada perintah yang dijalankan, jadi tidak ada reboot untuk ditunggu.
        cmd, why = failed[0]
        log(f"Equipmode tidak bisa dijalankan: `{cmd}` -> {why}", "WARN")
        log("Lewati equipmode, lanjut ke set EPON (telnet).", "WARN")
        res["note"] = f"equipmode dilewati ({cmd} ditolak firmware)"
    elif not (ok1 or ok2):
        # Perintah tidak menjawab seperti biasa (timeout), tapi juga tidak menolak.
        # Equipmode TIDAK wajib untuk set EPON -> jangan buang modem karenanya.
        log("Equipmode tidak terkonfirmasi (timeout) - tetap lanjut ke set EPON.", "WARN")
        res["note"] = "equipmode tidak terkonfirmasi (dilewati)"
        with ui.Spinner("Menunggu modem siap"):
            host2 = wait_for_link(hosts=[host], timeout=180, quiet=True) or host
        host = host2
    else:
        log("EquipMode selesai. Modem reboot ...", "OK")
        _wait_reboot_start(host)
        # PENTING: selama equip mode, WEB UI MATI (cuma telnet yang hidup).
        # Menunggu port 80 di sini = menunggu selamanya (bug lama: batch stuck di step 6).
        with ui.Spinner("Menunggu modem kembali (via telnet)"):
            host2 = wait_for_telnet(hosts=[host], timeout=300, quiet=True)
        if not host2:
            res["status"], res["note"] = "failed", "modem tidak kembali setelah equipmode (telnet timeout 300s)"
            return res
        host = host2
        log(f"Modem kembali di {host} (via telnet)", "OK")

    # --- 7) set EPON (khusus telnet CLI) ---
    ui.step(7)
    with ui.Spinner("set upport mode 2 (EPON)"):
        oke, r3 = set_upport_with_fallback(host, mode=2, teardown=True)
    if not oke:
        # r3 berisi perintah yang dicoba + balasan firmware (bukan "cek respons di atas")
        why = str(r3).strip()
        log(f"Set EPON gagal: {why[:400]}", "ERR")
        res["status"], res["note"] = "failed", f"set upport mode gagal (telnet/web): {why[:160]}"
        return res
    if "web set.cgi" in str(r3):
        # jejak audit: mode di-set lewat web karena CLI tidak punya perintahnya
        res["note"] = "set EPON via web (CLI tanpa `set upport`)"
    log("Perintah EPON dikirim. Modem reboot ...", "OK")
    _wait_reboot_start(host)
    with ui.Spinner("Menunggu modem kembali (via telnet)"):
        host2 = wait_for_telnet(hosts=[host], timeout=300, quiet=True)
    if not host2:
        res["status"], res["note"] = "failed", "modem tidak kembali setelah set EPON (telnet timeout 300s)"
        return res
    host = host2

    # --- 8) verifikasi ---
    ui.step(8)
    ok = False
    cookie = ""
    # catatan dari step 6 (mis. "equipmode dilewati") tetap dibawa ke hasil akhir
    prev_note = res.get("note", "")
    prefix = f"{prev_note} | " if prev_note else ""
    with ui.Spinner("Verifikasi (menunggu web UI hidup)"):
        host2 = wait_for_link(hosts=[host], timeout=240, quiet=True)
        if host2:
            host = host2
            ok, cookie = login_wait(host, timeout=120, quiet=True)
    if ok:
        info2 = _read_info(host, cookie)
        res["software_final"] = info2.get("SoftwareVersion", "")
        try:
            mode = get_upport_mode(host, cookie)
        except Exception as e:
            # Koneksi web bisa putus sesaat setelah reboot; jangan matikan batch.
            log(f"Baca upport mode gagal: {type(e).__name__}", "WARN")
            mode = None
    else:
        mode = None

    if mode is None:
        # Web mati / kredensial web bukan default -> verifikasi lewat telnet.
        di = read_deviceinfo_telnet(host) or {}
        tm = str(di.get("UpPort mode") or di.get("UpPort Mode") or "").strip()
        if tm:
            mode = tm
            log(f"Verifikasi via telnet: UpPort mode={tm} "
                f"({UPPORT_NAMES.get(tm, '?')})", "OK")

    res["upport_mode"] = mode or "?"
    if mode == "2":
        via = "verifikasi telnet" if not ok else "mode=2"
        res["status"], res["note"] = "ok", prefix + f"EPON aktif ({via})"
    elif mode:
        res["status"], res["note"] = "warning", prefix + f"upport mode={mode} (bukan 2)"
    else:
        res["status"], res["note"] = "warning", prefix + "verifikasi gagal (web & telnet)"
    if ok and bin_use and res["software"] and res["software_final"] \
            and res["software"] == res["software_final"]:
        res["note"] += " | PERHATIAN: versi firmware tidak berubah"
        log(f"Versi firmware TIDAK berubah (tetap {res['software_final']}) - "
            f"flash sepertinya tidak berefek.", "WARN")
    res["host"] = host
    return res


def run_batch(xml, bin_path, backup_root=None, limit=0, once=False,
              dry_run=False, hosts=None, quiet=False, bin_map=None):
    """Loop station otomatis."""
    hosts = hosts or DEFAULT_HOSTS
    done = {}
    n = 0

    ui.setup_console()
    ui.banner("STATION MODE  ·  OTOMATIS COLOK-CABUT")
    ui.kv("config", xml)
    ui.kv("firmware", bin_path)
    if bin_map:
        for fam, path in sorted(bin_map.items()):
            ui.kv(f"  - {fam}", path or "(tidak diset)")
    ui.kv("hosts", ", ".join(hosts))
    ui.kv("anti-dobel", "Ya - berdasarkan Serial Number")
    if dry_run:
        ui.alert(["MODE UJI AMAN (dry-run) aktif.",
                  "Hanya login + backup. Modem TIDAK diubah."],
                 title="DRY-RUN", color="yellow", icon="!")
    ui.rule("menunggu modem")

    while True:
        with ui.Spinner("Menunggu modem terpasang"):
            host = wait_for_modem(hosts)
        ui.rule("modem terdeteksi")
        log(f"Modem terdeteksi di {host}", "OK")

        # identifikasi dulu supaya tidak proses modem yang sama 2x
        with ui.Spinner("Membaca identitas modem"):
            ok, cookie = login_wait(host, timeout=120, quiet=True)
        sn = ""
        info = {}
        if ok:
            info = _read_info(host, cookie)
            sn = info.get("SerialNumber", "")
        if sn and sn in done:
            log(f"Modem {short_serial(sn)} SUDAH pernah diproses. Cabut & colok modem berikutnya.", "WARN")
            wait_for_removal(hosts)
            continue

        n += 1
        ui.alert([f"MODEM #{n}   {ui.sym('dot')}   SN {short_serial(sn) or '?'}",
                  f"{info.get('ModelName', '?')}  {ui.sym('dot')}  host {host}"],
                 title="MULAI PROSES", color="cyan", icon=ui.sym("raquo"))

        try:
            res = process_one(host, xml, bin_path, backup_root=backup_root,
                              dry_run=dry_run, quiet=quiet, bin_map=bin_map)
        except Exception as e:
            # Mode stasiun tidak boleh mati karena satu gangguan tak terduga:
            # catat sebagai gagal, lalu lanjut menunggu modem berikutnya.
            log(f"Proses modem gagal tak terduga: {type(e).__name__}: {e}", "ERR")
            res = {"host": host, "serial": sn, "serial_short": short_serial(sn),
                   "model": info.get("ModelName", "?"), "upport_mode": "",
                   "status": "failed",
                   "note": f"error tak terduga: {type(e).__name__}"}
        res["index"] = n
        if res.get("serial"):
            done[res["serial"]] = res
        _csv_append(backup_root, res)

        if res["status"] == "ok":
            ui.success_big(res.get("serial_short") or "?", res.get("model", ""),
                           f"upport mode={res.get('upport_mode', '?')}")
        elif res["status"] == "dry-run":
            ui.alert([f"MODEM #{n}   {ui.sym('dot')}   SN {res.get('serial_short') or '?'}",
                      "Tidak ada perubahan pada modem.",
                      "",
                      f"{ui.sym('raquo') * 3}  CABUT modem ini untuk lanjut  {ui.sym('raquo') * 3}"],
                     title="UJI AMAN SELESAI", color="cyan", icon=ui.sym("raquo"))
        else:
            ui.fail_big(res.get("serial_short") or "?",
                        f"{res['status'].upper()} - {res['note']}")

        if once or (limit and n >= limit):
            log(f"Selesai {n} modem. Berhenti.")
            break

        with ui.Spinner("Menunggu modem dicabut"):
            wait_for_removal(hosts)
        ui.rule("siap untuk modem berikutnya")
        log("Modem sudah dicabut. Menunggu modem berikutnya ...", "OK")

    # ringkasan
    ui.rule("ringkasan")
    log(f"Total {n} modem diproses", "OK")
    rows = [("#" + str(r.get("index", "?")), r.get("serial_short", "?"),
             r.get("model", "?"), r["status"], r["note"]) for r in done.values()]
    if rows:
        ui.table(rows, headers=("#", "SERIAL", "MODEL", "STATUS", "KETERANGAN"))
    else:
        log("Tidak ada modem yang diproses.", "WARN")
    ui.rule()
    return 0
