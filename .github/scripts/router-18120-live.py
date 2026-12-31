"""Sequential live probes on the existing nine-service CI deployment. No request retries."""
import re
import subprocess
import sys
import time


def output(*cmd):
    return subprocess.check_output(cmd, text=True, stderr=subprocess.STDOUT, timeout=10).strip()


def snapshot():
    services = ("curl_14665", "warp_14665", "adguardvpn_14665", "3proxy_8119",
                "curl_14666", "warp_14666", "3proxy_14666", "3proxy_8120", "3proxy_18120")
    cmd = ["docker", "compose", "-f", sys.argv[1], "ps", "-q"]
    ids = {s: output(*cmd, s) for s in services}
    assert len(set(ids.values())) == len(services) and all(ids.values()), "Missing Compose services"
    fmt = "{{.State.Status}} {{.RestartCount}} {{.State.StartedAt}}"
    states = output("docker", "inspect", "-f", fmt, *ids.values()).splitlines()
    assert len(states) == len(services) and all(s.startswith("running 0 ") for s in states), "Service stopped or restarted"
    for name in ("warp_14665", "warp_14666"):
        status = output("docker", "exec", ids[name], "warp-cli", "--accept-tos", "status")
        assert "Status update: Connected" in status.splitlines(), name
    # Separate management status from actual business success. Never dump the command output.
    try:
        status = output("docker", "exec", ids["adguardvpn_14665"], "adguardvpn-cli", "status")
        mark = re.search(r"\b(disconnected|connected)\b", status.lower())
        cli = mark[1] if mark else "unknown"
    except subprocess.SubprocessError:
        cli = "unknown"
    print(f"18120 WARP A+B connected, AdGuard CLI={cli}", flush=True)
    return ids, states


def logs(name, since):
    return output("docker", "logs", "--since", since, name).splitlines()


def queries(name, since, host):
    for line in logs(name, since):
        fields = dict(f.split(":", 1) for f in line.split("\t") if ":" in f)
        if (fields.get("message", "").strip('"').rstrip(".").lower() == host
                and fields.get("type") in ("A", "AAAA")):
            yield fields


def check(ids, host, path, port):
    service, other = ("3proxy_8119", "3proxy_8120") if port == 8119 else ("3proxy_8120", "3proxy_8119")
    dns, wrong_dns = "dnscrypt_15342", "dnscrypt_15341"
    if port == 8120:
        dns, wrong_dns = wrong_dns, dns
    since = output("date", "-u", "+%FT%T.%NZ")
    req = subprocess.run(["curl", "--disable", "--silent", "--fail", "--noproxy", "",
                          "--proxy", "http://127.0.0.1:18120", "--connect-timeout", "10", "--max-time", "30",
                          "--write-out", "\\n%{http_connect} %{http_code} %{ssl_verify_result} %{size_download}\\n",
                          "https://" + host + path], stdout=subprocess.PIPE, timeout=35)
    body, _, metrics = req.stdout.rstrip(b"\n").rpartition(b"\n")
    valid = re.fullmatch(rb"200 200 0 [1-9][0-9]*", metrics)
    print(f"18120 expected={port} curl={req.returncode} CONNECT/HTTP/TLS/body={bool(valid and body)}", flush=True)
    assert req.returncode == 0 and valid and body, "HTTPS request did not complete"
    if port == 8120:
        assert re.search(rb"(?m)^warp=(on|plus)\r?$", body), "Missing WARP trace"
    # Wait for log delivery only. Keep requests separate so a prior hit cannot pass a later test.
    for _ in range(10):
        routed = [l for l in logs(ids["3proxy_18120"], since) if " port:443 " in l]
        parent = [l for l in logs(ids[service], since) if " port:443 " in l]
        answered = list(queries(dns, since, host))
        if routed and parent and answered:
            break
        time.sleep(.3)
    assert len(routed) == 1 and f"result:00000 port:443 parent_port:{port} hops:1" in routed[0], "Wrong router hop"
    assert len(parent) == 1 and "result:00000 " in parent[0] and "parent:127.0.0.1 hops:1" in parent[0], service
    assert not any(" port:443 " in l for l in logs(ids[other], since)), "Other parent used"
    assert any(q.get("host") == "127.0.0.1" and q.get("return") == "PASS" and q.get("cached") == "0"
               for q in answered), "Fresh DNS answer missing from " + dns
    assert not list(queries(wrong_dns, since, host)), "Unexpected resolver also queried"
    print(f"18120 -> {port} -> {dns}: parent hop, DNS attribution and HTTPS PASS", flush=True)


if __name__ == "__main__":
    before = snapshot()
    check(before[0], "js.stripe.com", "/v3/", 8119)
    check(before[0], "speed.cloudflare.com", "/cdn-cgi/trace", 8120)
    assert snapshot() == before, "Service identity or start time changed"
    print("18120 both routes, nine unchanged services PASS")
