"""B1.7/8 short-lived link witness inside the hosted A holder only.
Keep the namespace pinned across the experiment. A lost event, failed cleanup
or wrong namespace invalidates the control. Compare binding before tuning delays.
Only B1.8 may create a private nft table. No route or link is modified here.
"""
import json
import os
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time

DEV = "CloudflareWARP"
clock = time.monotonic
TABLE = "inet B18_OUTAGE"
# One inet transaction for both families. Leave loopback, SOCKS and bridge DNS alone.
RULES = f"""create table {TABLE}
add chain {TABLE} outside_out {{ type filter hook output priority -150; policy accept; }}
add chain {TABLE} outside_in {{ type filter hook input priority -150; policy accept; }}
add rule {TABLE} outside_out oifname "eth0" ip daddr != 10.53.0.0/24 counter drop
add rule {TABLE} outside_out oifname "eth0" ip6 daddr != fd53::/64 counter drop
add rule {TABLE} outside_in iifname "eth0" ip saddr != 10.53.0.0/24 counter drop
add rule {TABLE} outside_in iifname "eth0" ip6 saddr != fd53::/64 counter drop
"""


def nft(batch, check=False):
    subprocess.run(["nft", *(["-c"] if check else []), "-f", "-"], text=True, input=batch,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=3)


def dropped():
    data = subprocess.check_output(["nft", "-j", "list", "table", "inet", "B18_OUTAGE"],
                                   stderr=subprocess.DEVNULL, timeout=2)
    return sum(expr["counter"]["packets"] for obj in json.loads(data)["nftables"]
               for expr in obj.get("rule", {}).get("expr", []) if "counter" in expr)


def current():
    return next((idx for idx, dev in socket.if_nameindex() if dev == DEV), 0)


def deleted(link, index):
    # RTMGRP_LINK catches even a delete/recreate between two polls with a reused index.
    lost = False
    while select.select([link], [], [], 0)[0]:
        data, _, flags, peer = link.recvmsg(262144)
        if peer[0] or flags & socket.MSG_TRUNC:
            raise RuntimeError("link event loss")
        pos = 0
        while pos < len(data):
            size, kind = struct.unpack_from("=IH", data, pos)
            if size < 16 or pos + size > len(data) or kind in (2, 4):
                raise RuntimeError("bad link event")
            if kind == 17 and struct.unpack_from("=i", data, pos + 20)[0] == index:
                lost = True
            pos += (size + 3) & ~3
    return lost


def interrupt(*_):
    raise SystemExit(1)


def witness(link, leg, index):
    changed = False
    start = end = None
    packets = 0
    installed = False
    if leg == "B1.8":
        if not shutil.which("nft"):
            raise RuntimeError("nft missing")
        nft(RULES, check=True)
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGHUP, interrupt)
    try:
        while True:
            changed |= deleted(link, index)
            device = current()
            changed |= device != index
            if installed and clock() >= start + 8:
                nft(f"delete table {TABLE}\n")
                end = clock()
                installed = False
            if installed and not packets and clock()-start >= 1:
                packets = dropped()
            delay = max(0, min(0.2, start + 8 - clock())) if installed else 0.2
            ready = select.select([link, sys.stdin], [], [], delay)[0]
            if sys.stdin not in ready:
                continue
            command = sys.stdin.readline().strip()
            if not command:
                return
            if command == "block" and leg == "B1.8" and start is None and not changed:
                nft(RULES)
                installed = True
                start = clock()
            elif command != "poll":
                raise RuntimeError("unexpected request")
            device = current()
            changed |= deleted(link, index) or device != index
            print(json.dumps([device, changed, start, end, packets]), flush=True)
    finally:
        if installed:
            nft(f"delete table {TABLE}\n")


def main(leg, pid, expected, old):
    ns = os.readlink("/proc/self/ns/net")
    if (leg not in ("B1.7", "B1.8") or not pid.isdecimal() or int(pid) <= 1 or ns != expected
            or ns == os.readlink("/proc/1/ns/net") or ns != os.readlink(f"/proc/{pid}/ns/net")
            or not os.path.exists("/sys/class/net") or not int(old)):
        raise RuntimeError("refusing unsafe namespace")
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE) as link:
        link.bind((0, 1))
        if current() != int(old) or not socket.if_nametoindex("eth0"):
            raise RuntimeError("wrong network")
        witness(link, leg, int(old))


if __name__ == "__main__":
    main(*sys.argv[1:])
