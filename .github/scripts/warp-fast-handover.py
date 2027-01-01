"""Bounded S2.1 experiment. Only WARP A may be switched on the disposable E6 runner."""
import os
from pathlib import Path
import runpy
import subprocess
import time

HERE = Path(__file__).resolve().parent
rec = runpy.run_path(str(HERE / "warp-recovery.py"))
egress = runpy.run_path(str(HERE / "warp-a-egress.py"))
clock = time.monotonic
LIMIT = 5
# Keep the later 8119 Dallas DNS assertion cold for connectivity.cloudflareclient.com.
HTTP_URL = "https://www.cloudflare.com/cdn-cgi/trace"


class Experiment:
    def __init__(self):
        self.original = rec["snapshot"]()
        self.start = clock()
        self.wall = time.time()
        self.round = 0
        self.withdrawals = 0

    def log(self, event):
        print(f"S2.1 round={self.round} t={clock()-self.start:.3f} {event}", flush=True)

    def check(self, connected):
        if rec["snapshot"]() != self.original:
            raise RuntimeError("S2.1 container or original listener changed")
        wanted = "Connected" if connected else "Disconnected"
        if f"Status update: {wanted}" not in rec["warp"]("status").splitlines():
            raise RuntimeError("S2.1 unexpected WARP state")
        actual = rec["read"]("docker", "exec", rec["WARP"], "sh", "-c",
                             "if test -d /sys/class/net/CloudflareWARP; then echo up; else echo down; fi")
        if actual != ("up" if connected else "down"):
            raise RuntimeError("S2.1 unexpected tunnel interface state")

    def switch(self, action, trigger):
        start = clock()
        self.log(f"{action} request decision_to_request_s={start-trigger:.3f}")
        ready = rec["switch"](action, start)
        self.log(f"{action} confirmed switch_s={ready-start:.3f}")
        return ready

    def probe(self, phase, port):
        row = rec["probe"](port, HTTP_URL if port == 8119 else rec["URL"])
        self.log(f"{phase} port={port} curl={row[2]} http={row[3]} request_s={row[1]-row[0]:.3f}")
        return rec["ok"](row), row[1]

    def verified_request(self, phase):
        # The same authenticated request and socket-owner check as E6-B, without
        # its usual retry. Status 20 is reserved for an actual failed request.
        self.log(f"{phase} port=14665 begin")
        try:
            egress["verify"](single=True)
        except subprocess.CalledProcessError as exc:
            if exc.returncode == 22:
                self.switch("disconnect", clock())
                self.withdrawals += 1
                raise RuntimeError("S2.1 direct egress observed under WARP A") from None
            if exc.returncode == 21:
                raise RuntimeError("S2.1 HTTP 200 without conclusive WARP egress") from None
            if exc.returncode != 20:
                raise
            detected = clock()
            self.log(f"{phase} port=14665 failed")
            return False, detected
        self.log(f"{phase} port=14665 HTTP=200 egress=CloudflareWARP")
        return True, clock()

    def enhanced(self):
        ok, end = self.verified_request("first")
        if not ok:
            return end
        # Observe past the second interruption seen around t+2s in run 212.
        first = end
        pairs = 0
        while True:
            if pairs:
                ok, end = self.probe("stable", 14665)
                if not ok:
                    return end
            ok, end = self.probe("stable", 8119)
            if not ok:
                return end
            pairs += 1
            if pairs >= 4 and end-first >= 5:
                break
            time.sleep(1)
        ok, end = self.verified_request("final")
        if not ok:
            return end
        self.check(True)
        self.log(f"stable pairs={pairs} window_s={end-first:.3f} nine_unchanged=yes same_listener=yes")
        return None

    def direct(self, down):
        # A single good direct request takes the fast path. A failed direct
        # request instead requires the original four-success stability gate.
        ok, end = self.probe("direct-first", 14665)
        if ok:
            self.check(False)
            self.log(f"direct restored mode=fast elapsed_s={end-down:.3f}")
            return end
        streak = 0
        while clock() - down < 60:
            ok, end = self.probe("direct", 14665)
            if ok:
                if not streak:
                    first = end
                streak += 1
                if streak >= 4 and end-first >= 3:
                    self.check(False)
                    self.log(f"direct restored mode=restabilized elapsed_s={end-down:.3f}")
                    return end
            else:
                streak = 0
            time.sleep(1)
        raise RuntimeError("S2.1 direct recovery not established; WARP A left off")

    def run(self):
        self.check(True)
        for number in range(1, LIMIT + 1):
            self.round = number
            failed = self.enhanced()
            if failed is None:
                result = "CONVERGED" if self.withdrawals else "NO_FAILURE_OBSERVED"
                self.log(f"final={result} withdrawals={self.withdrawals} reentries={self.round-1}")
                return
            down = self.switch("disconnect", failed)
            self.withdrawals += 1
            restored = self.direct(down)
            if self.round == LIMIT or clock()-self.start > 195:
                raise RuntimeError("S2.1 did not converge; stopping on verified direct service")
            self.switch("connect", restored)


def main():
    if (os.getenv("RUNNER_ENVIRONMENT") != "github-hosted" or os.getenv("DOCKER_HOST")
            or os.getenv("GITHUB_REPOSITORY") != "Grinch27/docker-builder"
            or os.getenv("GITHUB_REF") != "refs/heads/main" or os.getenv("S21") != "true"
            or os.getenv("GITHUB_EVENT_NAME") != "push" or not os.environ["GITHUB_RUN_ID"].isdecimal()):
        raise RuntimeError("S2.1 requires the marked hosted main push")
    test = Experiment()
    try:
        test.run()
    except (Exception, SystemExit):
        test.log(f"final=FAILED withdrawals={test.withdrawals}")
        raise
    finally:
        try:
            rec["native"](test.wall, time.time(), "S2.1")
        except (ValueError, OSError, subprocess.SubprocessError):
            test.log("native=unavailable")


if __name__ == "__main__":
    main()
