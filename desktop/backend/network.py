import socket
import subprocess
import platform
import re
from typing import Any, Dict, List

import psutil

from .paths import DEFAULT_HOSTS, MODEM_SUBNETS

try:
    # reuse flasher detection when available
    from steps.modem_http import detect_modem
except Exception:
    detect_modem = None


def _is_loopback(name: str, addrs) -> bool:
    if name.lower() in ("lo", "loopback"):
        return True
    for a in addrs:
        if a.family == socket.AF_INET and a.address.startswith("127."):
            return True
    return False


def _guess_kind(name: str) -> str:
    n = name.lower()
    if n.startswith(("wl", "wlan", "wifi")) or "wi-fi" in n or "wifi" in n or "wireless" in n:
        return "wifi"
    if n.startswith(("eth", "en", "em")) or "ethernet" in n or n.startswith("usb") or "lan" in n:
        return "ethernet"
    return "other"


def _has_modem_subnet(ipv4_addrs: List[str]) -> bool:
    return any(ip.startswith(MODEM_SUBNETS) for ip in ipv4_addrs)


def get_interfaces() -> Dict[str, Any]:
    stats = psutil.net_if_stats()
    addrs = psutil.net_if_addrs()
    interfaces = []
    for name, st in stats.items():
        if_addrs = addrs.get(name, [])
        if _is_loopback(name, if_addrs):
            continue
        ipv4 = [a.address for a in if_addrs if a.family == socket.AF_INET]
        mac = [a.address for a in if_addrs if getattr(a, "family", None) == getattr(psutil, "AF_LINK", -1) or a.family == getattr(socket, "AF_PACKET", -1)]
        # Windows uses AF_LINK sometimes as -1 placeholder; fallback scan
        if not mac:
            for a in if_addrs:
                fam = getattr(a, 'family', None)
                if fam is not None and fam not in (socket.AF_INET, getattr(socket, 'AF_INET6', 10)):
                    if a.address and a.address not in ('00:00:00:00:00:00', ''):
                        mac.append(a.address)
        is_up = bool(getattr(st, "isup", False))
        speed = getattr(st, "speed", 0) or 0
        kind = _guess_kind(name)
        modem_subnet = _has_modem_subnet(ipv4)
        interfaces.append({
            "name": name,
            "kind": kind,
            "is_up": is_up,
            "speed_mbps": speed if speed > 0 else None,
            "ipv4": ipv4,
            "mac": mac[0] if mac else None,
            "has_modem_subnet_ip": modem_subnet,
        })

    # sort: ethernet with modem subnet first, then up ethernet, then others
    def sort_key(it):
        eth = 0 if it["kind"] == "ethernet" else 1
        ready = 0 if it["has_modem_subnet_ip"] else 1
        up = 0 if it["is_up"] else 1
        return (ready, eth, up, it["name"])
    interfaces.sort(key=sort_key)

    found_hosts = []
    try:
        if detect_modem:
            found_hosts = detect_modem(DEFAULT_HOSTS, verbose=False)
    except Exception:
        found_hosts = []

    modem_network_ready = bool(found_hosts) or any(i["is_up"] and i["has_modem_subnet_ip"] for i in interfaces)
    ethernet_connected = any(i["kind"] == "ethernet" and i["is_up"] for i in interfaces)
    any_modem_subnet_ip = any(i["has_modem_subnet_ip"] for i in interfaces)

    return {
        "interfaces": interfaces,
        "ethernet_connected": ethernet_connected,
        "any_modem_subnet_ip": any_modem_subnet_ip,
        "modem_hosts_detected": found_hosts,
        "modem_network_ready": modem_network_ready,
        "target_hosts": DEFAULT_HOSTS,
    }
