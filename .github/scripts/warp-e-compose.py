"""Render a standalone, disposable nine-service model from the checked-out deployment."""
import json
import os
from pathlib import Path
import subprocess

lab = Path(os.environ["LAB"])
code = lab / "code"
mount = f"{code}:/lab:ro"
source = "deploy/warp-adguardvpn/compose.yml"
model = json.loads(subprocess.check_output(
    ["docker", "compose", "-f", source, "config", "--format", "json"]))
model["name"] = "route-e-" + os.environ["GITHUB_RUN_ID"]
services = model["services"]
assert len(services) == 7
model["volumes"].pop("warp_start", None)
for volume in model["volumes"].values():
    volume.pop("name", None)

# Reuse E0 transport, Exec ID matching and bounded response decoder with fixed live actions.
client = (code / "client.sh").read_text()
prefix, rest = client.split('case "$test_case" in', 1)
_, suffix = rest.split("payload=$(printf", 1)
(code / "live.sh").write_text(prefix + r'''case "$test_case" in
    connect|disconnect) action="timeout -k 1s 10s warp-cli --accept-tos $test_case";;
    permit)
        case "$3" in ''|*[!a-f0-9-]*) exit 78;; esac
        case "$4" in ''|*[!0-9]*) exit 78;; esac
        action="sh /lab/permit $3 $4";;
    *) exit 78;;
esac
expected=EXIT=0
payload=$(printf''' + suffix.replace(' -lt 50 ', ' -lt 110 '))
(code / "permit").write_text(r'''set -eu
test "$1" = "$(cat /gate/epoch)" || exit 41
test "$2" = "$(cat /sys/class/net/CloudflareWARP/ifindex)" || exit 43
tmp=$(mktemp /gate/new.XXXXXX)
trap 'rm -f "$tmp"' EXIT
echo "$1 $2" > "$tmp"
ln "$tmp" /gate/grant || exit 42
''')
for path in (code / "permit", code / "live.sh"):
    path.chmod(0o644)

for port, target in (("14665", "adguardvpn_14665"), ("14666", "3proxy_14666")):
    ctl = "curl_" + port
    warp = services["warp_" + port]
    peer = services[target]
    holder = {key: warp.pop(key) for key in ("dns", "ports", "networks", "sysctls")}
    holder.update(image="curlimages/curl:latest", user="0:0", container_name=ctl,
                  pull_policy="never", restart="unless-stopped", read_only=True,
                  cap_drop=["ALL"], security_opt=["no-new-privileges:true"],
                  entrypoint=["/bin/sh", "-ec"], command=["exec sleep 86400"],
                  tmpfs=["/tmp"], volumes=[mount, "/var/run/docker.sock:/var/run/docker.sock:rw"])
    services[ctl] = holder
    for service in (warp, peer):
        service.pop("depends_on", None)
        service["network_mode"] = "service:" + ctl
        service["pull_policy"] = "never"
        service["volumes"] = [m for m in service.get("volumes", []) if m["source"] != "warp_start"]
    if port == "14665":
        warp.pop("build", None)
        assert warp["image"] == "local/warp-adguard-a:latest"
        host = warp["environment"].pop("A_HOST")
        warp["environment"] = list(warp["environment"]) + ["A_HOST=" + host]
        peer["image"] = "local/adguardvpn-cli:release"
        # The A command performs the direct SOCKS test before starting warp-svc.
        continue
    warp["image"] = "local/cloudflare-warp:latest"
    assert not any(warp["environment"].values())
    warp["environment"] = list(warp["environment"])
    mdm = warp["command"][-1].split("chmod 600 /var/lib/cloudflare-warp/mdm.xml\n")
    assert len(mdm) == 2 and "tunnelonly" in mdm[0]
    warp["command"][-1] = mdm[0] + "chmod 600 /var/lib/cloudflare-warp/mdm.xml\nexec /bin/warp-svc\n"
    body = peer["command"][-1]
    peer["tmpfs"] = ["/gate"]
    peer["volumes"].append(mount)
    peer["command"] = ["/bin/sh", "-euc", r'''umask 077
cat /proc/sys/kernel/random/uuid > /gate/epoch
until test -s /gate/grant; do sleep 0.2; done
read -r epoch index < /gate/grant
test "$$epoch" = "$$(cat /gate/epoch)"
test "$$index" = "$$(cat /sys/class/net/CloudflareWARP/ifindex)"
''' + body]

for service in services.values():
    # Normalize Compose's dollar escaping when parsing the exported model again.
    service["command"][-1] = service["command"][-1].replace("$$", "$").replace("$", "$$")
dest = lab / "compose.json"
dest.write_text(json.dumps(model, indent=2))
final = json.loads(subprocess.check_output(
    ["docker", "compose", "-f", str(dest), "config", "--format", "json"]))
assert len(final["services"]) == 9 and len(final["volumes"]) == 2
for key, spec in final["services"].items():
    assert spec["pull_policy"] == "never" and not spec.get("privileged")
    socket = any(m["target"] == "/var/run/docker.sock" for m in spec.get("volumes", []))
    assert socket == key.startswith("curl_")
    subprocess.run(["sh", "-n"], input=spec["command"][-1].replace("$$", "$"), text=True, check=True)
print("E model: nine services, two WARP state volumes, no shared readiness volume")
