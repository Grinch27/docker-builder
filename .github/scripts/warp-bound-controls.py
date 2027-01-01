"""Hosted B1.7/B1.8 fixed-H2 controls following #219. Never used in normal E6.
Question: does one whole-entrypoint restart restore binding, and does a short
uplink outage preserve it? Validate socket identity and path separately before
optimizing recovery. Lost events, ambiguous correlation or peer drift fail closed.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stdout
import io
import json
import math
import os
from pathlib import Path
import re
import runpy
import select
import subprocess as sp
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
b16 = runpy.run_path(str(HERE / "warp-bound-recreate.py"))
lab, obs, rec = (b16[k] for k in ("lab", "obs", "rec"))
AD, DEV, HOLDER, WARP = (lab[k] for k in ("AD", "DEV", "HOLDER", "WARP"))
PROXY = "3proxy_8119"
state, read, clock = lab["state"], lab["read"], time.monotonic
PASS = {"B1.7": {"RESTART_BOUND_RESTORED"},
        "B1.8": {"SAME_INDEX_EXISTING_SOCKET_BOUND", "SAME_INDEX_NEW_SOCKET_BOUND"}}


class Verdict(Exception):
    pass


def require(value, reason="UNKNOWN"):
    if not value:
        raise Verdict(reason)


def wall_floor():
    # Both shared log readers format --since to six decimals. Always round UP.
    return math.ceil(time.time() * 1_000_000) / 1_000_000


def trace():
    p = sp.run(["docker", "exec", WARP, "curl", "-q", "-fs", "--noproxy", "*",
                "--max-time", "2", lab["TRACE"]], capture_output=True, timeout=5)
    if p.returncode:
        return "failed" if p.returncode in (6, 7, 28, 35, 52, 55, 56) else "unknown"
    return "ready" if {b"warp=on", b"warp=plus"}.intersection(p.stdout.splitlines()) else "off"


def process(pid):
    ticks = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    return ticks, read("sudo", "-n", "readlink", f"/proc/{pid}/ns/net")


def config():
    try:
        lab["config"](DEV, "http2")
    except RuntimeError:
        lines = read("docker", "exec", AD, "adguardvpn-cli", "config", "show").splitlines()
        if any(s.strip().startswith("Protocol:") and s.strip() != "Protocol: http2" for s in lines):
            raise Verdict("PROTOCOL_MISMATCH") from None
        raise


def correlate(since, rows, flows):
    # B1.3 can identify the protocol even when several flows prevent socket attribution.
    with redirect_stdout(io.StringIO()) as info:
        match = obs["correlate"](since, rows, flows, static=True)
    if not match:
        require(" H3 " not in info.getvalue(), "PROTOCOL_MISMATCH")
        print("inconclusive=upstream_or_flow")
    return match


def routes(pid):
    # Compare forwarding state, not cache ages, counters or expiry countdowns.
    def clean(row):
        return {k: v for k, v in row.items() if k not in ("expires", "age", "used", "cache")}
    return [json.loads(read("sudo", "-n", "nsenter", "-t", pid, "-n", "--",
                            "ip", "-j", family, *which), object_hook=clean)
            for family in ("-4", "-6") for which in (("route", "show", "table", "all"), ("rule", "show"))]


class Events:
    def __init__(self, cid, project):
        self.rows = []
        self.cmd = ["docker", "events", "--since", f"{time.time():.6f}",
                    "--filter", "type=container", "--filter", "container=" + cid,
                    "--filter", "label=com.docker.compose.project=" + project,
                    "--format", '{{.Action}}|{{index .Actor.Attributes "exitCode"}}']
        for event in ("start", "die", "stop", "kill", "oom", "restart"):
            self.cmd += ["--filter", "event=" + event]

    def collect(self):
        for line in self.proc.stdout:
            match = re.fullmatch(r"(start|die|stop|kill|oom|restart)\|(-?\d*|<no value>)", line.strip())
            if match:
                event, code = match.groups()
                self.rows.append((event, clock()))
                print(f"B1.7 event={event} exit={code or '-'}")

    def __enter__(self):
        self.proc = sp.Popen(self.cmd, stdout=sp.PIPE, text=True, stderr=sp.DEVNULL)
        self.thread = threading.Thread(target=self.collect, daemon=True)
        self.thread.start()
        return self

    def check(self, final=False):
        events = [event for event, _ in self.rows]
        if events.count("die") > 1 or events.count("start") > 1 or (
                "start" in events and "die" in events[events.index("start")+1:]):
            raise Verdict("REPEATED_EXIT")
        require(self.proc.poll() is None and self.thread.is_alive() and "oom" not in events)
        if final:
            require(events.count("stop") <= 1 and events.count("restart") <= 1)
            require([e for e in events if e in ("die", "start")] == ["die", "start"])
            require(not {"stop", "kill"}.intersection(events[events.index("start")+1:]))

    def __exit__(self, *_):
        self.proc.terminate()
        self.proc.wait(timeout=4)
        self.thread.join(timeout=2)
        self.proc.stdout.close()


def classify(phase, old, index, bound, path, source, existing, fresh):
    if path == "eth0":
        return "DIRECT_EGRESS"
    if path != DEV:
        return "UNKNOWN"
    if phase == "initial":
        return "INITIAL_BOUND" if bound == old and source == DEV else "UNKNOWN"
    if phase == "flap":
        if not bound:
            return "SAME_INDEX_ROUTED_ONLY"
        if bound != index or source != DEV:
            return "UNKNOWN"
        return "SAME_INDEX_EXISTING_SOCKET_BOUND" if existing else "SAME_INDEX_NEW_SOCKET_BOUND"
    verdict = b16["classify"](old, index, bound, path, fresh)
    if verdict == "BOUND_RESTORED" and source != DEV:
        return "UNKNOWN"
    return verdict


class Study:
    def __init__(self, leg):
        self.leg = leg
        self.project = "route-e-" + os.environ["GITHUB_RUN_ID"]
        self.metrics = {}
        self.labels = {}
        self.initial = set()
        self.seen = set()
        self.changed = False
        self.phase = "setup"
        self.events = self.pipe = self.fixed_routes = self.wall = None
        self.origin = clock()

    def note(self, key, value):
        self.metrics[key] = value
        print(f"{self.leg} {self.phase} t={clock()-self.origin:.3f} {key}={value}", flush=True)

    def timing(self, key, start, when):
        if key not in self.metrics:
            self.note(key, f"{when-start:.3f}")

    def poll(self, command="poll"):
        self.pipe.stdin.write(command + "\n")
        self.pipe.stdin.flush()
        require(select.select([self.pipe.stdout], [], [], 6)[0])
        device, changed, begin, end, self.drops = json.loads(self.pipe.stdout.readline())
        if (changed or device != self.index) and not self.changed:
            self.changed = True
            self.note("device_changed", f"yes (observed {device})")
            if self.leg == "B1.7":
                raise Verdict("UNKNOWN")
        return device, begin, end

    @contextmanager
    def witness(self):
        pid = self.base[1][1]
        require(self.base[2] != os.readlink("/proc/self/ns/net") and state(HOLDER) == self.base[1])
        self.note("namespace_check", "holder matches project and differs from host")
        cmd = ["sudo", "-n", "nsenter", "-t", pid, "-n", "--", "python3", "-I",
               str(HERE / "warp-bound-netns.py"), self.leg, pid, self.base[2], str(self.index)]
        with sp.Popen(cmd, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL, text=True) as self.pipe:
            try:
                self.poll()
                if self.leg == "B1.8":
                    self.note("nft_preflight", "passed in holder namespace")
                yield
            finally:
                try:
                    self.poll()
                finally:
                    self.pipe.stdin.close()
                    rc = self.pipe.wait(timeout=10)
                    self.note("namespace_worker", "closed" if rc == 0 else "preflight, monitor or cleanup failed")
                    require(rc == 0)
                    self.pipe = None

    def peers(self):
        return [(s, process(s[1])) for s in (state(HOLDER), state(WARP), state(PROXY))]

    def check(self, *, network=True):
        if self.events:
            self.events.check()
        if self.pipe:
            self.poll()
        require(self.peers() == self.others)
        require(state(AD) == self.ad and process(self.ad[1]) == self.identity)
        if not network:
            return
        net = lab["network"]()
        require(net[:3] == self.base[:3] and net[3] == {**self.base[3], DEV: self.index})
        if self.fixed_routes is not None:
            require(routes(self.base[1][1]) == self.fixed_routes)
        return net[4]

    def listener(self, previous=None):
        until = clock() + 60
        self.ad = state(AD)
        self.identity = process(self.ad[1])
        require(self.identity[1] == self.base[2])
        if previous:
            old_ad, identity, inode = previous
            require(self.ad[0] == old_ad[0] and self.ad[3] == old_ad[3])
            require(self.ad[1] != old_ad[1] and self.ad[2] != old_ad[2] and self.identity[0] != identity[0])
        while clock() < until:
            if self.events:
                self.events.check()
            require(state(AD) == self.ad)
            listener = read("docker", "exec", AD, "awk",
                            '$2 ~ /:3949$/ && $4=="0A" {print $10}', "/proc/net/tcp", "/proc/net/tcp6")
            if listener.isdecimal() and int(listener):
                require(not previous or listener != inode)
                self.inode = listener
                if previous:
                    self.timing("restart_to_listener_s", self.restart, clock())
                self.note("listener_identity_" + self.phase,
                          f"pid={self.ad[1]} ticks={self.identity[0]} ns={self.identity[1]} inode={listener}")
                config()
                self.check()
                return
            time.sleep(0.4)
        raise Verdict("NO_LISTENER")

    def sample(self, index, probe):
        identity, before, after, flows, row = obs["inspect_a"](self.ad[1], self.inode, probe)
        ticks, ns, current = identity
        require((ticks, f"net:[{ns}]") == self.identity and current == index)
        self.seen.update(r[1] for r in before | after)
        candidates = sorted({r[2] for r in before | after if r[7] in (0, 443)})
        retained = sorted((self.labels[r[1]], r[2]) for r in after if r[1] in self.initial)
        detail = f" 14665 curl={row[2]} http={row[3]}" if row else ""
        print(f"{self.leg} {self.phase} t={clock()-self.origin:.3f} index={index} candidates={candidates} "
              f"baseline_socket_and_ifindex={retained}{detail}")
        return before & after, flows, row

    def measure(self, phase, start):
        self.phase = phase
        initial = phase == "initial"
        limit = start + 90 if phase == "pre" else clock() + (60 if initial else 90)
        prior = self.seen.copy()
        first_ok = streak = stable = None
        proxy_attempted = proxy_ok = False
        while clock() < limit:
            self.check(network=False)
            since = max(self.wall, wall_floor())
            rows, flows, row = self.sample(self.index, True)
            evidence = None
            if row[1] > limit:
                break
            if rec["ok"](row):
                if first_ok is None:
                    first_ok = row[1]
                    prefix = "unblock" if phase == "flap" else phase
                    self.timing(prefix + "_to_first_14665_200_s", start, first_ok)
                    if phase == "flap":
                        self.timing("first_failed_to_200_s", self.failed, first_ok)
                time.sleep(0.3)
                evidence = correlate(since, rows, flows)
            if not evidence:
                streak = stable = None
                time.sleep(0.5)
                continue
            proto, cookie, bound, path, src = evidence
            if proto != "2":
                self.note("actual_protocol", "H3" if proto == "3" else "unknown")
                raise Verdict("PROTOCOL_MISMATCH")
            tag = self.labels.setdefault(cookie, len(self.labels)+1)
            links = self.check()
            sources = {link["ifname"] for link in links for addr in link.get("addr_info", [])
                       if addr.get("local") == src and link["ifname"] in (DEV, "eth0")}
            source = next(iter(sources)) if len(sources) == 1 else "unknown"
            self.timing(phase + "_to_first_correlated_s", start, clock())
            verdict = classify(phase, self.old, self.index, bound, path, source,
                               cookie in self.initial, cookie not in prior)
            if verdict == "INITIAL_BOUND":
                self.initial.add(cookie)
            if phase == "flap" and cookie in prior - self.initial and verdict == "SAME_INDEX_NEW_SOCKET_BOUND":
                verdict = "UNKNOWN"
            if self.changed and phase == "flap":
                verdict = verdict.removeprefix("SAME_INDEX_")
            proxy = rec["probe"](8119, lab["TRACE"])
            item = f"H2 S{tag} idiag_if={bound} src_dev={source} path={path}"
            self.note(phase + "_last_pair", f"{item} 8119 curl={proxy[2]} http={proxy[3]} {verdict}")
            if verdict == "DIRECT_EGRESS":
                return verdict
            if proxy[1] > limit:
                break
            proxy_attempted = True
            proxy_ok |= rec["ok"](proxy)
            if not rec["ok"](proxy) or verdict == "UNKNOWN":
                streak = stable = None
                time.sleep(0.5)
                continue
            key = (verdict, bound, source, path)
            now = clock()
            if not streak or streak[0] != key:
                streak = (key, now, 1)
                stable = None
            else:
                streak = (key, streak[1], streak[2]+1)
            span = now-streak[1]
            count, seconds = (3, 5) if phase == "pre" and verdict == "ROUTED_ONLY" else (2, 3)
            if streak[2] >= count and span >= seconds:
                if stable is None:
                    self.note(phase + "_stable", f"{verdict} pairs={streak[2]} span={span:.3f}s both=200")
                    if phase in ("restart", "flap"):
                        self.timing("restart_to_stable_3s" if phase == "restart" else "stable_3s", start, now)
                        self.timing(phase + "_to_" + verdict.lower() + "_stable_s", start, now)
                stable = verdict
                if initial or (phase == "pre" and verdict in ("BOUND_RESTORED", "ROUTED_ONLY")):
                    self.check()
                    config()
                    return stable
            time.sleep(1)
        self.check()
        config()
        if stable:
            self.note(phase + "_final_streak", f"{stable} pairs={streak[2]} span={span:.3f}s")
            return stable
        if first_ok is None or (proxy_attempted and not proxy_ok):
            return "NO_BUSINESS_RECOVERY_IN_WINDOW"
        return "UNKNOWN"

    def replace(self):
        down = rec["switch"]("disconnect", clock())
        self.phase = "absent"
        self.check(network=False)
        self.sample(0, False)
        time.sleep(max(0, down+3-clock()))
        self.sample(0, False)
        self.timing("absent_s", down, clock())
        up = rec["switch"]("connect", clock())
        self.index = lab["network"]()[3][DEV]
        self.note("new_ifindex", self.index)
        require(self.index != self.old, "UNKNOWN_INDEX_REUSED")
        with self.witness():
            self.check()
            while trace() != "ready":
                self.check()
                require(clock()-up < 90, "PRE_RESTART_WARP_NOT_READY")
                time.sleep(0.3)
            self.fixed_routes = routes(self.base[1][1])
            result = self.measure("pre", up)
            self.note("pre_restart", result)
            if result != "ROUTED_ONLY":
                return "PRE_RESTART_" + result
            require(trace() == "ready")
            self.check()
            self.sample(self.index, False)
            previous = self.ad, self.identity, self.inode
            with Events(self.ad[0], self.project) as events:
                self.events = events
                self.check()
                self.note("pre_restart_invariants", "14665+8119=200 peers/netns/routes/index=unchanged")
                self.note("entrypoint_rewrites_same_bound", "true")
                self.phase = "restart"
                self.restart = clock()
                self.wall = wall_floor()
                try:
                    sp.run(["docker", "restart", "-t", "6", AD], check=True, capture_output=True, timeout=25)
                    self.listener(previous)
                    result = self.measure("restart", self.restart)
                    self.check()
                    self.sample(self.index, False)
                    events.check(final=True)
                    if result == "NO_BUSINESS_RECOVERY_IN_WINDOW":
                        result = "NO_BUSINESS_RECOVERY"
                    if result not in ("BOUND_RESTORED", "ROUTED_ONLY", "STALE_INDEX",
                                      "DIRECT_EGRESS", "NO_BUSINESS_RECOVERY"):
                        result = "UNKNOWN"
                    return "RESTART_" + result
                finally:
                    time.sleep(0.2)
                    self.note("events", " ".join(e for e, _ in events.rows) or "none")
                    for event, observed in events.rows:
                        if event == "start":
                            self.timing("restart_to_started_s", self.restart, observed)
                    events.check()

    def outage(self):
        self.phase = "blocked"
        self.check()
        require(trace() == "ready")
        _, start, _ = self.poll("block")
        require(start is not None)
        failures = 0
        with ThreadPoolExecutor(max_workers=2) as pool:
            for attempt in (1, 2):
                test = pool.submit(rec["probe"], 14665)
                outer = pool.submit(trace)
                while not (test.done() and outer.done()):
                    device, _, end = self.poll()
                    print(f"B1.8 blocked_s={clock()-start:.3f} ifindex={device}")
                    if end is not None:
                        break
                    time.sleep(0.25)
                row, status = test.result(), outer.result()
                self.note(f"blocked_probe_{attempt}", f"14665 curl={row[2]} http={row[3]} trace={status}")
                if not rec["ok"](row) and status == "failed" and clock() <= start+8:
                    if not failures:
                        self.failed = row[0]
                    failures += 1
                self.check(network=False)
                time.sleep(0.2)
        while True:
            device, _, end = self.poll()
            if end is not None:
                break
            time.sleep(0.1)
        self.timing("outage_s", start, end)
        self.note("nft_drop_observed", self.drops > 0)
        proven = end-start >= 8 and failures == 2 and self.drops > 0
        self.note("outage_proven", proven)
        require(proven or self.changed, "OUTAGE_UNPROVEN")
        return end

    def flap(self):
        with self.witness():
            start = self.outage()
            self.phase = "warp_ready"
            while clock()-start < 80:
                self.check(network=False)
                if trace() == "ready":
                    self.timing("unblock_to_warp_ready_s", start, clock())
                    break
                time.sleep(0.3)
            else:
                self.note("warp_data_plane", "not_ready")
                return "UNKNOWN"
            self.index = self.poll()[0]
            self.note("recovered_ifindex", self.index)
            self.check()
            result = self.measure("flap", start)
            self.sample(self.index, False)
            return result

    def diagnostics(self):
        # No raw lines, addresses, exception text or command arguments go to stdout.
        if self.wall is None:
            return
        try:
            raw = sp.check_output(["docker", "logs", "--since", f"{self.wall:.6f}", AD],
                                  stderr=sp.STDOUT, timeout=6)
            self.note("mac_ok", b"shared network MAC=PASS" in raw)
            self.note("copied", b"AdGuard read-only file copied equality=PASS" in raw)
            self.note("config_done", b"B1.5 starting AdGuard" in raw)
            code = read("docker", "inspect", "-f", "{{.State.Status}} {{.State.ExitCode}}", AD)
            if re.fullmatch(r"[a-z]+ \d+", code):
                self.note("container_status_exit", code)
            e6 = runpy.run_path(str(HERE / "warp-e6.py"))
            e6["report_stages"]({AD: (AD,), WARP: (WARP,)}, f"{self.wall:.6f}")
            with redirect_stdout(io.StringIO()) as markers:
                rec["native"](self.wall, time.time(), self.leg)
            native = markers.getvalue()
            print(native, end="")
            transitions = re.findall(r"native=(WAITING_RECOVERY|RECOVERING|CONNECTED|CONNECTING|DISCONNECTED) ", native)
            self.note("native_states", " → ".join(transitions) or "unobserved")
        except Exception:
            self.note("diagnostics", "unavailable")

    def run(self, model):
        raw = (HERE.parent / "fixtures" / "warp-e6.yml").read_text()
        model.write_text(lab["protocol_model"](raw, b16["B15_CONTROL_RUN_ID"], "http2"))
        self.note("control", f"HTTP2 Bound={DEV} sorted_slot={int(b16['B15_CONTROL_RUN_ID']) % 2}")
        digest = lab["executable_digest"]
        self.note("adguard_sha256", digest("grinch27/adguardvpn-cli:release", "adguardvpn-cli"))
        self.note("warp_sha256", digest("local/warp-adguard-a:latest", "/bin/warp-svc"))
        up = ["docker", "compose", "-p", self.project, "-f", str(model), "up", "-d",
              "--no-build", "--pull", "never", "--no-recreate"]
        sp.run(up+[HOLDER, WARP], capture_output=True, check=True, timeout=40)
        self.base = lab["ready"](self.leg)
        self.index = self.old = self.base[3][DEV]
        self.note("old_ifindex", self.old)
        self.wall = wall_floor()
        begin = clock()
        sp.run(up+[HOLDER, AD, PROXY], capture_output=True, check=True, timeout=35)
        self.others = self.peers()
        require(self.others[0][0] == self.base[1] and self.others[1][0] == self.base[0])
        require(read("docker", "inspect", "-f", "{{.HostConfig.RestartPolicy.Name}}", AD) == "no")
        self.listener()
        result = self.measure("initial", begin)
        require(result == "INITIAL_BOUND", result)
        return self.replace() if self.leg == "B1.7" else self.flap()


def main(leg):
    if (leg not in PASS or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted" or os.getenv("DOCKER_HOST")
            or os.getenv("GITHUB_REPOSITORY") != "Grinch27/docker-builder"
            or os.getenv("GITHUB_REF") != "refs/heads/main" or os.getenv("GITHUB_EVENT_NAME") != "push"
            or not os.environ["GITHUB_RUN_ID"].isdecimal()):
        raise SystemExit("hosted main push only")
    study = Study(leg)
    result = "UNKNOWN"
    try:
        with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as temp:
            result = study.run(Path(temp) / "bound.yml")
    except Exception as exc:
        study.note("failure_phase", study.phase)
        study.note("failure_kind", type(exc).__name__)
        reason = str(exc) if isinstance(exc, Verdict) else "UNKNOWN"
        result = ("RESTART_" if study.phase == "restart" else "") + reason
    finally:
        study.diagnostics()
    if study.changed and leg == "B1.8":
        study.note("recovery_observation", result.removeprefix("SAME_INDEX_"))
        result = "DEVICE_RECREATED_DURING_OUTAGE"
    root = Path(os.environ["ADGUARD_ACCOUNT_ROOT"])
    try:
        snapshot = sp.check_output(["bash", str(root/"check-pool.sh")], stderr=sp.DEVNULL, timeout=30)
        require(snapshot == (root/"pool.before").read_bytes())
        study.note("pool_unchanged", True)
    except Exception:
        study.note("pool_unchanged", False)
        study.note("binding_result", result)
        result = "ACCOUNT_POOL_CHECK_FAILED"
    study.note("final", result)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
        out.write(f"### {leg} · {result}\n\n| 指标 | 观测值 |\n|---|---|\n")
        for key, value in study.metrics.items():
            out.write(f"| {key} | {value} |\n")
        out.write("\n耗时用单调时钟，原生状态见独立的 REC 日志时间轴。\n\n")
    if result not in PASS[leg]:
        raise SystemExit(1)


if __name__ == "__main__":
    main(sys.argv[1])
