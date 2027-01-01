"""A-only handover timing on a disposable Actions runner. No production control loop."""
import datetime as dt
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

clock = time.monotonic
PERIOD = 0.250
URL = "https://connectivity.cloudflareclient.com/cdn-cgi/trace"
WARP = "warp_14665"
AD = "adguardvpn_14665"
SERVICES = [AD, WARP, "curl_14665", "curl_14666", "warp_14666",
            "3proxy_14666", "3proxy_8119", "3proxy_8120", "3proxy_18120"]
PORTS = (14665, 8119)


def read(*args):
    return subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=10, text=True).strip()


def snapshot():
    project = "route-e-" + os.environ["GITHUB_RUN_ID"]
    fmt = '{{index .Config.Labels "com.docker.compose.project"}} {{.State.Status}} {{.RestartCount}} {{.Id}} {{.State.Pid}} {{.State.StartedAt}}'
    rows = read("docker", "inspect", "-f", fmt, *SERVICES).splitlines()
    if len(rows) != 9 or not all(r.startswith(project + " running 0 ") for r in rows):
        raise RuntimeError("Expected nine stable services owned by this run")
    listener = read("docker", "exec", AD, "awk",
                    '$2 ~ /:3949$/ && $4=="0A" {print $10}', "/proc/net/tcp", "/proc/net/tcp6")
    if not listener.isdecimal() or int(listener) == 0:
        raise RuntimeError("No unique A listener")
    return rows, listener


def warp(action):
    return read("docker", "exec", WARP, "warp-cli", "--accept-tos", action)


def switch(action, origin):
    wanted = "Connected" if action == "connect" else "Disconnected"
    print(f"REC {action} request_t={clock()-origin:.3f}")
    warp(action)
    while clock() - origin < 25:
        if f"Status update: {wanted}" in warp("status").splitlines():
            interface = read("docker", "exec", WARP, "sh", "-c",
                             "if test -d /sys/class/net/CloudflareWARP; then echo up; else echo down; fi")
            if (interface == "up") == (action == "connect"):
                when = clock()
                print(f"REC WARP={wanted} interface={interface} observed_t={when-origin:.3f}")
                return when
        time.sleep(0.15)
    raise RuntimeError("A did not reach " + wanted)


def probe(port, url=URL):
    socks = port == 14665
    proxy = "socks5h://127.0.0.1:14665" if socks else "http://127.0.0.1:8119"
    config = 'proxy-user = "{}:{}"\n'.format(os.environ["SOCKS_USERNAME"], os.environ["SOCKS_PASSWORD"]) if socks else ""
    start = clock()
    p = subprocess.run(["curl", "-q", "-s", "--config", "-", "--noproxy", "", "--proxy", proxy,
                        "--connect-timeout", "2", "--max-time", "3", "-o", "/dev/null",
                        "-w", "%{http_code}", url], input=config, text=True, timeout=5,
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return start, clock(), p.returncode, p.stdout.strip()


def ok(row):
    return row[2:] == (0, "200")


def series(port, stop, rows):
    # At most one in flight per port. Skip missed ticks instead of queuing requests.
    due = clock()
    while not stop.is_set():
        rows.append(probe(port))
        due += PERIOD
        while due < clock():
            due += PERIOD
        stop.wait(max(0, due - clock()))


def report(label, port, rows, origin, ready):
    last_good = failed = first_after = None
    gaps = []
    for row in rows:
        start, end, rc, code = row
        if not ok(row):
            if failed is None:
                failed = row
                print(f"REC {label} {port} failure_t={start-origin:.3f} detected_t={end-origin:.3f} "
                      f"curl={rc} http={code} request_s={end-start:.3f}")
            continue
        if start >= ready and first_after is None:
            first_after = end - ready
        if failed is not None:
            span = end - failed[0]
            gaps.append(span)
            bracket = f"{end-last_good:.3f}" if last_good is not None else "unknown"
            print(f"REC {label} {port} recovered_t={end-origin:.3f} first_failed_start_to_200_s={span:.3f} "
                  f"detected_to_200_s={end-failed[1]:.3f} good_to_good_s={bracket}")
            failed = None
        last_good = end
    worst = max(gaps, default=0)
    result = ("UNRECOVERED" if failed or first_after is None else "OVER_3S" if worst > 3
              else "WITHIN_3S" if gaps else "NO_FAILURE_OBSERVED")
    longest = max((b[0]-a[0] for a, b in zip(rows, rows[1:])), default=0)
    print(f"REC {label} {port} samples={len(rows)} failed={sum(not ok(r) for r in rows)} "
          f"max_start_gap_s={longest:.3f} ready_to_200_s={round(first_after,3) if first_after is not None else 'unknown'} "
          f"worst_observed_s={round(worst,3) if gaps else 'n/a'} target={result}")
    if result in ("UNRECOVERED", "OVER_3S"):
        print(f"::warning::REC {label} {port} {result}")
    return result != "UNRECOVERED"


def native(since, until, label):
    # Docker timestamps are wall time. Never mix them with monotonic request durations.
    data = subprocess.check_output(["docker", "logs", "--timestamps", "--since", f"{since:.6f}",
                                    "--until", f"{until:.6f}", AD], stderr=subprocess.STDOUT, timeout=8)
    previous = loss = None
    count = 0
    for line in data.decode(errors="replace").splitlines():
        stamp, _, msg = line.partition(" ")
        state = re.search(r"VPNCORE raise_state:.*\bVPN_SS_(WAITING_RECOVERY|RECOVERING|CONNECTED|CONNECTING|DISCONNECTED)\b", msg)
        handshake = re.search(r"\b(H[23])_UPSTREAM .*Handshake completed", msg)
        if not (state or handshake):
            continue
        t = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() - since
        event = state[1] if state else handshake[1] + "_HANDSHAKE"
        info = ""
        if event in ("WAITING_RECOVERY", "DISCONNECTED") and loss is None:
            loss = t
        if event in ("RECOVERING", "CONNECTING"):
            if previous is not None:
                info = f" state_interval_s={t-previous:.3f}"
            previous = t
        if event == "CONNECTED" and loss is not None:
            info = f" native_loss_to_connected_s={t-loss:.3f}"
            loss = previous = None
        print(f"REC {label} native={event} t={t:.3f}{info}")
        count += 1
        if count == 40:
            print("REC native markers truncated")
            break
    if count == 0:
        print(f"REC {label} native=unobserved")


def stable(original):
    if snapshot() != original:
        raise RuntimeError("Identity changed before direct window")
    first = None
    good = 0
    for _ in range(24):
        row = probe(14665)
        if ok(row):
            first = first or row[1]
            good += 1
            if good >= 4 and row[1] - first >= 3:
                if snapshot() != original or "Status update: Disconnected" not in warp("status").splitlines():
                    raise RuntimeError("A changed during direct window")
                print(f"REC same listener direct stable_s={row[1]-first:.3f}")
                return
        else:
            first = None
            good = 0
        time.sleep(1)
    raise RuntimeError("WARP A blocked: direct stability not established")


def transition(label, action, idle=False):
    stop = Event()
    rows = {port: [] for port in PORTS}
    print(f"REC phase={label} mode={'idle' if idle else 'active'}")
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [] if idle else [pool.submit(series, p, stop, rows[p]) for p in PORTS]
        try:
            if tasks:
                time.sleep(0.75)
            wall, origin = time.time(), clock()
            ready = switch(action, origin)
            time.sleep(5)
            until = time.time()
        finally:
            stop.set()
        for task in tasks:
            task.result()
    try:
        native(wall, until, label)
    except (ValueError, OSError, subprocess.SubprocessError):
        print(f"REC {label} native=unavailable")
    if idle:
        print("REC idle: no business probes through 5s after WARP ready; outage duration unknown")
        return
    results = [report(label, p, rows[p], origin, ready) for p in PORTS]
    if not all(results):
        print("::warning::REC recovery not established within sampling window; checking final service separately")


def main():
    if (os.getenv("RUNNER_ENVIRONMENT") != "github-hosted" or os.getenv("DOCKER_HOST") or
            os.getenv("GITHUB_REPOSITORY") != "Grinch27/docker-builder" or os.getenv("GITHUB_REF") != "refs/heads/main"):
        raise RuntimeError("Hosted main integration only")
    original = snapshot()
    try:
        logs = subprocess.check_output(["docker", "logs", "--timestamps", WARP], stderr=subprocess.STDOUT,
                                       timeout=8).decode(errors="replace")
        stamp = re.findall(r"^(\S+) WARP-A stable>=3s listener=", logs, re.M)[-1]
        cold = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
        native(cold, min(cold + 15, time.time()), "cold-start")
    except (IndexError, ValueError, OSError, subprocess.SubprocessError):
        print("REC cold-start native=unavailable")
    for mode in ("idle", "active"):
        if snapshot() != original or "Status update: Connected" not in warp("status").splitlines():
            raise RuntimeError("Unexpected initial A state")
        transition(mode+"-down", "disconnect", idle=mode == "idle")
        stable(original)
        transition(mode+"-up", "connect", idle=mode == "idle")
        subprocess.run([sys.executable, "-I", "-u", str(Path(__file__).with_name("warp-a-egress.py"))], check=True)
        if not ok(probe(8119)) or snapshot() != original:
            raise RuntimeError("8119 or nine-service identity failed")
        print(f"REC {mode} final 8119 HTTP=200 same listener and nine stable services PASS")


if __name__ == "__main__":
    main()
