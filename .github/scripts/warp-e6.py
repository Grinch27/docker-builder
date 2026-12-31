"""Hosted recovery tests. Measure local readiness and proxy HTTP separately, without forcing reconnects."""
import os
import re
import subprocess
import sys
import tempfile
import time

PROJECT = "route-e-" + os.environ["GITHUB_RUN_ID"]
FILE = ".github/fixtures/warp-e6.yml"
DC = ["docker", "compose", "-p", PROJECT, "-f", FILE]
PEERS = {"14665": "adguardvpn_14665", "14666": "3proxy_14666"}
SERVICES = ["curl_14665", "curl_14666", "warp_14665", "warp_14666",
            *PEERS.values(), "3proxy_8119", "3proxy_8120", "3proxy_18120"]


def output(*cmd):
    return subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=10).strip()


def states(*, details=False):
    fmt = '{{index .Config.Labels "com.docker.compose.project"}} {{.Id}} {{.State.Status}} {{.State.Pid}} {{.State.StartedAt}} {{.RestartCount}}'
    if details:
        fmt += ' {{.State.FinishedAt}} {{.State.ExitCode}} {{.State.OOMKilled}} {{if .State.Error}}present{{else}}none{{end}}'
    rows = output("docker", "inspect", "-f", fmt, *SERVICES).splitlines()
    assert len(rows) == len(SERVICES) and all(r.startswith(PROJECT + " ") for r in rows)
    return {name: row.split()[1:] for name, row in zip(SERVICES, rows)}


# Keep the original startup attempt even if Docker has already reset the live exit state.
def watch_startup(since, stream):
    fmt = ('{{.TimeNano}}|{{.Action}}|{{index .Actor.Attributes "com.docker.compose.service"}}'
           '|{{index .Actor.Attributes "exitCode"}}|{{index .Actor.Attributes "signal"}}')
    cmd = ["docker", "events", "--since", since, "--format", fmt, "--filter", "type=container",
           "--filter", "label=com.docker.compose.project=" + PROJECT]
    for event in ("start", "die", "restart", "kill", "oom", "stop"):
        cmd.extend(["--filter", "event=" + event])
    return subprocess.Popen(cmd, stdout=stream, stderr=subprocess.DEVNULL)


def report_events(stream, failed):
    stream.seek(0)
    starts = set()
    for line in stream:
        match = re.fullmatch(rb"(\d{19})\|(start|die|restart|kill|oom|stop)\|(\w+)\|(-?\d*)\|(\d*)\n", line)
        if not match:
            continue
        ns, event, name, code, signal = (field.decode("ascii") for field in match.groups())
        if name not in SERVICES:
            continue
        if event == "start":
            starts.add(name)
        if failed:
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(int(ns[:-9])))
            print(f"E6-B {stamp}.{ns[-9:]}Z {name} event={event} exit={code or '-'} signal={signal or '-'}")
    print(f"E6-B observed service starts={len(starts)}/{len(SERVICES)}")


# Only emit fixed categories. Never print the original messages, labels or config.
def report_stages(snapshot, since):
    markers = {
        "warp_14665": {"startup connect requested": "connect-request", "WARP state=Connected": "connected",
                       "WARP-A direct HTTP=200": "direct-http-200", "WARP-A stable>=3s": "stable-before-warp",
                       "WARP-A blocked": "direct-not-stable"},
        "adguardvpn_14665": {
            "shared network MAC=PASS": "interface-mac-ok",
            "No usable AdGuard account configuration": "no-config",
            "AdGuard read-only file copied equality=PASS": "copy-ok",
            "AdGuard starting QUIC with automatic routing": "config-ok-before-exec",
            "Successfully connected to": "connected", "Failed to connect": "connect-failed",
            "Connection failed": "connection-failed", "Failed to start": "startup-failed",
            "Connection lost": "connection-lost", "Reconnecting": "reconnecting",
            "Connection refused": "refused", "Connection reset by peer": "reset",
            "Network is unreachable": "unreachable", "timed out": "timeout",
            "VPN_SS_CONNECTED": "vpn-connected", "VPN_SS_DISCONNECTED": "vpn-disconnected",
            "VPN_SS_WAITING_RECOVERY": "waiting-recovery", "VPN_SS_RECOVERING": "recovering",
            "Authentication failed": "auth-failed", "Permission denied": "permission-denied",
        },
    }
    for name, patterns in markers.items():
        try:
            logs = subprocess.check_output(["docker", "logs", "--timestamps", "--since", since,
                                            snapshot[name][0]], stderr=subprocess.STDOUT, timeout=5)
        except (OSError, subprocess.SubprocessError):
            print(f"E6-B {name} logs unavailable")
            continue
        hits = 0
        for line in logs.decode(errors="replace").splitlines():
            stamp, _, message = line.partition(" ")
            if not re.fullmatch(r"[0-9T:.\-]+Z", stamp):
                continue
            stage = next((label for key, label in patterns.items() if key.lower() in message.lower()), None)
            if name == "adguardvpn_14665" and "Handshake completed" in message:
                if "H3_UPSTREAM" in message:
                    stage = "H3-handshake"
                elif "H2_UPSTREAM" in message:
                    stage = "H2-handshake"
            if stage:
                print(f"E6-B {stamp} {name} marker={stage}")
                hits += 1
                if hits == 60:
                    print(f"E6-B {name} markers truncated")
                    break
        if not hits:
            print(f"E6-B {name} no matching markers")


def compose_up():
    since = str(int(time.time()))
    stream = watcher = snapshot = None
    try:
        stream = tempfile.TemporaryFile()
        watcher = watch_startup(since, stream)
    except OSError:
        print("E6-B event capture unavailable")
    try:
        start = time.monotonic()
        subprocess.run(DC + ["up", "-d", "--pull", "never"], check=True)
        for port in PEERS:
            wait_for_lane(port, start)
        snapshot = states(details=True)
        assert all(r[1] == "running" and r[4] == "0" for r in snapshot.values())
        print(f"E6-B running={len(snapshot)} zero_restarts=PASS")
    finally:
        failed = sys.exc_info()[0] is not None
        try:
            if watcher is not None:
                if watcher.poll() is None:
                    watcher.kill()
                    watcher.wait(timeout=2)
                else:
                    print("E6-B lifecycle watcher ended early")
                report_events(stream, failed)
            if failed:
                if snapshot is None:
                    snapshot = states(details=True)
                for name, row in snapshot.items():
                    _, status, _, started, restarts, finished, code, oom, error = row
                    if status != "running" or restarts != "0":
                        print(f"E6-B {name} status={status} RestartCount={restarts} StartedAt={started} "
                              f"FinishedAt={finished} ExitCode={code} OOMKilled={oom} Error={error}")
                report_stages(snapshot, since)
        except Exception as exc:
            print(f"E6-B incomplete diagnostics: {type(exc).__name__}")
        finally:
            if stream is not None:
                stream.close()


def inject(row, process):
    # A pidfd limits the signal to this exact container process on the disposable runner.
    assert row[1] == "running" and int(row[2]) > 1
    subprocess.run(["sudo", "python3", "-I", "-c", """
import os, signal, sys
pid = int(sys.argv[1])
fd = os.pidfd_open(pid)
assert open(f"/proc/{pid}/comm").read().strip() == sys.argv[3]
assert sys.argv[2] in open(f"/proc/{pid}/cgroup").read()
signal.pidfd_send_signal(fd, signal.SIGKILL)
""", row[2], row[0], process], check=True)


def proxy_ready(port):
    # Existing host proxies only. No control action follows a failed probe.
    via_warp = port == "14666"
    proxy = "8120" if via_warp else "8119"
    host = "www.cloudflare.com" if via_warp else "connectivity.cloudflareclient.com"
    reply = output("curl", "-q", "-sS", "--noproxy", "", "--proxy", "http://127.0.0.1:" + proxy,
                   "--connect-timeout", "3", "--max-time", "7", "-w", r"\n%{http_code}",
                   "https://" + host + "/cdn-cgi/trace")
    body, _, code = reply.rpartition("\n")
    return code == "200" and (not via_warp or "warp=off" not in body.splitlines())


def wait_for_lane(port, start, previous=None, target=None, *, probe=False):
    holder, warp, peer = "curl_" + port, "warp_" + port, PEERS[port]
    restarted = local_ready = None
    reason = "start"
    while time.monotonic() - start < 150:
        try:
            now = states()
            reason = "running"
            if any(now[name][1] != "running" for name in (holder, warp, peer)):
                continue
            if target:
                reason = "automatic restart"
                old, new = previous[target], now[target]
                if old[3] == new[3]:
                    continue
                assert old[0] == new[0] and int(new[4]) == int(old[4]) + 1
                if restarted is None:
                    restarted = time.monotonic() - start
            reason = "shared namespace"
            ns = [output("docker", "exec", name, "readlink", "/proc/self/ns/net")
                  for name in (holder, warp, peer)]
            if len(set(ns)) != 1 or not ns[0].startswith("net:["):
                continue
            reason = "WARP ready"
            if "Status update: Connected" not in output(
                    "docker", "exec", warp, "warp-cli", "--accept-tos", "status").splitlines():
                continue
            output("docker", "exec", holder, "sh", "-c", "test -d /sys/class/net/CloudflareWARP")
            reason = "local listener"
            if not output("sudo", "nsenter", "-t", now[holder][2], "-n", "--",
                          "ss", "-H", "-ltn", "sport = :" + port):
                continue
            if now != states():
                continue
            if local_ready is None:
                local_ready = time.monotonic() - start
            if probe:
                reason = "proxy HTTP 200" if port == "14665" else "proxy HTTP 200 without warp=off"
                if not proxy_ready(port) or now != states():
                    continue
            elapsed = time.monotonic() - start
            business = f" http=200 business_s={elapsed:.2f}" if probe else ""
            print(f"lane={port} ns={ns[0]} restart_s={restarted or 0:.2f} ready_s={local_ready:.2f} listener=ok{business}")
            return now, ns[0]
        except subprocess.SubprocessError:
            pass
        finally:
            time.sleep(0.5)
    raise RuntimeError(f"{port} timeout at {reason}")


def main():
    assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
    assert os.environ["GITHUB_REPOSITORY"] == "Grinch27/docker-builder"
    assert os.environ["GITHUB_REF"] == "refs/heads/main" and not os.getenv("DOCKER_HOST")
    phase = sys.argv[1]
    if phase == "up":
        compose_up()
        return

    port = sys.argv[2]
    holder, warp, peer = "curl_" + port, "warp_" + port, PEERS[port]
    group = [holder, warp, peer]
    if phase == "recreate":
        before = states()
    else:
        before, ns = wait_for_lane(port, time.monotonic(), probe=True)
    if phase == "warp":
        for n in range(1, 8):
            print(f"{port} fault={n}/7", flush=True)
            start = time.monotonic()
            inject(before[warp], "warp-svc")
            after, current_ns = wait_for_lane(port, start, before, warp, probe=True)
            assert current_ns == ns and all(after[k] == before[k] for k in SERVICES if k != warp)
            print(f"{port} round={n} count={after[warp][4]} others_unchanged=8 PASS")
            before = after
        return
    start = time.monotonic()
    if phase == "holder":
        inject(before[holder], "tail")
        after, current_ns = wait_for_lane(port, start, before, holder, probe=True)
        assert all(after[k][0] == before[k][0] for k in group)
        changed = [k for k in (warp, peer) if before[k][3] != after[k][3]]
        print(f"{port} holder restarted ns_changed={ns != current_ns} members_restarted={changed}")
    elif phase == "recreate":
        subprocess.run(DC + ["up", "-d", "--pull", "never", "--force-recreate", *group], check=True)
        after, _ = wait_for_lane(port, start, probe=True)
        assert all(after[k][0] != before[k][0] for k in group)
        print(f"{port} holder and two members recreated")
    else:
        raise ValueError(phase)
    assert all(before[k] == after[k] for k in SERVICES if k not in group)
    print(f"{port} other six unchanged PASS")


if __name__ == "__main__":
    main()
