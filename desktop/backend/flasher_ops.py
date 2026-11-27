import os
import re
import sys
import time
import argparse
import traceback
import builtins
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, List, Optional

from .paths import FLASHER_DIR, REPO_ROOT, BACKUP_ROOT, DEFAULT_HOSTS, ensure_dirs

# Import flasher modules
from steps.modem_http import (
    detect_modem, login_host, try_login_any_host, get_device_info, short_serial,
    download_config, upload_xml_auto, upload_firmware, get_upport_mode,
    set_upport_mode_http, upload_config_xml
)
from steps.wait_reboot import wait_for_up, wait_for_port, port_open, wait_reboot
from steps.telnet_client import run_sequence
from steps.batch import (
    login_wait, wait_for_telnet, wait_for_removal, wait_for_modem,
    pick_bin, fw_family, _csv_append,
    SEQ_EQUIPMODE_1, SEQ_EQUIPMODE_2, SEQ_EPON_EPON, SEQ_REBOOT
)
from steps import ui as ui_mod

XML_NAMES = ("defaultconfig.xml", "1_1010.xml", "hw_ctree.xml", "config.xml")
BIN_NAMES = ("2 - R022.bin", "R022.bin", "firmware.bin")


def find_file(names, dirs=None):
    dirs = dirs or (FLASHER_DIR, REPO_ROOT)
    for d in dirs:
        for n in names:
            p = os.path.join(d, n)
            if os.path.isfile(p):
                return p
    return os.path.join(FLASHER_DIR, names[0])


def hosts_from(params: Dict[str, Any]) -> List[str]:
    host = params.get("host") or params.get("hosts")
    if isinstance(host, list):
        return host
    if isinstance(host, str) and host and host != "auto":
        return [host]
    return list(DEFAULT_HOSTS)


@contextmanager
def capture_ui(job):
    """Monkeypatch steps.ui to emit events to job instead of printing spinners/banners."""
    orig = {}
    names = ["log", "step", "banner", "alert", "success_big", "fail_big", "kv", "rule", "table", "setup_console", "wait_line"]

    def emit_log(msg, level="INFO"):
        job.emit({"type": "log", "level": level, "message": str(msg)})

    def emit_step(n, title=None, total=8):
        t = title
        try:
            if not t:
                names_map = getattr(ui_mod, "_STEP_NAMES", [])
                if 1 <= n <= len(names_map):
                    t = names_map[n-1]
        except Exception:
            pass
        job.emit({"type": "step", "step": n, "total": total, "title": t or ""})
        emit_log(f"STEP {n}/{total} {t or ''}".strip(), "STEP")

    def emit_banner(subtitle=""):
        job.emit({"type": "banner", "subtitle": subtitle})

    def emit_alert(lines, title="", color="yellow", icon=""):
        if isinstance(lines, str):
            lines = [lines]
        job.emit({"type": "alert", "title": title, "color": color, "lines": [str(x) for x in lines]})
        for ln in lines:
            emit_log(f"[{title}] {ln}" if title else str(ln), "WARN" if color in ("yellow","red") else "INFO")

    def emit_success_big(serial, model="", extra=""):
        job.emit({"type": "result_banner", "status": "ok", "serial": serial, "model": model, "extra": extra})
        emit_log(f"BERHASIL: SN {serial} {model} {extra}".strip(), "OK")

    def emit_fail_big(serial, note=""):
        job.emit({"type": "result_banner", "status": "failed", "serial": serial, "note": note})
        emit_log(f"GAGAL: SN {serial} {note}".strip(), "ERR")

    def noop(*a, **k):
        return None

    class DummySpinner:
        def __init__(self, msg=""):
            self.msg = msg
        def __enter__(self):
            if self.msg:
                job.emit({"type": "spinner", "message": str(self.msg), "state": "start"})
            return self
        def __exit__(self, exc_type, exc, tb):
            if self.msg:
                job.emit({"type": "spinner", "message": str(self.msg), "state": "end"})
            return False

    patches = {
        "log": emit_log,
        "step": emit_step,
        "banner": emit_banner,
        "alert": emit_alert,
        "success_big": emit_success_big,
        "fail_big": emit_fail_big,
        "kv": lambda k, v, **kw: emit_log(f"{k}: {v}", "INFO"),
        "rule": lambda label="", **kw: emit_log(f"--- {label} ---" if label else "---", "INFO"),
        "table": noop,
        "setup_console": noop,
        "wait_line": lambda msg: emit_log(str(msg), "INFO"),
        "Spinner": DummySpinner,
    }
    try:
        for k, v in patches.items():
            if hasattr(ui_mod, k):
                orig[k] = getattr(ui_mod, k)
            setattr(ui_mod, k, v)
        yield
    finally:
        for k, v in orig.items():
            setattr(ui_mod, k, v)


# ---------- operations ----------

def op_detect(params: Dict[str, Any], job=None):
    hosts = hosts_from(params)
    found = detect_modem(hosts, verbose=False)
    details = []
    for h in found:
        info = {"host": h}
        try:
            ok, cookie = login_host(h, verbose=False)
            info["login"] = ok
            if ok:
                dev = get_device_info(h, cookie) or {}
                info.update({
                    "serial": dev.get("SerialNumber"),
                    "serial_short": short_serial(dev.get("SerialNumber", "")),
                    "model": dev.get("ModelName"),
                    "software": dev.get("SoftwareVersion"),
                    "mac": dev.get("Mac"),
                    "upport_mode": get_upport_mode(h, cookie),
                })
        except Exception as e:
            info["login_error"] = str(e)
        details.append(info)
    return {"status": "ok" if found else "warning", "hosts_found": found, "devices": details, "note": "Modem terdeteksi" if found else "Tidak ada modem terdeteksi"}


def op_backup(params: Dict[str, Any], job=None):
    host = hosts_from(params)[0]
    ok, cookie = login_host(host, verbose=False)
    if not ok:
        return {"status": "failed", "note": f"Login gagal ke {host}"}
    ts = time.strftime("%Y%m%d_%H%M%S")
    out = params.get("out")
    if not out:
        ensure_dirs()
        # try to get serial for folder
        info = get_device_info(host, cookie) or {}
        sn = short_serial(info.get("SerialNumber", ""))
        d = os.path.join(BACKUP_ROOT, sn or host.replace('.', '_'))
        os.makedirs(d, exist_ok=True)
        out = os.path.join(d, f"config_{host}_{ts}.bin")
    else:
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    okb, infob = download_config(host, cookie, out, verbose=False)
    if okb:
        return {"status": "ok", "note": infob, "path": out, "host": host}
    return {"status": "failed", "note": str(infob), "host": host}


def op_upload_xml(params: Dict[str, Any], job=None):
    xml = params.get("xml") or find_file(XML_NAMES)
    if not os.path.isfile(xml):
        return {"status": "failed", "note": f"File config tidak ada: {xml}"}
    hosts = hosts_from(params)
    ok = upload_xml_auto(xml, hosts=hosts, verbose=False)
    return {"status": "ok" if ok else "failed", "note": "Upload config selesai" if ok else "Upload config gagal", "xml": xml}


def op_flash_web(params: Dict[str, Any], job=None):
    host = hosts_from(params)[0]
    binp = params.get("bin") or params.get("firmware") or find_file(BIN_NAMES)
    if not os.path.isfile(binp):
        return {"status": "failed", "note": f"File firmware tidak ada: {binp}"}
    ok, cookie = login_host(host, verbose=False)
    if not ok:
        return {"status": "failed", "note": f"Login gagal ke {host}"}
    okf, text = upload_firmware(host, cookie, binp, verbose=False)
    if okf and not params.get("no_wait", False):
        wait_for_up(host, timeout=120, verbose=False)
    return {"status": "ok" if okf else "failed", "note": "Firmware diterima" if okf else "Firmware ditolak/gagal", "response": " ".join(str(text).split())[:300], "bin": binp, "host": host}


def op_equipmode(params: Dict[str, Any], job=None):
    host = hosts_from(params)[0]
    ok1, _ = run_sequence(host, "root", "admin", SEQ_EQUIPMODE_1, verbose=False)
    time.sleep(2)
    ok2, _ = run_sequence(host, "root", "admin", SEQ_EQUIPMODE_2, verbose=False)
    if not params.get("no_wait", False):
        time.sleep(10)
        wait_for_telnet(hosts=[host], timeout=300, quiet=True)
    st = "ok" if (ok1 or ok2) else "failed"
    return {"status": st, "note": "EquipMode selesai" if st=="ok" else "EquipMode gagal", "host": host}


def op_epon(params: Dict[str, Any], job=None):
    host = hosts_from(params)[0]
    mode = params.get("mode", "epon")
    mode_map = {"gpon": "1","epon": "2","xpon": "4","lan1":"3","lan2":"3","lan3":"3","lan4":"3"}
    upport_map = {"gpon": "0x102001","epon": "0x102001","xpon": "0x102001","lan1":"0x00000001","lan2":"0x00000002","lan3":"0x00000003","lan4":"0x00000004"}
    mode_val = mode_map.get(mode, "2")
    upport_val = upport_map.get(mode, "0x102001")
    seq = ["su", f"set upport mode {mode_val} upportid {upport_val}", "shell","EquipMode.sh off","reboot","exit","reset"]
    oke, _ = run_sequence(host, "root", "admin", seq, verbose=False)
    if not params.get("no_wait", False):
        time.sleep(10)
        wait_for_telnet(hosts=[host], timeout=300, quiet=True)
    return {"status": "ok" if oke else "failed", "note": f"Set mode {mode} {'berhasil' if oke else 'gagal'}", "host": host, "mode": mode}


def op_upport_web(params: Dict[str, Any], job=None):
    host = hosts_from(params)[0]
    ok, cookie = login_host(host, verbose=False)
    if not ok:
        return {"status": "failed", "note": f"Login gagal ke {host}"}
    mode_map = {"gpon": 1, "epon": 2, "xpon": 4, "lan": 3, "wifi": 8}
    mode_name = params.get("mode", "epon")
    mode = mode_map.get(mode_name, 2)
    oku, text = set_upport_mode_http(host, cookie, mode, reboot=True, verbose=False)
    if oku and not params.get("no_wait", False):
        wait_for_up(host, timeout=120, verbose=False)
    return {"status": "ok" if oku else "failed", "note": f"Upport {mode_name} {'dikirim' if oku else 'gagal'}", "response": " ".join(str(text).split())[:300], "host": host}


def op_reboot(params: Dict[str, Any], job=None):
    host = hosts_from(params)[0]
    ok = False
    for seq in (["reboot"], ["su", "reboot"], ["su", "shell", "reboot"]):
        ok, _ = run_sequence(host, "root", "admin", seq, verbose=False)
        if ok:
            break
    if ok and not params.get("no_wait", False):
        time.sleep(5)
        wait_for_up(host, timeout=120, verbose=False)
        wait_for_port(host, 23, timeout=120, verbose=False)
    return {"status": "ok" if ok else "failed", "note": "Reboot dikirim" if ok else "Reboot gagal", "host": host}


# ---- controlled batch (reuses process_one) ----

def op_batch(params: Dict[str, Any], job):
    hosts = hosts_from(params)
    xml = params.get("xml") or find_file(XML_NAMES)
    binp = params.get("bin") or find_file(BIN_NAMES)
    bin_map = {}
    for fam, key in (("R020","bin_r020"),("R022","bin_r022")):
        p = params.get(key)
        if p and os.path.isfile(p):
            bin_map[fam] = os.path.abspath(p)
    dry_run = bool(params.get("dry_run", False))
    once = bool(params.get("once", False))
    limit = int(params.get("limit") or 0)

    if not dry_run:
        if not params.get("xml") and not os.path.isfile(xml):
            return {"status": "failed", "note": f"File config tidak ada: {xml}"}
        if not params.get("bin") and not os.path.isfile(binp) and not bin_map:
            return {"status": "failed", "note": f"File firmware tidak ada: {binp}"}

    from steps.batch import process_one, login_wait, wait_for_modem, wait_for_removal

    ensure_dirs()
    backup_root = BACKUP_ROOT
    done = {}
    n = 0
    job.emit({"type": "log", "level": "INFO", "message": "Mode batch dimulai"})
    while not job.cancel_event.is_set():
        job.emit({"type": "batch_state", "state": "waiting_modem"})
        host = wait_for_modem(hosts)
        if job.cancel_event.is_set():
            break
        job.emit({"type": "log", "level": "OK", "message": f"Modem terdeteksi di {host}"})

        ok, cookie = login_wait(host, timeout=120, quiet=True)
        sn = ""
        info = {}
        if ok:
            info = get_device_info(host, cookie) or {}
            sn = info.get("SerialNumber", "")
        if sn and sn in done:
            job.emit({"type": "log", "level": "WARN", "message": f"Modem {short_serial(sn)} sudah diproses. Cabut & colok berikutnya."})
            job.emit({"type": "batch_state", "state": "waiting_removal"})
            wait_for_removal(hosts)
            continue

        n += 1
        job.emit({"type": "batch_state", "state": "processing", "index": n, "serial": short_serial(sn), "host": host, "model": info.get("ModelName")})
        res = process_one(host, xml, binp, backup_root=backup_root, dry_run=dry_run, quiet=True, bin_map=bin_map or None)
        res["index"] = n
        if sn and not res.get("serial"):
            res["serial"] = sn
            res["serial_short"] = short_serial(sn)
        if res.get("serial"):
            done[res["serial"]] = res
        # record run in history db
        from .history import add_run
        add_run(job.id, res)
        job.runs.append(res)
        job.emit({"type": "run_result", "result": res})

        if once or (limit and n >= limit):
            break
        job.emit({"type": "batch_state", "state": "waiting_removal"})
        wait_for_removal(hosts)
        job.emit({"type": "batch_state", "state": "ready_next"})

    summary = {"processed": n, "results": list(done.values())}
    st = "stopped" if job.cancel_event.is_set() else "ok"
    if any(r.get("status") == "failed" for r in done.values()):
        st = "warning" if done else "failed"
    return {"status": st, "note": f"Batch selesai: {n} modem", "count": n, **summary}


ACTIONS = {
    "detect": op_detect,
    "backup": op_backup,
    "upload_xml": op_upload_xml,
    "upload-xml": op_upload_xml,
    "flash_web": op_flash_web,
    "flash-web": op_flash_web,
    "equipmode": op_equipmode,
    "epon": op_epon,
    "upport_web": op_upport_web,
    "upport-web": op_upport_web,
    "reboot": op_reboot,
    "batch": op_batch,
}


def run_action(job):
    action = job.action
    fn = ACTIONS.get(action)
    if not fn:
        raise ValueError(f"Unknown action: {action}")
    job.emit({"type": "log", "level": "INFO", "message": f"Menjalankan aksi: {action}"})
    with capture_ui(job):
        result = fn(job.params or {}, job)
    if isinstance(result, dict):
        # record single actions as run too (except detect which has devices list)
        if action != "batch" and action != "detect":
            from .history import add_run
            run = {
                "time": datetime.now().isoformat(timespec="seconds"),
                "host": result.get("host") or (hosts_from(job.params or {})[:1] or [None])[0],
                "status": result.get("status", "ok"),
                "note": result.get("note", action),
                "serial": result.get("serial", ""),
                "serial_short": result.get("serial_short", ""),
                "model": result.get("model", ""),
                "software": result.get("software", ""),
                "backup_path": result.get("path", ""),
                "firmware_used": result.get("bin", ""),
            }
            add_run(job.id, run)
    job.emit({"type": "result", "result": result})
    return result
