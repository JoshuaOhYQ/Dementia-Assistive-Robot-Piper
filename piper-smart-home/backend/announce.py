"""Announce this computer on the network as  piper-home.local  (mDNS).

The house board and the fall board look this name up to find the MQTT broker, so
nothing has to be re-flashed when the laptop gets a new IP address. If the name
can't be found, they use the fixed address written in their own settings.

(The voice board does the same with piper-server.local, announced by robot_server.)
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import time

log = logging.getLogger("piper.mdns")
NAME = os.getenv("PIPER_HOME_NAME", "piper-home")
RESCAN_S = 5
_live: dict = {}


def _ips() -> set[str]:
    import ifaddr
    return {ip.ip for a in ifaddr.get_adapters() for ip in a.ips
            if isinstance(ip.ip, str) and not ip.ip.startswith(("127.", "169.254."))}


def _rescan(port: int):
    from zeroconf import ServiceInfo, Zeroconf
    now = _ips()
    for ip in now - set(_live):
        zc = None
        try:
            zc = Zeroconf(interfaces=[ip])
            zc.register_service(ServiceInfo(
                "_piper-mqtt._tcp.local.", f"{NAME}._piper-mqtt._tcp.local.",
                addresses=[socket.inet_aton(ip)], port=port, server=f"{NAME}.local."),
                allow_name_change=True)
            _live[ip] = zc
            log.info("announcing %s.local -> %s", NAME, ip)
        except Exception as e:                              # noqa: BLE001
            log.warning("could not announce %s.local on %s: %s", NAME, ip, e)
            if zc is not None:
                zc.close()
    for ip in set(_live) - now:
        try:
            _live.pop(ip).close()
        except Exception:                                   # noqa: BLE001
            pass


def start(port: int = 1883) -> bool:
    try:
        import zeroconf                                     # noqa: F401
    except ImportError:
        log.warning("zeroconf is not installed: the boards will use their fixed IP")
        return False

    def run():
        while True:
            try:
                _rescan(port)
            except Exception:                               # noqa: BLE001
                log.exception("mDNS")
            time.sleep(RESCAN_S)
    threading.Thread(target=run, daemon=True).start()
    return True
