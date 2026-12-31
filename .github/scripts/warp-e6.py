"""Hosted-only recovery tests. No external probes, disconnects or CI-assisted reconnects."""
import os

import subprocess
import sys
import time

PROJECT = "route-e-" + os.environ["GITHUB_RUN_ID"]
FILE = ".github/fixtures/warp-e6.yml"
DC = ["docker", "compose", "-p", PROJECT, "-f", FILE]
PEERS = {"14665": "adguardvpn_14665", "14666": "3proxy_14666"}
SERVICES = ["curl_14665", "curl_14666", "warp_14665", "warp_14666",
            *PEERS.values(), "3proxy_8119", "3proxy_8120", "3proxy_18120"]


def output(*cmd):
    return subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, timeout=10).strip()


def states():
    fmt = '{{index .Config.Labels "com.docker.compose.project"}} {{.Id}} {{.State.Status}} {{.State.Pid}} {{.State.StartedAt}} {{.RestartCount}}'
    rows = output("docker", "inspect", "-f", fmt, *SERVICES).splitlines()
    assert len(rows) == len(SERVICES) and all(r.startswith(PROJECT + " ") for r in rows)
    return {name: row.split()[1:] for name, row in zip(SERVICES, rows)}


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


def wait_for_lane(port, start, previous=None, target=None):
    holder, warp, peer = "curl_" + port, "warp_" + port, PEERS[port]
    restarted = None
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
            elapsed = time.monotonic() - start
            print(f"lane={port} ns={ns[0]} restart_s={restarted or 0:.2f} ready_s={elapsed:.2f} listener=ok")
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
        start = time.monotonic()
        subprocess.run(DC + ["up", "-d", "--pull", "never"], check=True)
        for port in PEERS:
            wait_for_lane(port, start)
        assert all(r[1] == "running" and r[4] == "0" for r in states().values())
        return

    port = sys.argv[2]
    holder, warp, peer = "curl_" + port, "warp_" + port, PEERS[port]
    group = [holder, warp, peer]
    if phase == "recreate":
        before = states()
    else:
        before, ns = wait_for_lane(port, time.monotonic())
    if phase == "warp":
        for n in range(1, 8):
            print(f"{port} fault={n}/7", flush=True)
            start = time.monotonic()
            inject(before[warp], "warp-svc")
            after, current_ns = wait_for_lane(port, start, before, warp)
            assert current_ns == ns and all(after[k] == before[k] for k in SERVICES if k != warp)
            print(f"{port} round={n} count={after[warp][4]} others_unchanged=8 PASS")
            before = after
        return
    start = time.monotonic()
    if phase == "holder":
        inject(before[holder], "tail")
        after, current_ns = wait_for_lane(port, start, before, holder)
        assert all(after[k][0] == before[k][0] for k in group)
        changed = [k for k in (warp, peer) if before[k][3] != after[k][3]]
        print(f"{port} holder restarted ns_changed={ns != current_ns} members_restarted={changed}")
    elif phase == "recreate":
        subprocess.run(DC + ["up", "-d", "--pull", "never", "--force-recreate", *group], check=True)
        after, _ = wait_for_lane(port, start)
        assert all(after[k][0] != before[k][0] for k in group)
        print(f"{port} holder and two members recreated")
    else:
        raise ValueError(phase)
    assert all(before[k] == after[k] for k in SERVICES if k not in group)
    print(f"{port} other six unchanged PASS")


if __name__ == "__main__":
    main()
