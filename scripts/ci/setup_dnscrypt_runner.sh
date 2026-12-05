#!/usr/bin/env bash
# Requirements: install runner-local DNSCrypt Proxy 2 using Google DoH for the host and Docker bridge.
# Unknowns: the hosted Runner image and Docker bridge gateway are selected dynamically at runtime.
# Optimization: use official static Google DoH stamps; do not add resolver-list or multi-level bootstrap dependencies.
# Risks/verification: bind only loopback and the private Docker bridge gateway; verify host DNS and Google-reported ECS.
set -euo pipefail
export LC_ALL=C

readonly DNSCRYPT_VERSION="2.1.21"
readonly DNSCRYPT_ARCHIVE_URL="https://github.com/DNSCrypt/dnscrypt-proxy/releases/download/${DNSCRYPT_VERSION}/dnscrypt-proxy-linux_x86_64-${DNSCRYPT_VERSION}.tar.gz"
readonly DNSCRYPT_CONFIG_DIR="/etc/dnscrypt-proxy"
readonly DNSCRYPT_CONFIG_FILE="${DNSCRYPT_CONFIG_DIR}/dnscrypt-proxy.toml"
readonly DNSCRYPT_BINARY_PATH="/usr/sbin/dnscrypt-proxy"
readonly DNSCRYPT_UNIT_FILE="/etc/systemd/system/dnscrypt-proxy.service"
readonly DOCKER_DAEMON_CONFIG="/etc/docker/daemon.json"

for command_name in curl tar python3 docker sudo systemctl; do
    command -v "${command_name}" >/dev/null 2>&1 || {
        printf 'Required command is missing: %s\n' "${command_name}" >&2
        exit 1
    }
done

[[ "$(uname -m)" == "x86_64" ]] || {
    printf 'DNSCrypt release asset supports x86_64 only; detected %s\n' "$(uname -m)" >&2
    exit 1
}
sudo -n true

if ! command -v dig >/dev/null 2>&1; then
    sudo apt-get update -qq
    sudo apt-get install -y -qq --no-install-recommends bind9-dnsutils
fi
command -v dig >/dev/null 2>&1

bridge_gateway="$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}')"
[[ -n "${bridge_gateway}" ]] || {
    printf 'Docker bridge gateway was not found.\n' >&2
    exit 1
}
python3 - "${bridge_gateway}" <<'PY'
import ipaddress
import sys

gateway = ipaddress.ip_address(sys.argv[1])
if gateway.version != 4 or not gateway.is_private or gateway.is_loopback or gateway.is_link_local:
    raise SystemExit(f"Unsupported Docker bridge gateway: {gateway}")
PY

sudo python3 - "${bridge_gateway}" "${DOCKER_DAEMON_CONFIG}" <<'PY'
import json
import os
import sys
import tempfile
from pathlib import Path

gateway = sys.argv[1]
path = Path(sys.argv[2])
path.parent.mkdir(parents=True, exist_ok=True)

if path.exists():
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Invalid Docker daemon configuration {path}: {exc}") from exc
    if not isinstance(config, dict):
        raise SystemExit(f"Docker daemon configuration must be a JSON object: {path}")
else:
    config = {}

config["dns"] = [gateway]
fd, temporary_name = tempfile.mkstemp(prefix=".daemon.json.", dir=path.parent)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(config, stream, indent=2)
        stream.write("\n")
    os.chmod(temporary_name, 0o644)
    os.replace(temporary_name, path)
finally:
    try:
        os.unlink(temporary_name)
    except FileNotFoundError:
        pass
PY

sudo systemctl restart docker.service
for attempt in {1..20}; do
    if docker info >/dev/null 2>&1; then
        break
    fi
    sleep 1
done
docker info >/dev/null
gateway_after_restart="$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}')"
[[ "${gateway_after_restart}" == "${bridge_gateway}" ]] || {
    printf 'Docker bridge gateway changed across restart: %s -> %s\n' \
        "${bridge_gateway}" "${gateway_after_restart}" >&2
    exit 1
}

temporary_directory="$(mktemp -d)"
trap 'rm -rf "${temporary_directory}"' EXIT
archive_path="${temporary_directory}/dnscrypt-proxy.tar.gz"
curl -fsSL --retry 3 --connect-timeout 15 --max-time 180 \
    "${DNSCRYPT_ARCHIVE_URL}" -o "${archive_path}"
tar -xzf "${archive_path}" -C "${temporary_directory}"
binary_path="$(find "${temporary_directory}" -type f -name dnscrypt-proxy -print -quit)"
[[ -n "${binary_path}" ]] || {
    printf 'dnscrypt-proxy executable was not found in the official release archive.\n' >&2
    exit 1
}
sudo install -m 0755 "${binary_path}" "${DNSCRYPT_BINARY_PATH}"
version_output="$("${DNSCRYPT_BINARY_PATH}" -version 2>&1)"
printf '%s\n' "${version_output}"
[[ "${version_output}" == *"${DNSCRYPT_VERSION}"* ]] || {
    printf 'Unexpected DNSCrypt Proxy version; expected %s.\n' "${DNSCRYPT_VERSION}" >&2
    exit 1
}

sudo install -d -m 0755 "${DNSCRYPT_CONFIG_DIR}"
sudo tee "${DNSCRYPT_CONFIG_FILE}" >/dev/null <<EOF
server_names = ["google", "google-alt"]
listen_addresses = ["127.0.0.1:53", "${bridge_gateway}:53"]
max_clients = 250

ipv4_servers = true
ipv6_servers = false
dnscrypt_servers = false
doh_servers = true
odoh_servers = false
require_dnssec = false
force_tcp = false

timeout = 5000
keepalive = 30
cache = true
cache_size = 512
log_level = 2
use_syslog = false

ignore_system_dns = true
netprobe_timeout = 30
netprobe_address = "8.8.8.8:53"

# Keep edns_client_subnet unset. Google Public DNS derives ECS from the
# public source address seen by Google and forwards at most /24 or /56.
# The Runner's private interface subnet is not a valid public ECS prefix.

[static."google"]
stamp = "sdns://AgUAAAAAAAAABzguOC44LjggalBisNF41VbxY7E7Gw8ZQ10CWIKRzHVYnf7m6xHI1cMHOC44LjguOAovZG5zLXF1ZXJ5"

[static."google-alt"]
stamp = "sdns://AgUAAAAAAAAABzguOC40LjQgalBisNF41VbxY7E7Gw8ZQ10CWIKRzHVYnf7m6xHI1cMHOC44LjQuNAovZG5zLXF1ZXJ5"
EOF

sudo "${DNSCRYPT_BINARY_PATH}" -check -config "${DNSCRYPT_CONFIG_FILE}"

sudo tee "${DNSCRYPT_UNIT_FILE}" >/dev/null <<'EOF'
[Unit]
Description=DNSCrypt Proxy 2 for GitHub Actions Runner
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/etc/dnscrypt-proxy
ExecStart=/usr/sbin/dnscrypt-proxy -config /etc/dnscrypt-proxy/dnscrypt-proxy.toml
Restart=on-failure
RestartSec=2
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl start dnscrypt-proxy.service
for attempt in {1..15}; do
    if systemctl is-active --quiet dnscrypt-proxy.service; then
        break
    fi
    sleep 1
done
if ! systemctl is-active --quiet dnscrypt-proxy.service; then
    sudo systemctl status dnscrypt-proxy.service --no-pager || true
    exit 1
fi

if systemctl is-active --quiet systemd-resolved.service && command -v resolvectl >/dev/null 2>&1; then
    sudo install -d -m 0755 /etc/systemd/resolved.conf.d
    sudo tee /etc/systemd/resolved.conf.d/90-dnscrypt-proxy.conf >/dev/null <<'EOF'
[Resolve]
DNS=127.0.0.1
FallbackDNS=
Domains=~.
EOF
    sudo systemctl restart systemd-resolved.service
    sudo resolvectl flush-caches
    sudo resolvectl status --no-pager
else
    sudo rm -f /etc/resolv.conf
    printf 'nameserver 127.0.0.1\noptions timeout:2 attempts:2\n' |
        sudo tee /etc/resolv.conf >/dev/null
fi

for attempt in {1..20}; do
    if getent hosts example.com >/dev/null 2>&1; then
        break
    fi
    sleep 1
done
getent hosts example.com

ecs_output="$(dig @127.0.0.1 +time=5 +tries=2 +short TXT o-o.myaddr.l.google.com)"
printf '%s\n' "${ecs_output}"
ecs_prefix="$(printf '%s\n' "${ecs_output}" |
    sed -n 's/^"edns0-client-subnet \([^"]*\)"$/\1/p' |
    head -n 1)"
[[ -n "${ecs_prefix}" ]] || {
    printf 'Google Public DNS did not report an ECS prefix for the Runner egress network.\n' >&2
    exit 1
}
python3 - "${ecs_prefix}" <<'PY'
import ipaddress
import sys

network = ipaddress.ip_network(sys.argv[1], strict=False)
if not network.network_address.is_global:
    raise SystemExit(f"Google reported a non-global ECS prefix: {network}")
maximum_prefix = 24 if network.version == 4 else 56
if network.prefixlen > maximum_prefix:
    raise SystemExit(f"Google reported an over-specific ECS prefix: {network}")
print(f"Google-reported ECS prefix: {network}")
PY

printf 'DNSCrypt Proxy %s is ready; host DNS uses 127.0.0.1 and Docker bridge DNS uses %s.\n' \
    "${DNSCRYPT_VERSION}" "${bridge_gateway}"
