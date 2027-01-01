"""Confirm the original AdGuard listener and its outer traffic, using only local metadata."""
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path


def owned(pid):
    result = set()
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            result.add(os.readlink(fd))
        except FileNotFoundError:
            continue
    return result


def ports(pid, listener):
    sockets = owned(pid)
    if f"socket:[{listener}]" not in sockets:
        raise SystemExit("A: original AdGuard listener changed")
    result = set()
    for name in ("tcp", "tcp6", "udp", "udp6"):
        protocol = 6 if name.startswith("tcp") else 17
        for row in Path("/proc/net", name).read_text().splitlines()[1:]:
            fields = row.split()
            if f"socket:[{fields[9]}]" in sockets:
                port = int(fields[1].split(":")[1], 16)
                if port != 14665:
                    result.add((protocol, port))
    return result


def observe(pid, listener, host, mode=None):
    # Read only L3/L4 headers in A's own namespace. Never save packets, peers or trace bodies.
    config = sys.stdin.buffer.read()
    origin = time.monotonic()
    due = origin
    first_failed = None
    for attempt in range(1, 17):
        if attempt > 4 and time.monotonic() - origin >= 7:
            break
        time.sleep(max(0, due - time.monotonic()))
        before = ports(pid, listener)
        seen = set()
        with socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(3)) as tap:
            tap.settimeout(0.1)
            started = time.monotonic()
            with subprocess.Popen([
                "curl", "-q", "-fs", "--noproxy", "", "--proxy", f"socks5h://{host}:14665",
                "--config", "-", "--connect-timeout", "3", "--max-time", "7",
                "-o", "/dev/null", "-w", "%{http_code}",
                "https://connectivity.cloudflareclient.com/cdn-cgi/trace",
            ], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as request:
                request.stdin.write(config)
                request.stdin.close()
                while request.poll() is None:
                    try:
                        packet, (iface, _, direction, *_) = tap.recvfrom(64)
                    except socket.timeout:
                        continue
                    if direction != socket.PACKET_OUTGOING or iface not in ("eth0", "CloudflareWARP"):
                        continue
                    if len(packet) < 24:
                        continue
                    if packet[0] >> 4 == 4:
                        offset, proto = (packet[0] & 15) * 4, packet[9]
                    elif packet[0] >> 4 == 6:
                        offset, proto = 40, packet[6]
                    else:
                        continue
                    if proto not in (6, 17) or len(packet) < offset + 4:
                        continue
                    src = int.from_bytes(packet[offset:offset+2], "big")
                    dst = int.from_bytes(packet[offset+2:offset+4], "big")
                    if dst == 443:
                        seen.add((iface, proto, src))
                code = request.stdout.read().decode().strip()
                rc = request.returncode
                ok = rc == 0 and code == "200"
                finished = time.monotonic()
                if not ok and first_failed is None:
                    first_failed = started
        after = ports(pid, listener)
        via = {iface for iface, proto, port in seen if (proto, port) in before | after}
        print(f"A attempt={attempt} listener=same HTTP200={ok} AdGuard_443={sorted(via)}", flush=True)
        print(f"A timing attempt={attempt} curl={rc} http={code} start_s={started-origin:.3f} "
              f"request_s={finished-started:.3f} elapsed_s={finished-origin:.3f}", flush=True)
        if "eth0" in via:
            if mode == "--single":
                raise SystemExit(22)
            raise SystemExit("A: direct AdGuard egress observed after WARP connected")
        if ok and via == {"CloudflareWARP"}:
            if first_failed is not None:
                elapsed = finished - first_failed
                print(f"A first_failed_start_to_verified_200_s={elapsed:.3f} within_3s={elapsed <= 3}")
            print("A authenticated SOCKS5h HTTP 200 + AdGuard traffic on CloudflareWARP PASS")
            return
        if mode == "--single":
            # A failed request triggers immediate withdrawal. Missing packet
            # evidence is a separate inconclusive test, never a business failure.
            raise SystemExit(21 if ok else 20)
        due = started + 0.25
    raise SystemExit("A: no conclusive AdGuard-over-WARP business evidence")


def verify(*, single=False):
    def read(*args):
        return subprocess.check_output(args, timeout=10, stderr=subprocess.DEVNULL).decode().strip()

    def identity():
        return read("docker", "inspect", "-f", "{{.State.Pid}} {{.State.StartedAt}}",
                    "adguardvpn_14665", "warp_14665")

    original = identity()
    pid = original.split()[0]
    logs = subprocess.check_output(["docker", "logs", "--timestamps", "warp_14665"],
                                   timeout=10, stderr=subprocess.STDOUT).decode(errors="replace")
    marks = re.findall(r"^(\S+) WARP-A direct HTTP=200 consecutive=(\d+)$", logs, re.M)
    listeners = re.findall(r"^\S+ WARP-A stable>=3s listener=(\d+) starting warp-svc$", logs, re.M)
    if not listeners or [n for _, n in marks[-4:]] != list("1234"):
        raise SystemExit("A: no verified direct stability window")
    print(f"A direct HTTP 200 x4 first={marks[-4][0]} last={marks[-1][0]} minimum=3s", flush=True)
    host = read("docker", "exec", "warp_14665", "printenv", "A_HOST")
    for phase in ("before", "after"):
        status = read("docker", "exec", "warp_14665", "warp-cli", "--accept-tos", "status")
        if "Status update: Connected" not in status.splitlines() or identity() != original:
            raise SystemExit("A: WARP not connected or container identity changed")
        if phase == "before":
            config = 'proxy-user = "{}:{}"\n'.format(os.environ["SOCKS_USERNAME"], os.environ["SOCKS_PASSWORD"])
            subprocess.run(["sudo", "nsenter", "-t", pid, "-n", "--", "python3", "-I",
                            str(Path(__file__).resolve()), pid, listeners[-1], host, *(["--single"] if single else [])],
                           input=config.encode(), timeout=45, check=True)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        verify()
    else:
        observe(*sys.argv[1:])
