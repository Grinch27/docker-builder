"""B1.3. Disposable hosted A lane. Hold WARP fixed and vary only AdGuard Bound."""
import json
import os
from pathlib import Path
import runpy
import secrets
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
observer = runpy.run_path(str(HERE / "warp-bound-rebind.py"))
rec = observer["rec"]
read = rec["read"]
WARP, AD, DEV = rec["WARP"], rec["AD"], observer["DEV"]
HOLDER = "curl_14665"
CASES = {"A": DEV, "B": "", "C": "eth0"}
TRACE = "https://www.cloudflare.com/cdn-cgi/trace"
clock = time.monotonic


def replace_once(text, marker, replacement):
    if text.count(marker) != 1:
        raise RuntimeError("unexpected fixture layout")
    return text.replace(marker, replacement)


def fixture(source, slot, bound):
    # Change an ephemeral copy only. Never disable the direct gate on normal E6.
    start = source.index("        # A 路先验证直连。")
    end = source.index("        # 保留 PID 1。", start)
    if "WARP-A stable>=3s" not in source[start:end]:
        raise RuntimeError("missing A gate")
    source = source[:start] + source[end:]
    start = source.index("        index=0\n", source.index("# BEGIN ADGUARD ACCOUNT SELECTION"))
    end = source.index('        shift "$$index"', start)
    source = source[:start] + f'        test "$$count" -eq 2\n        index={slot}\n' + source[end:]
    # A failed cold start is evidence. Do not let Docker hide it with a retry.
    source = replace_once(source, "    restart: unless-stopped\n    network_mode: service:curl_14665\n    # dns:",
                          '    restart: "no"\n    network_mode: service:curl_14665\n    # dns:')
    source = replace_once(source, 'adguardvpn-cli config set-bound-if-override ""',
                          f'adguardvpn-cli config set-bound-if-override "{bound}"')
    return replace_once(source, "AdGuard starting QUIC with automatic routing", "B1.3 starting QUIC")


def state(name):
    fmt = ('{{index .Config.Labels "com.docker.compose.project"}} {{.Id}} {{.State.Status}} '
           '{{.State.Pid}} {{.State.StartedAt}} {{.RestartCount}} {{.State.ExitCode}} {{.Image}}')
    project, cid, status, pid, started, count, code, image = read("docker", "inspect", "-f", fmt, name).split()
    if project != "route-e-" + os.environ["GITHUB_RUN_ID"] or count != "0":
        raise RuntimeError("wrong project or unexpected container restart")
    if status != "running":
        print(f"B1.3 {name} status={status} exit={code}")
        raise RuntimeError("container stopped")
    return cid, pid, started, image


def network():
    warp, holder = state(WARP), state(HOLDER)
    if "Status update: Connected" not in rec["warp"]("status").splitlines():
        raise RuntimeError("WARP A disconnected")
    ns = read("sudo", "readlink", f"/proc/{holder[1]}/ns/net")
    if ns != read("sudo", "readlink", f"/proc/{warp[1]}/ns/net"):
        raise RuntimeError("WARP namespace split")
    links = json.loads(read("sudo", "nsenter", "-t", holder[1], "-n", "--", "ip", "-j", "addr", "show"))
    indices = {row["ifname"]: row["ifindex"] for row in links if row["ifname"] in (DEV, "eth0")}
    if len(indices) != 2 or not all(indices.values()):
        raise RuntimeError("missing test interface")
    return warp, holder, ns, indices, links


def ready():
    deadline = clock() + 80
    while clock() < deadline:
        try:
            net = network()
            response = read("docker", "exec", WARP, "curl", "-q", "-fsS", "--noproxy", "*", "--max-time", "5", TRACE)
            if any(line in ("warp=on", "warp=plus") for line in response.splitlines()):
                print(f"B1.3 WARP A ready before AdGuard netns={net[2]} ifindex={net[3]}")
                return net[:4]
        except (RuntimeError, subprocess.SubprocessError):
            pass
        time.sleep(1)
    raise RuntimeError("no verified WARP A baseline")


def config(bound):
    data = subprocess.check_output(["docker", "exec", AD, "adguardvpn-cli", "config", "show"],
                                   stderr=subprocess.STDOUT, timeout=8).decode(errors="replace")
    lines = {line.strip() for line in data.splitlines()}
    if not {"Protocol: quic", "Outbound interface override: " + (bound or "not set")} <= lines:
        raise RuntimeError("unexpected CLI configuration")


def measure(case, bound, base, image):
    deadline = clock() + 60
    original = state(AD)
    if original[3] != image:
        raise RuntimeError("image changed")
    pid = original[1]
    while clock() < deadline:
        if state(AD) != original:
            raise RuntimeError("process changed")
        listener = read("docker", "exec", AD, "awk",
                        '$2 ~ /:3949$/ && $4=="0A" {print $10}', "/proc/net/tcp", "/proc/net/tcp6")
        if listener.isdecimal() and int(listener):
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("no SOCKS listener")
    config(bound)
    print(f"B1.3-{case} pid={pid} listener={listener} configured={bound or 'Auto'}")
    previous = None
    identity = None
    while clock() < deadline:
        since = time.time()
        current, before, after, flows, row = observer["inspect_a"](pid, listener, True)
        identity = identity or current
        if current != identity or f"net:[{current[1]}]" != base[2] or current[2] != base[3][DEV]:
            raise RuntimeError("process, namespace or WARP interface changed")
        candidates = sorted({r[2] for r in before | after if r[7] in (0, 443)})
        print(f"B1.3-{case} 14665 curl={row[2]} http={row[3]} candidate_indices={candidates}")
        evidence = None
        if rec["ok"](row):
            time.sleep(0.3)
            evidence = observer["correlate"](since, before & after, flows, static=True)
        if not evidence:
            previous = None
            time.sleep(0.6)
            continue
        version, _, index, path, src = evidence
        net = network()
        if net[:4] != base or state(AD) != original:
            raise RuntimeError("unstable test context")
        sources = {link["ifname"] for link in net[4] for addr in link.get("addr_info", [])
                   if addr.get("local") == src and link["ifname"] in ("eth0", DEV)}
        source = next(iter(sources)) if len(sources) == 1 else "unknown"
        proxy = rec["probe"](8119, TRACE)
        print(f"B1.3-{case} H{version} idiag_if={index} src_dev={source} path={path} "
              f"8119 curl={proxy[2]} http={proxy[3]}")
        observation = (version, index, path, source)
        if rec["ok"](proxy) and previous == observation:
            config(bound)
            return observation
        previous = observation if rec["ok"](proxy) else None
        time.sleep(1)
    raise RuntimeError("no repeatable upstream and business evidence")


def experiment(model):
    project = "route-e-" + os.environ["GITHUB_RUN_ID"]
    dc = ["docker", "compose", "-p", project, "-f", str(model)]
    up = dc + ["up", "-d", "--no-build", "--pull", "never", "--no-recreate"]
    raw = (HERE.parent / "fixtures" / "warp-e6.yml").read_text()
    slot = secrets.randbelow(2)
    image = read("docker", "image", "inspect", "-f", "{{.Id}}", "grinch27/adguardvpn-cli:release")
    model.write_text(fixture(raw, slot, DEV))
    subprocess.run(up + [HOLDER, WARP], check=True, timeout=40)
    base = ready()
    results = {}
    for case, bound in CASES.items():
        if network()[:4] != base:
            raise RuntimeError("lost common WARP baseline")
        model.write_text(fixture(raw, slot, bound))
        wall = time.time()
        print(f"B1.3-{case} starting fresh AdGuard Bound={bound or 'Auto'}")
        try:
            # Include the holder explicitly. --no-recreate preserves the common network.
            subprocess.run(up + [HOLDER, AD, "3proxy_8119"], check=True, timeout=35)
            results[case] = measure(case, bound, base, image)
        except (RuntimeError, subprocess.SubprocessError) as exc:
            reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
            print(f"::warning::B1.3-{case} UNKNOWN reason={reason}")
        finally:
            try:
                rec["native"](wall, time.time(), "B1.3-" + case)
            except (ValueError, OSError, subprocess.SubprocessError):
                print(f"B1.3-{case} native markers unavailable")
            # Stop only this project's test peer. Keep the holder, WARP and proxy online.
            cid = read(*dc, "ps", "-a", "-q", AD)
            if cid:
                subprocess.run(["docker", "rm", "-f", cid], stdout=subprocess.DEVNULL, check=True, timeout=20)
        if network()[:4] != base:
            raise RuntimeError("WARP baseline changed during case")
    for case, bound in CASES.items():
        if case not in results:
            print(f"B1.3-{case} final=UNKNOWN")
            continue
        version, index, path, source = results[case]
        verdict = ("NO_DEVICE_BIND" if index == 0 else
                   "BOUND_CONFIRMED" if bound and index == base[3][bound] and path == bound else
                   "AUTO_DEVICE_BIND" if not bound else "MISMATCH")
        print(f"B1.3-{case} final={verdict} H{version} Bound={bound or 'Auto'} "
              f"idiag_if={index} src_dev={source} path={path}")
    if len(results) != len(CASES):
        raise SystemExit("B1.3 matrix incomplete")
    same = len({row[0] for row in results.values()}) == 1
    print(f"B1.3 matrix=COMPLETE same_protocol={same} (compare only like protocols)")


def main():
    if (os.getenv("RUNNER_ENVIRONMENT") != "github-hosted" or os.getenv("DOCKER_HOST")
            or os.getenv("GITHUB_REPOSITORY") != "Grinch27/docker-builder"
            or os.getenv("GITHUB_REF") != "refs/heads/main" or os.getenv("B13") != "true"
            or os.getenv("GITHUB_EVENT_NAME") != "push" or not os.environ["GITHUB_RUN_ID"].isdecimal()):
        raise RuntimeError("B1.3 requires the marked hosted main push")
    root = Path(os.environ["ADGUARD_ACCOUNT_ROOT"])
    try:
        with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as temp:
            experiment(Path(temp) / "static.yml")
    finally:
        if subprocess.check_output(["bash", str(root / "check-pool.sh")], timeout=30) != (root / "pool.before").read_bytes():
            raise RuntimeError("account pool changed")
        print("B1.3 account pool unchanged")


if __name__ == "__main__":
    main()
