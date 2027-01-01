"""One WARP A outage after verified H3 (B1.4) or fixed H2 (B1.6) binding. Hosted CI only."""
import os
from pathlib import Path
import runpy
import secrets
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
lab = runpy.run_path(str(HERE / "warp-bound-static.py"))
obs, rec = lab["observer"], lab["rec"]
AD, DEV, HOLDER, WARP = (lab[k] for k in ("AD", "DEV", "HOLDER", "WARP"))
state, read, clock = lab["state"], lab["read"], time.monotonic
HTTP2_ONLY = os.getenv("B16") == "true"
LABEL = "B1.6" if HTTP2_ONLY else "B1.4"
PROTOCOL = "http2" if HTTP2_ONLY else "quic"
B15_CONTROL_RUN_ID = "53125678599"  # Same sorted account slot as #218-B, independent credentials/session.


def classify(old, new, bound, path, fresh):
    if not old or not new or new == old:
        return "UNKNOWN_DEVICE"
    if path == "eth0":
        return "DIRECT_EGRESS"
    if path != DEV:
        return "UNKNOWN_PATH"
    if not fresh:
        return "EXISTING_SOCKET_REBOUND" if bound == new else "UNKNOWN_SOCKET_REUSED"
    if bound == new:
        return "BOUND_RESTORED"
    if bound == 0:
        return "ROUTED_ONLY"
    return "STALE_INDEX" if bound == old else "BOUND_MISMATCH"


class Trial:
    def __init__(self, base):
        self.origin = clock()
        self.base = base
        self.old = base[3][DEV]
        self.ad = state(AD)
        self.proxy = state("3proxy_8119")
        self.pid = self.ad[1]
        self.identity = None
        self.prior = set()
        self.labels = {}
        self.initial_sockets = set()
        while clock() - self.origin < 60:
            if state(AD) != self.ad:
                raise RuntimeError("AdGuard changed during startup")
            listener = read("docker", "exec", AD, "awk",
                            '$2 ~ /:3949$/ && $4=="0A" {print $10}', "/proc/net/tcp", "/proc/net/tcp6")
            if listener.isdecimal() and int(listener):
                self.listener = listener
                return
            time.sleep(0.5)
        raise RuntimeError("no unique SOCKS listener")

    def log(self, message):
        print(f"{LABEL} t={clock()-self.origin:.3f} {message}", flush=True)

    def sample(self, phase, index, probe=False):
        identity, before, after, flows, row = obs["inspect_a"](self.pid, self.listener, probe)
        ticks, ns, current = identity
        if self.identity is None:
            self.identity = (ticks, ns)
            self.log(f"pid={self.pid} start_ticks={ticks} netns={ns} listener={self.listener}")
        if (ticks, ns) != self.identity or f"net:[{ns}]" != self.base[2] or current != index:
            raise RuntimeError("unexpected process, namespace or interface change")
        if phase != "after":
            self.prior.update(r[1] for r in before | after)
        indices = sorted({r[2] for r in before | after if r[7] in (0, 443)})
        detail = f" 14665 curl={row[2]} http={row[3]} request_s={row[1]-row[0]:.3f}" if probe else ""
        if HTTP2_ONLY and phase != "before":
            # Track the actual baseline business sockets separately from unrelated candidates.
            retained = sorted((self.labels[r[1]], r[2]) for r in after if r[1] in self.initial_sockets)
            detail += f" baseline_socket_and_ifindex={retained}"
        self.log(f"{phase} device={current} candidates={indices}{detail}")
        return before & after, flows, row

    def checkpoint(self, phase, index):
        if (state(WARP), state(HOLDER)) != self.base[:2] or state(AD) != self.ad or state("3proxy_8119") != self.proxy:
            raise RuntimeError("container identity changed")
        if index:
            net = lab["network"]()
            if net[:3] != self.base[:3] or net[3] != {**self.base[3], DEV: index}:
                raise RuntimeError("unexpected network change")
        elif "Status update: Disconnected" not in rec["warp"]("status").splitlines():
            raise RuntimeError("WARP did not stay disconnected")
        lab["config"](DEV, PROTOCOL)  # config show only
        self.sample(phase, index)
        self.log(f"{phase} identities=unchanged Bound={DEV} ifindex={index}")

    def measure(self, phase, index, start):
        initial = phase == "before"
        deadline = clock() + (60 if initial else 90)
        streak = None
        first_ok = None
        last_stable = None
        while clock() < deadline:
            since = time.time()
            rows, flows, request = self.sample(phase, index, True)
            evidence = None
            if rec["ok"](request):
                if first_ok is None:
                    first_ok = request[1] - start
                    self.log(f"{phase} first_14665_200_s={first_ok:.3f}")
                time.sleep(0.3)
                evidence = obs["correlate"](since, rows, flows, static=True)
            if not evidence:
                streak = None
                time.sleep(0.6)
                continue
            proto, cookie, bound, path, _ = evidence
            tag = self.labels.setdefault(cookie, len(self.labels) + 1)
            proxy = rec["probe"](8119, lab["TRACE"])
            fresh = cookie not in self.prior
            if HTTP2_ONLY and proto != "2":
                self.log(f"{phase} expected=H2 actual=H{proto} socket=S{tag} idiag_if={bound} path={path}")
                return "PROTOCOL_MISMATCH"
            if initial:
                expected = "2" if HTTP2_ONLY else "3"
                verified = proto == expected and bound == index and path == DEV
                verdict = "INITIAL_BOUND" if verified else "INITIAL_UNPROVEN"
                if verified:
                    self.initial_sockets.add(cookie)
            else:
                verdict = classify(self.old, index, bound, path, fresh)
            self.log(f"{phase} H{proto} socket=S{tag} idiag_if={bound} path={path} "
                     f"8119 curl={proxy[2]} http={proxy[3]} evidence={verdict}")
            if not rec["ok"](proxy) or verdict == "INITIAL_UNPROVEN":
                streak = None
            else:
                key = (proto, bound, path, verdict)
                if streak is None or streak[0] != key:
                    streak = (key, clock(), 1)
                else:
                    streak = (key, streak[1], streak[2] + 1)
                elapsed = clock() - streak[1]
                if streak[2] >= 2 and elapsed >= 3:
                    self.checkpoint(phase, index)
                    self.log(f"{phase} stable_s={elapsed:.3f} pairs={streak[2]} elapsed_s={clock()-start:.3f}")
                    if verdict in ("INITIAL_BOUND", "BOUND_RESTORED"):
                        return verdict
                    # Give native recovery time to replace an unbound or reused socket.
                    last_stable = verdict
            time.sleep(1)
        if initial:
            return "UNKNOWN_INITIAL_BINDING"
        self.checkpoint(phase, index)
        self.log(f"last_stable_evidence={last_stable or 'none'}")
        if last_stable and streak and streak[0][-1] == last_stable and clock() - streak[1] >= 3 and streak[2] >= 2:
            return last_stable
        return "UNKNOWN_NO_CORRELATION" if first_ok is not None else "NO_BUSINESS_RECOVERY_IN_WINDOW"

    def run(self):
        self.checkpoint("before", self.old)
        result = self.measure("before", self.old, self.origin)
        if result != "INITIAL_BOUND":
            return result
        down = rec["switch"]("disconnect", clock())
        self.checkpoint("absent", 0)
        # Simulate a network outage, not a policy decision to switch back to
        # direct access. A hard-bound client may have no path until WARP returns.
        time.sleep(max(0, down + 3 - clock()))
        self.checkpoint("absent", 0)
        self.log(f"absent_s={clock()-down:.3f}")
        restored = rec["switch"]("connect", clock())
        new = lab["network"]()[3][DEV]
        self.log(f"old={self.old} absent=yes new={new}")
        if new == self.old:
            return "UNKNOWN_INDEX_REUSED"
        self.checkpoint("after", new)
        return self.measure("after", new, restored)


def experiment(model):
    project = "route-e-" + os.environ["GITHUB_RUN_ID"]
    up = ["docker", "compose", "-p", project, "-f", str(model),
          "up", "-d", "--no-build", "--pull", "never", "--no-recreate"]
    raw = (HERE.parent / "fixtures" / "warp-e6.yml").read_text()
    if HTTP2_ONLY:
        model.write_text(lab["protocol_model"](raw, B15_CONTROL_RUN_ID, PROTOCOL))
        ad_digest = lab["executable_digest"]("grinch27/adguardvpn-cli:release", "adguardvpn-cli")
        warp_digest = lab["executable_digest"]("local/warp-adguard-a:latest", "/bin/warp-svc")
        print(f"{LABEL} fixed=H2 Bound={DEV} adguard_sha256={ad_digest} warp_sha256={warp_digest}")
    else:
        model.write_text(lab["fixture"](raw, secrets.randbelow(2), DEV))
    subprocess.run(up + [HOLDER, WARP], check=True, timeout=40)
    base = lab["ready"](LABEL)
    wall = time.time()
    try:
        subprocess.run(up + [HOLDER, AD, "3proxy_8119"], check=True, timeout=35)
        return Trial(base).run()
    finally:
        try:
            rec["native"](wall, time.time(), LABEL)
        except (ValueError, OSError, subprocess.SubprocessError):
            print(f"{LABEL} native markers unavailable")


def main():
    if (os.getenv("RUNNER_ENVIRONMENT") != "github-hosted" or os.getenv("DOCKER_HOST")
            or os.getenv("GITHUB_REPOSITORY") != "Grinch27/docker-builder"
            or os.getenv("GITHUB_REF") != "refs/heads/main"
            or (os.getenv("B14") == "true") == HTTP2_ONLY
            or os.getenv("GITHUB_EVENT_NAME") != "push" or not os.environ["GITHUB_RUN_ID"].isdecimal()):
        raise RuntimeError("exactly one interface replacement experiment must be marked on hosted main")
    try:
        with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as temp:
            result = experiment(Path(temp) / "recreate.yml")
    except Exception:
        print(f"{LABEL} final=UNKNOWN check last checkpoint")
        raise
    print(f"{LABEL} final={result}")
    if result != "BOUND_RESTORED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
