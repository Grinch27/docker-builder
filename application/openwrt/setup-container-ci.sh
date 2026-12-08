#!/usr/bin/env bash
# Append to application/openwrt/test-runtime.sh after WAN/APK integration, before its EXIT cleanup.
# Requires the approved public-only setup-container.sh and existing container/client/report definitions.
# Unknowns: installed DNSCrypt version and real Ali/Cisco upstream availability.
# Risk/verification: only disposable DNS configuration; no extra privileges, Quad9, clock or LAN switch.
# Do not run as a separate workflow step: test-runtime.sh owns container lifetime.

report "START: setup DNS core (container)"
setup_lan_before=$(docker exec "$container" uci get network.lan.ipaddr)
docker cp application/openwrt/setup-container.sh "$container:/tmp/setup-container.sh"
if ! docker exec "$container" bash /tmp/setup-container.sh --container --check; then
  report "FAIL: setup container preflight"
  exit 1
fi
if ! timeout 480s docker exec "$container" bash /tmp/setup-container.sh --container --prepare-core; then
  report "FAIL: setup container DNS core preparation"
  exit 1
fi
if ! docker exec "$container" bash -ec '
  set -o pipefail
  for dns in 127.0.0.1:15311 127.53.1.1 127.53.2.1 127.0.0.1; do
    timeout 15 nslookup -type=A example.org "$dns" |
      awk '\''/^Name:/ {seen=1} seen && /^Address/ {ok=1} END {exit !ok}'\''
    printf "DNS_READY %s\n" "$dns"
  done
  test ! -e /etc/init.d/dnscrypt-proxy_quad9
  test "$(uci get network.lan.ipaddr)" = "$1"
  ip -4 route show default | grep -F "via 192.168.200.1 dev eth1"
' setup-test "$setup_lan_before"; then
  report "FAIL: core listeners or unchanged LAN/WAN"
  exit 1
fi
report "PASS: Ali DoH, Ali/Cisco DNSCrypt and router DNS; LAN/WAN retained"
if ! docker exec "$client" python -c '
import socket
import urllib.request

assert socket.getaddrinfo("example.org", 443, socket.AF_INET)
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open("https://downloads.openwrt.org/", timeout=20) as response:
    assert response.status == 200
'; then
  report "FAIL: LAN client DNS or HTTPS after setup"
  exit 1
fi
report "PASS: LAN client DNS and HTTPS after setup"
report "PASS: setup container DNS core"
