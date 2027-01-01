"""S2. One AdGuard fault on the hosted E6 project, with no WARP control commands."""
import os
from pathlib import Path
import runpy
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

HERE = Path(__file__).resolve().parent
AD = "adguardvpn_14665"
WARP = "warp_14665"
PORTS = (14665, 8119)
clock = time.monotonic


def main():
    if (os.getenv("RUNNER_ENVIRONMENT") != "github-hosted" or os.getenv("DOCKER_HOST")
            or os.getenv("GITHUB_REPOSITORY") != "Grinch27/docker-builder"
            or os.getenv("GITHUB_REF") != "refs/heads/main" or os.getenv("GITHUB_EVENT_NAME") != "push"
            or not os.environ["GITHUB_RUN_ID"].isdecimal() or not __debug__):
        raise RuntimeError("S2 requires the hosted main push integration runner")
    e6 = runpy.run_path(str(HERE / "warp-e6.py"))
    rec = runpy.run_path(str(HERE / "warp-recovery.py"))
    read, states = e6["output"], e6["states"]
    before = states()
    _, old_listener = rec["snapshot"]()  # project, nine running, no previous restarts
    host = read("docker", "exec", WARP, "printenv", "A_HOST")
    ns = read("docker", "exec", "curl_14665", "readlink", "/proc/self/ns/net")
    iface = "/sys/class/net/CloudflareWARP/ifindex"
    index = read("docker", "exec", WARP, "cat", iface)

    def check_warp():
        if ("Status update: Connected" not in rec["warp"]("status").splitlines()
                or read("docker", "exec", WARP, "cat", iface) != index):
            raise RuntimeError("S2 WARP A state or interface changed")

    def check_group():
        for name in (AD, WARP, "curl_14665"):
            if read("docker", "exec", name, "readlink", "/proc/self/ns/net") != ns:
                raise RuntimeError("S2 network namespace changed")

    check_group()
    check_warp()
    process = read("docker", "exec", AD, "cat", "/proc/1/comm")
    if not process.lower().startswith("adguardvpn"):
        raise RuntimeError("S2 unexpected AdGuard PID 1")
    # Require a healthy baseline before the one permitted fault.
    for port in PORTS:
        if not rec["ok"](rec["probe"](port)):
            raise RuntimeError(f"S2 baseline failed on {port}")
    if states() != before:
        raise RuntimeError("S2 baseline changed")
    print("S2 baseline PASS 14665+8119 HTTP=200 WARP=Connected nine stable")
    since = f"{time.time():.6f}"
    start = clock()
    e6["inject"](before[AD], process)  # PID fd, comm and exact container cgroup check
    print("S2 injected one AdGuard exit; awaiting automatic restart")
    try:
        restarted = None
        first_ok = {}
        streak = 0
        with ThreadPoolExecutor(max_workers=2) as pool:
            while clock() - start < 120:
                now = states()
                if any(now[k] != before[k] for k in before if k != AD):
                    raise RuntimeError("S2 another service changed")
                check_warp()
                row = now[AD]
                if row[0] != before[AD][0] or int(row[4]) > 1:
                    raise RuntimeError(f"S2 AdGuard recreated or repeated exit count={row[4]}")
                if restarted is None:
                    if row[1] != "running" or row[4] != "1" or row[3] == before[AD][3]:
                        time.sleep(0.25)
                        continue
                    restarted = now
                    print(f"S2 automatic restart observed_s={clock()-start:.3f}")
                    check_group()
                if now != restarted:
                    raise RuntimeError("S2 restarted process did not stay running")
                rows = dict(zip(PORTS, pool.map(rec["probe"], PORTS)))
                for port, result in rows.items():
                    if rec["ok"](result):
                        if port not in first_ok:
                            first_ok[port] = result[1] - start
                            print(f"S2 port={port} first_200_s={first_ok[port]:.3f}")
                    else:
                        print(f"S2 port={port} curl={result[2]} http={result[3]} t={result[1]-start:.3f}")
                if all(rec["ok"](r) for r in rows.values()):
                    if not streak:
                        initial = rows
                    streak += 1
                    span = min(rows[p][1] - initial[p][1] for p in PORTS)
                    if streak >= 4 and span >= 3:
                        print(f"S2 both stable_s={span:.3f} since_fault_s={clock()-start:.3f}")
                        break
                else:
                    streak = 0
                time.sleep(1)
            else:
                raise RuntimeError("S2 no sustained recovery on both ports within observation window")

        # The cold-start listener belongs to the old process. Verify ownership
        # and real egress with the replacement PID and its current socket.
        listener = read("docker", "exec", AD, "awk",
                        '$2 ~ /:3949$/ && $4=="0A" {print $10}', "/proc/net/tcp", "/proc/net/tcp6")
        if not listener.isdecimal() or int(listener) == 0 or listener == old_listener or states() != restarted:
            raise RuntimeError("S2 missing replacement listener or unstable services")
        pid = restarted[AD][2]
        config = 'proxy-user = "{}:{}"\n'.format(os.environ["SOCKS_USERNAME"], os.environ["SOCKS_PASSWORD"])
        subprocess.run(["sudo", "nsenter", "-t", pid, "-n", "--", "python3", "-I",
                        str(HERE / "warp-a-egress.py"), pid, listener, host],
                       input=config.encode(), timeout=45, check=True)
        check_group()
        check_warp()
        if not e6["proxy_ready"]("14666") or states() != restarted:
            raise RuntimeError("S2 B lane or final identity check failed")
        print("S2 PASS AdGuard restart=1 other eight unchanged; 14665+8119 stable; WARP A egress and 8120 verified")
    finally:
        # Only fixed stage names, even if the new process dies before a probe.
        e6["report_stages"](before, since)


if __name__ == "__main__":
    main()
