"""Exercise the Compose router image against two loopback HTTP stubs. No VPN or external DNS."""
import json
import select
import socket
import subprocess
import sys
import time
from pathlib import Path

# Independent expectations include exact-only hosts as well as domain suffixes.
SUFFIXES = """chatgpt.com openai.com oaistatic.com oaiusercontent.com oaistatsig.com
workos.com workoscdn.com ct.sendgrid.net intercom.io intercomcdn.com ingest.sentry.io
browser-intake-datadoghq.com""".split()
EXACT = "cdn.openaimerge.com challenges.cloudflare.com workos.imgix.net js.stripe.com humb.apple.com".split()


def run_router():
    compose = ["docker", "compose", "-f", ".github/fixtures/warp-e6.yml"]
    service = json.loads(subprocess.check_output(compose + ["config", "--format", "json"]))["services"]["3proxy_18120"]
    assert service["network_mode"] == "host" and set(service["depends_on"]) == {"3proxy_8119", "3proxy_8120"}
    assert service["platform"] == "linux/amd64" and service["pull_policy"] == "never"
    assert service["container_name"] == "3proxy_18120"
    cmd = service["command"]
    rules = [line.split() for line in cmd[-1].splitlines() if line.startswith(("auth ", "allow ", "parent ", "deny "))]
    sources = "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,10.53.0.0/24,10.54.0.0/24,fd53::/64,fd54::/64"
    assert rules == [["auth", "iponly"], ["allow", "*", sources, rules[1][3]],
                     ["parent", "1000", "http", "127.0.0.1", "8119"],
                     ["allow", "*", sources], ["parent", "1000", "http", "127.0.0.1", "8120"], ["deny", "*"]]
    assert sorted(rules[1][3].split(",")) == sorted(EXACT + SUFFIXES + ["*." + d for d in SUFFIXES])
    assert "fakeresolve" in cmd[-1].splitlines()
    opts = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges:true"]
    router = subprocess.check_output(["docker", "run", "-d", "--pull", "never", "--network", "none", *opts,
                                      "--entrypoint", cmd[0],
                                      service["image"], *cmd[1:]], text=True).strip()
    try:
        subprocess.run(["docker", "run", "--rm", "-i", "--pull", "never", *opts,
                        "--read-only", "--network", "container:" + router, "python:3-alpine", "python3", "-I", "-", "probe"],
                       input=Path(__file__).read_bytes(), check=True, timeout=65)
    finally:
        subprocess.run(["docker", "rm", "-f", router], check=True, stdout=subprocess.DEVNULL)


def probe():
    parents = {port: socket.create_server(("127.0.0.1", port)) for port in (8119, 8120)}
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", 18120), 1).close()
            break
        except ConnectionRefusedError:
            time.sleep(.05)
    else:
        raise SystemExit("18120 did not start")

    def check(host, port, method):
        connect = method == "CONNECT"
        uri = host + ":443" if connect else "http://" + host + "/test"
        with socket.create_connection(("127.0.0.1", 18120), 5) as client:
            client.sendall(f"{method} {uri} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
            ready = select.select([client, *parents.values()], [], [], 5)[0]
            if port not in parents:
                assert ready == [client] and client.makefile("rb").readline().split()[1] == b"502", (method, port)
                return
            assert ready == [parents[port]], (host, method, port)
            with parents[port].accept()[0] as conn:
                conn.settimeout(3)
                with conn.makefile("rb") as stream:
                    first = stream.readline().split()
                    assert first[:2] == [method.encode(), uri.encode()], (host, method, first[:2])
                    while stream.readline().strip():
                        pass
                if connect:
                    conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                else:
                    conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 2\r\n\r\nOK")
                with client.makefile("rb") as stream:
                    assert stream.readline().split()[1] == b"200"
                    while stream.readline().strip():
                        pass
                    if connect:
                        client.sendall(b"OK")
                        assert conn.recv(2, socket.MSG_WAITALL) == b"OK"
                        conn.sendall(b"OK")
                    assert stream.read(2) == b"OK"

    listed = EXACT + SUFFIXES + ["test." + s for s in SUFFIXES] + ["a.b.chatgpt.com"]
    other = ["example.invalid", "notchatgpt.com", "openai.com.example.invalid", "192.0.2.1",
             "cloudflare.com"] + ["other." + s for s in EXACT]
    for method in ("GET", "CONNECT"):
        for host in listed:
            check(host, 8119, method)
        for host in other:
            check(host, 8120, method)
    for port in (8119, 8120):
        parents.pop(port).close()
        for method in ("GET", "CONNECT"):
            check("chatgpt.com", 8119, method)
            check("example.invalid", 8120, method)
        parents[port] = socket.create_server(("127.0.0.1", port))
    print("18120 isolated: 29 ACL entries, 80 GET/CONNECT cases, 8 parent outage controls PASS")


if __name__ == "__main__":
    if sys.argv[1:] == ["probe"]:
        probe()
    else:
        run_router()
