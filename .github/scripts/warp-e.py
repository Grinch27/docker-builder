"""Run one live E phase on an ephemeral Linux Actions runner."""
import os
from pathlib import Path
import subprocess
import sys
import time

FILE = Path(os.environ["LAB"]) / "compose.json"
DC = ["docker", "compose", "-f", str(FILE)]
A, B = "14665", "14666"
PEER = {A: "adguardvpn_14665", B: "3proxy_14666"}
HTTP = {A: "3proxy_8119", B: "3proxy_8120"}
TRACE = "https://www.cloudflare.com/cdn-cgi/trace"
TUN = "/sys/class/net/CloudflareWARP/ifindex"


def out(*args):
    return subprocess.check_output(args, text=True, timeout=25, stderr=subprocess.DEVNULL).strip()


def wait_for(label, check, seconds=75):
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        try:
            result = check()
            if result:
                print(f"{label} {time.monotonic()-start:.2f}s")
                return result
        except subprocess.CalledProcessError:
            pass
        time.sleep(1)
    raise RuntimeError("deadline: " + label)


def state(name):
    fmt = "{{.Id}} {{.State.Status}} {{.State.Pid}} {{.State.StartedAt}} {{.RestartCount}}"
    return out("docker", "inspect", "-f", fmt, name).split()


def network(port, peer=True):
    holder = "curl_" + port
    cid = state(holder)[0]
    ns = out("docker", "exec", holder, "readlink", "/proc/self/ns/net")
    for target in ["warp_" + port] + ([PEER[port]] if peer else []):
        assert out("docker", "inspect", "-f", "{{.HostConfig.NetworkMode}}", target) == "container:" + cid
        assert out("docker", "exec", target, "readlink", "/proc/self/ns/net") == ns
    eth = out("docker", "exec", holder, "cat", "/sys/class/net/eth0/ifindex")
    assert out("docker", "port", holder, port + "/tcp") == "127.0.0.1:" + port
    print(f"{port} shared {ns} eth0={eth}")
    return ns, eth


def control(port, target, action, *args):
    subprocess.run(["timeout", "30", "docker", "exec", "curl_" + port, "sh", "/lab/live.sh",
                    state(target)[0], action, *args], check=True)


def status(port, wanted):
    lines = out("docker", "exec", "warp_" + port, "warp-cli", "--accept-tos", "status").splitlines()
    return "Status update: " + wanted in lines


def ready(port):
    return status(port, "Connected") and out("docker", "exec", "warp_" + port, "cat", TUN)


def connect(port):
    warp = "warp_" + port
    wait_for(port + " PID1", lambda: out("docker", "exec", warp, "cat", "/proc/1/comm") == "warp-svc", 145 if port == A else 15)
    wait_for(port + " IPC", lambda: out("docker", "exec", warp, "warp-cli", "--accept-tos", "status"), 40)
    if port == A:
        wait_for("A automatic WARP after direct HTTP 200", lambda: ready(port), 100)
        return
    control(port, warp, "disconnect")
    wait_for(port + " disconnected", lambda: status(port, "Disconnected"), 35)
    control(port, warp, "connect")
    wait_for(port + " connected", lambda: ready(port))


def accepted(reply, warp):
    body, _, code = reply.rpartition("\n")
    return code == "200" and (not warp or "warp=off" not in body.splitlines())


def trace(port, family):
    reply = out("docker", "exec", "curl_" + port, "curl", "-q", "-fsS", "-" + family,
                "--noproxy", "*", "--max-time", "15", "-w", r"\n%{http_code}", TRACE)
    assert accepted(reply, True), "holder HTTP failed or WARP explicitly off"
    print(f"{port} default IPv{family} HTTP 200, no explicit warp=off")


def proxy(port):
    url = TRACE if port == B else "https://connectivity.cloudflareclient.com/cdn-cgi/trace"
    args = ["curl", "-q", "-fsS", "--noproxy", "", "--max-time", "18", "-w", r"\n%{http_code}", "--proxy"]
    if port == A:
        data = out(*args, "socks5h://127.0.0.1:14665", "--proxy-user", "user:password", url)
        if not accepted(data, False):
            return False
    response = out(*args, "http://127.0.0.1:" + HTTP[port][-4:], url)
    return accepted(response, port == B)


def start_peer(port):
    peer, warp = PEER[port], "warp_" + port
    before = state(warp)
    assert ready(port)
    subprocess.run(DC + ["up", "-d", "--no-deps", peer, HTTP[port]], check=True)
    network(port)
    if port == B:
        release_inner(port, peer, warp, before)
    wait_for(peer + " + " + HTTP[port] + " HTTP 200", lambda: proxy(port), 100)
    assert state(warp) == before and state(peer)[-1] == "0"
    if port == A:
        config = out("docker", "exec", peer, "adguardvpn-cli", "config", "show")
        assert "Protocol: quic" in config and "Outbound interface override: not set" in config
        print("AdGuard QUIC automatic routing, authenticated SOCKS and 8119 PASS")


def release_inner(port, peer, warp, before):
    epoch = wait_for(peer + " gate", lambda: out("docker", "exec", peer, "cat", "/gate/epoch"), 15)
    index = ready(port)
    assert index and state(warp) == before
    control(port, peer, "permit", epoch, index)


def snapshot():
    names = out(*DC, "ps", "--status", "running", "--services").splitlines()
    assert len(set(names)) == 9
    return {name: state(name) for name in names}


def crash(port):
    warp = "warp_" + port
    before = snapshot()
    old = before.pop(warp)
    net = network(port)
    assert old[-1] == "0" and old[1] == "running" and int(old[2]) > 1
    label = '{{index .Config.Labels "com.docker.compose.project"}}'
    assert out("docker", "inspect", "-f", label, warp) == "route-e-" + os.environ["GITHUB_RUN_ID"]
    # A pidfd pins the process. A Docker stop would change restart policy behavior.
    start = time.monotonic()
    subprocess.run(["sudo", "python3", "-I", "-c", """
import os, signal, sys
pid = int(sys.argv[1])
fd = os.pidfd_open(pid)
assert open(f'/proc/{pid}/comm').read().strip() == 'warp-svc'
assert sys.argv[2] in open(f'/proc/{pid}/cgroup').read()
signal.pidfd_send_signal(fd, signal.SIGKILL)
""", old[2], old[0]], check=True)

    def restarted():
        row = state(warp)
        if row[1] == "running" and row[3] != old[3] and row[4] == "1":
            if out("docker", "exec", warp, "cat", "/proc/1/comm") == "warp-svc":
                return row
        return None

    new = wait_for(warp + " automatic restart", restarted)
    assert new[0] == old[0] and network(port) == net
    try:
        wait_for("native tunnel", lambda: ready(port), 30)
        mode = "native"
    except RuntimeError:
        mode = "controller"
        connect(port)
    print(f"{port} recovery={mode} elapsed={time.monotonic()-start:.2f}s")
    trace(port, "4")
    trace(port, "6")
    wait_for(port + " new proxy request", lambda: proxy(port), 75)
    after = snapshot()
    assert after.pop(warp) == new and after == before and network(port) == net
    print(f"{port} end-to-end={time.monotonic()-start:.2f}s other eight services unchanged")


def main():
    phase = sys.argv[1]
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    assert os.environ["GITHUB_REPOSITORY"] == "Grinch27/docker-builder"
    if phase == "tunnels":
        subprocess.run(DC + ["up", "-d", "adguardvpn_14665", "warp_14665", "warp_14666"], check=True)
        for port in (B, A):
            network(port, False)
            connect(port)
    elif phase == "dual":
        for port in (B, A):
            for family in ("4", "6"):
                trace(port, family)
    elif phase in PEER:
        start_peer(phase)
    elif phase == "routes":
        subprocess.run(DC + ["up", "-d", "--no-deps", "3proxy_18120"], check=True)
        before = snapshot()
        assert all(row[-1] == "0" for row in before.values())
        subprocess.run([sys.executable, "-I", ".github/scripts/router-18120-live.py", str(FILE)], check=True)
        assert before == snapshot()
    elif phase in ("crash-a", "crash-b"):
        crash(A if phase == "crash-a" else B)
    else:
        raise ValueError("unknown phase")


if __name__ == "__main__":
    main()
