"""B1.2: one natural WARP A device replacement, no AdGuard control actions."""
import ipaddress
import json
import os
from pathlib import Path
import re
import runpy
import select
import socket
import struct
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
rec = runpy.run_path(str(HERE / "warp-recovery.py"))
owned = runpy.run_path(str(HERE / "warp-a-egress.py"))["owned"]
DEV = "CloudflareWARP"
clock = time.monotonic


def address(raw):
    ip = ipaddress.ip_address(raw)
    return str(getattr(ip, "ipv4_mapped", None) or ip)


def diag(family, proto):
    # Linux sock_diag.h / inet_diag.h. Read the kernel's numeric idiag_if even
    # if the old device can no longer be resolved by name.
    req = struct.pack("=BBBBI48x", family, proto, 0, 0, 0xffffffff)
    header = struct.pack("=IHHII", 16 + len(req), 20, 0x301, 1, 0)
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 4) as nl:
        nl.settimeout(2)
        nl.sendto(header + req, (0, 0))
        while True:
            data, _, flags, sender = nl.recvmsg(262144)
            if flags & socket.MSG_TRUNC or sender[0]:
                raise RuntimeError("invalid diagnostic dump")
            pos = 0
            while pos < len(data):
                size, kind, attrs, seq, _ = struct.unpack_from("=IHHII", data, pos)
                if size < 16 or pos + size > len(data) or seq != 1 or attrs & 0x10:
                    raise RuntimeError("incomplete diagnostic dump")
                row = data[pos+16:pos+size]
                pos += (size + 3) & ~3
                if kind == 3:
                    if row and struct.unpack_from("=i", row)[0]:
                        raise RuntimeError("diagnostic dump failed")
                    return
                if kind != 20 or len(row) < 72 or row[0] != family:
                    raise RuntimeError("unexpected socket diagnostic")
                sport, dport = struct.unpack_from("!HH", row, 4)
                width = 4 if family == socket.AF_INET else 16
                local = address(row[8:8+width])
                peer = address(row[24:24+width])
                index, cookie = struct.unpack_from("=IQ", row, 40)
                inode = struct.unpack_from("=I", row, 68)[0]
                yield inode, cookie, index, proto, local, sport, peer, dport


def sockets(pid, listener):
    fds = owned(pid)
    if f"socket:[{listener}]" not in fds:
        raise RuntimeError("lost original AdGuard listener")
    return {row for family in (socket.AF_INET, socket.AF_INET6) for proto in (6, 17)
            for row in diag(family, proto) if f"socket:[{row[0]}]" in fds and row[5] != 14665}


def flow(packet, link):
    iface, _, direction, *_ = link
    if iface not in ("eth0", DEV) or len(packet) < 24:
        return
    if packet[0] >> 4 == 4 and not int.from_bytes(packet[6:8], "big") & 0x1fff:
        offset, proto, src, dst = (packet[0] & 15) * 4, packet[9], packet[12:16], packet[16:20]
    elif packet[0] >> 4 == 6:
        offset, proto, src, dst = 40, packet[6], packet[8:24], packet[24:40]
    else:
        return
    if proto not in (6, 17) or len(packet) < offset + 4:
        return
    sport, dport = struct.unpack_from("!HH", packet, offset)
    tx = direction == socket.PACKET_OUTGOING
    if not tx:
        src, dst, sport, dport = dst, src, dport, sport
    if dport == 443:
        return iface, tx, proto, address(src), sport, address(dst), dport


def worker(pid, listener, mode):
    # Only this short-lived observer enters A's network namespace. Its stdout
    # is a private pipe. No endpoint, payload or account is written to logs.
    def identity():
        ticks = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
        ns = os.stat("/proc/self/ns/net").st_ino
        index = next((i for i, name in socket.if_nameindex() if name == DEV), 0)
        return ticks, ns, index

    start = identity()
    before = sockets(pid, listener)
    seen = set()
    if mode == "probe":
        with socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(3)) as tap:
            print("READY", flush=True)
            while True:
                ready, _, _ = select.select([tap, sys.stdin], [], [], 8)
                if sys.stdin in ready:
                    break
                if not ready:
                    raise RuntimeError("probe control timed out")
                item = flow(*tap.recvfrom(64))
                if item:
                    seen.add(item)
    after = sockets(pid, listener)
    if start != identity():
        raise RuntimeError("identity or device changed during sample")
    print(json.dumps([start, list(before), list(after), list(seen)]))


def inspect_a(pid, listener, probe=False):
    cmd = ["sudo", "-n", "nsenter", "-t", pid, "-n", "--", "python3", "-I",
           str(Path(__file__).resolve()), pid, listener, "probe" if probe else "snapshot"]
    result = None
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
        if probe:
            if proc.stdout.readline().strip() != "READY":
                raise RuntimeError("observer unavailable")
            result = rec["probe"](14665)
        output, _ = proc.communicate("stop\n" if probe else None, timeout=10)
        if proc.returncode:
            raise RuntimeError("observer failed")
    identity, before, after, seen = json.loads(output)
    return identity, set(map(tuple, before)), set(map(tuple, after)), seen, result


def correlate(since, rows, seen, *, static=False):
    label = "B1.3" if static else "B1.2"
    # Match the SOCKS request to the endpoint tunnel, not a control connection.
    logs = subprocess.check_output(["docker", "logs", "--since", f"{since:.6f}", rec["AD"]],
                                   stderr=subprocess.STDOUT, timeout=8).decode(errors="replace")
    tunnels = re.findall(r"TUNNEL upstream_handler: \[\d+\] \[L:\d+-R:(\d+)\] Successfully made tunnel \(endpoint upstream\)", logs)
    if len(tunnels) != 1 or not re.search(r"SOCKS5_LISTENER .*Connection succeeded", logs):
        print(f"{label} inconclusive=tunnel_or_socks tunnels={len(tunnels)}")
        return None
    closed = set(re.findall(r"H([23])_UPSTREAM close_tcp_connection: \[(\d+)\] \[R:" + tunnels[0] + r"\] Closing", logs))
    if len(closed) != 1:
        print(f"{label} inconclusive=upstream_close count={len(closed)}")
        return None
    version, upstream = closed.pop()
    proto = 17 if version == "3" else 6
    peers = set()
    if proto == 17:
        for value in re.findall(r"UDP_SOCKET udp_socket_set_timeout: \[h3-upstream-" + upstream + r"\] \[id=\d+/(.+?)\]", logs):
            try:
                ip, port = value.rsplit(":", 1)
                peers.add((address(ip.partition("%")[0].strip("[]")), int(port)))
            except ValueError:
                continue
    matches = {}
    for iface, tx, protocol, src, sport, dst, dport in seen:
        if protocol != proto or (peers and (dst, dport) not in peers):
            continue
        for inode, cookie, index, p, local, port, peer, remote in rows:
            if (p, port) != (proto, sport) or local not in ("::", "0.0.0.0", src):
                continue
            if remote and (peer, remote) != (dst, dport):
                continue
            key = (cookie, index, src, sport, dst, dport)
            matches.setdefault(key, set()).add((iface, tx))
    if len(matches) != 1:
        print(f"{label} inconclusive=flow H{version} sockets={len(rows)} directions={len(seen)} "
              f"peers={len(peers)} matches={len(matches)}")
        return None
    (cookie, index, src, *_), paths = matches.popitem()
    if static:
        # B1.3 needs positive bidirectional evidence on either device.
        for interface in (DEV, "eth0"):
            if paths == {(interface, True), (interface, False)}:
                return version, cookie, index, interface, src
        print(f"{label} inconclusive=mixed_or_one_way H{version} idiag_if={index}")
        return None
    if ("eth0", True) in paths:
        return version, cookie, index, "direct"
    if paths == {(DEV, True), (DEV, False)}:
        return version, cookie, index, "warp"
    print(f"{label} inconclusive=one_way H{version} idiag_if={index}")
    return None


def check_config():
    output = subprocess.check_output(["docker", "exec", rec["AD"], "adguardvpn-cli", "config", "show"],
                                     stderr=subprocess.STDOUT, timeout=8).decode(errors="replace")
    if not any(line.strip() == "Outbound interface override: " + DEV for line in output.splitlines()):
        raise RuntimeError("CloudflareWARP override not confirmed")


class Experiment:
    def __init__(self):
        self.start = clock()
        self.original = rec["snapshot"]()
        rows, self.listener = self.original
        self.pid = rows[0].split()[-2]
        logs = subprocess.check_output(["docker", "logs", rec["WARP"]], stderr=subprocess.STDOUT, timeout=8)
        marks = re.findall(rb"(?m)^WARP-A stable>=3s listener=(\d+) starting warp-svc$", logs)
        if marks != [self.listener.encode()]:
            raise RuntimeError("original stable direct listener not verified")
        self.identity = None
        self.previous = set()
        self.labels = {}

    def log(self, msg):
        print(f"B1.2 t={clock()-self.start:.3f} {msg}", flush=True)

    def sample(self, phase, probe=False):
        identity, before, after, seen, response = inspect_a(self.pid, self.listener, probe)
        ticks, ns, index = identity
        if self.identity is None:
            self.identity = (ticks, ns)
            self.log(f"pid={self.pid} start_ticks={ticks} netns={ns} listener={self.listener}")
        if self.identity != (ticks, ns):
            raise RuntimeError("AdGuard process or netns changed")
        if phase != "after":
            self.previous.update(r[1] for r in before | after)
        indices = sorted({r[2] for r in before | after if r[7] in (0, 443)})
        self.log(f"phase={phase} ifindex={index} candidate_indices={indices}")
        return index, before & after, seen, response

    def checkpoint(self, phase):
        if rec["snapshot"]() != self.original:
            raise RuntimeError("container or listener changed")
        check_config()
        index = self.sample(phase)[0]
        expected = "Disconnected" if phase == "down" else "Connected"
        if bool(index) != (phase != "down") or "Status update: " + expected not in rec["warp"]("status").splitlines():
            raise RuntimeError("unexpected WARP state or device")
        self.log(f"phase={phase} nine_unchanged=yes Bound={DEV} state={expected}")
        return index

    def measure(self, phase, index):
        start = clock()
        previous = None
        while clock() - start < 65:
            wall = time.time()
            current, rows, seen, result = self.sample(phase, True)
            if current != index:
                raise RuntimeError("additional interface change")
            self.log(f"{phase} 14665 curl={result[2]} http={result[3]} request_s={result[1]-result[0]:.3f}")
            evidence = None
            if rec["ok"](result):
                time.sleep(0.3)
                evidence = correlate(wall, rows, seen)
            if evidence:
                version, cookie, bound, path = evidence
                label = self.labels.setdefault(cookie, len(self.labels) + 1)
                self.log(f"{phase} H{version} socket=S{label} idiag_if={bound} path={path}")
                if path == "direct":
                    raise SystemExit("B1.2 final=DIRECT_EGRESS")
                # Keep connectivity.cloudflareclient.com cold in the 8119 DNS cache.
                http = rec["probe"](8119, "https://www.cloudflare.com/cdn-cgi/trace")
                self.log(f"{phase} 8119 curl={http[2]} http={http[3]}")
                if rec["ok"](http):
                    if previous == (cookie, bound):
                        if self.checkpoint(phase) != index:
                            raise RuntimeError("device changed at checkpoint")
                        return cookie, bound
                    previous = (cookie, bound)
                    time.sleep(1)
                    continue
            previous = None
            time.sleep(0.6)
        raise RuntimeError("no stable correlated business socket")

    def run(self):
        old = self.checkpoint("before")
        _, baseline = self.measure("before", old)
        if baseline != old:
            self.log("baseline=UNPROVEN continuing one cycle for diagnostics only")
        rec["switch"]("disconnect", clock())
        self.checkpoint("down")
        rec["stable"](self.original)
        self.checkpoint("down")
        rec["switch"]("connect", clock())
        new = self.checkpoint("after")
        if new == old:
            return "UNKNOWN_INDEX_REUSED"
        cookie, bound = self.measure("after", new)
        fresh = cookie not in self.previous
        self.log(f"old={old} absent=yes new={new} new_socket={fresh} baseline={baseline} final_if={bound}")
        if baseline != old:
            return "UNKNOWN_INITIAL_BINDING"
        if not fresh:
            return "UNKNOWN_SOCKET_REUSED"
        if bound == 0:
            return "ROUTED_ONLY"
        if bound != new:
            return "BOUND_MISMATCH"
        return "BOUND_RESTORED"


def main():
    if (os.getenv("RUNNER_ENVIRONMENT") != "github-hosted" or os.getenv("DOCKER_HOST")
            or os.getenv("GITHUB_REPOSITORY") != "Grinch27/docker-builder"
            or os.getenv("GITHUB_REF") != "refs/heads/main" or os.getenv("B12") != "true"
            or os.getenv("GITHUB_EVENT_NAME") != "push" or not os.environ["GITHUB_RUN_ID"].isdecimal()):
        raise RuntimeError("B1.2 requires a marked hosted main push")
    wall = time.time()
    try:
        verdict = Experiment().run()
    except Exception:
        print("B1.2 final=UNKNOWN see last completed checkpoint")
        raise
    finally:
        try:
            rec["native"](wall, time.time(), "B1.2")
        except (ValueError, OSError, subprocess.SubprocessError):
            print("B1.2 native markers unavailable")
    print(f"B1.2 final={verdict}")
    if verdict != "BOUND_RESTORED":
        raise SystemExit(1)


if __name__ == "__main__":
    if len(sys.argv) == 4:
        worker(*sys.argv[1:])
    else:
        main()
