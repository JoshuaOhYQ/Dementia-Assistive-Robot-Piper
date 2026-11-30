"""
PIPER - announce this PC on the network as  piper-server.local  (mDNS).

The ESP32 looks that name up instead of using a hard-coded IP, so the
sketch keeps working when the laptop gets a new address (different
Wi-Fi, or the campus network handing out a new one).

The name is announced separately on every network this PC is on, each
time with the PC's address *on that network*. That matters for the
Windows Mobile Hotspot: the laptop is 192.168.137.1 to the ESP32 on
the hotspot, but something else on the campus Wi-Fi. Networks that
appear later (hotspot switched on after the server started) are picked
up within a few seconds.

Needs the `zeroconf` package. Without it (or if the network blocks
multicast, which some campus networks do) the ESP32 falls back to the
SERVER_IP_FALLBACK set in its sketch.
"""

import threading

from config import MDNS_HOSTNAME

RESCAN_SECONDS = 5

_lock = threading.Lock()
_port = None
_announcers = {}          # ip -> Zeroconf instance answering on that network


def hostname():
    """The name the ESP32 looks up, e.g. 'piper-server.local'."""
    return f"{MDNS_HOSTNAME}.local"


def _lan_ips():
    """IPv4 addresses of this PC's network adapters (no loopback/link-local)."""
    import ifaddr

    ips = set()
    for adapter in ifaddr.get_adapters():
        for ip in adapter.ips:
            if not isinstance(ip.ip, str):      # IPv6 entries are tuples
                continue
            if ip.ip.startswith(("127.", "169.254.")):
                continue
            ips.add(ip.ip)
    return ips


def _announce_on(ip):
    import socket
    from zeroconf import ServiceInfo, Zeroconf

    info = ServiceInfo(
        "_piper._tcp.local.",
        f"{MDNS_HOSTNAME}._piper._tcp.local.",
        addresses=[socket.inet_aton(ip)],
        port=_port,
        server=f"{MDNS_HOSTNAME}.local.",
    )

    try:
        zc = Zeroconf(interfaces=[ip])
        # allow_name_change: if another PC already claims the name,
        # don't crash the voice chat over it
        zc.register_service(info, allow_name_change=True)
    except Exception as e:
        print(f"[mDNS] Could not announce {hostname()} on {ip}: {e}")
        return

    _announcers[ip] = zc
    print(f"[mDNS] Announcing {hostname()} -> {ip}")


def _rescan():
    """Start announcing on new networks, stop on ones that went away."""
    try:
        current = _lan_ips()
    except Exception as e:
        print(f"[mDNS] Could not list network adapters: {e}")
        return

    for ip in sorted(current - set(_announcers)):
        _announce_on(ip)

    for ip in sorted(set(_announcers) - current):
        print(f"[mDNS] Network {ip} is gone, no longer announcing there.")
        try:
            _announcers.pop(ip).close()
        except Exception:
            pass


def _watch():
    import time

    while True:
        time.sleep(RESCAN_SECONDS)
        with _lock:
            _rescan()


def advertise(port):
    """
    Answer mDNS queries for piper-server.local on every network.

    Safe to call more than once (only the first call does anything).
    Returns True if the name is being announced somewhere.
    """
    global _port

    with _lock:
        if _port is not None:
            return bool(_announcers)

        try:
            import zeroconf  # noqa: F401
        except ImportError:
            print(
                "[mDNS] 'zeroconf' is not installed (pip install zeroconf).\n"
                "       The ESP32 will have to use SERVER_IP_FALLBACK."
            )
            return False

        _port = port
        _rescan()

    threading.Thread(target=_watch, daemon=True).start()
    return bool(_announcers)
