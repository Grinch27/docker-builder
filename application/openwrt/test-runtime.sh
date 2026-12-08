#!/usr/bin/env bash
# Requirements: validate native init, LAN/WAN forwarding and online APK installation.
# Unknowns: upstream DNS and rolling snapshot repository availability.
# Optimization: reuse the accepted dual-bridge topology and one peer image.
# Risks/verification: LAN remains isolated; test-only WAN egress; no private configuration.
set -euo pipefail

container=openwrt-runtime-test
network=openwrt-runtime-test
lan=openwrt-test-lan
wan=openwrt-test-wan
client=openwrt-test-client
server=openwrt-test-server
peer=python:3-alpine
image=local/openwrt:test
summary_dir="${RUNNER_TEMP:-/tmp}/openwrt-results"
mkdir -p "$summary_dir"
summary="$summary_dir/summary.txt"
: > "$summary"

report() {
  printf '%s\n' "$*" | tee -a "$summary"
}

cleanup() {
  docker rm -f "$container" "$client" "$server" >/dev/null 2>&1 || true
  docker network rm "$network" "$lan" "$wan" >/dev/null 2>&1 || true
}
trap cleanup EXIT

report "Runner kernel: $(uname -r)"
docker network create --driver bridge "$network" >/dev/null

start_openwrt() {
  local profile="$1"
  shift
  echo "::group::Boot profile: $profile"
  if docker run --detach --name "$container" "$@" "$image"; then
    for ((attempt = 0; attempt < 30; attempt++)); do
      if [[ "$(docker inspect -f '{{.State.Running}}' "$container")" != true ]]; then
        break
      fi
      if docker exec "$container" /bin/sh -ec '
        test "$(cat /proc/1/comm)" = procd
        ubus call system board >/dev/null
        ubus call service list >/dev/null
        ubus call network.interface dump >/dev/null
      ' >/dev/null 2>&1; then
        report "PASS: procd PID 1, ubus, service and netifd API ($profile)"
        echo "::endgroup::"
        return 0
      fi
      sleep 2
    done
  fi
  docker logs --tail 100 "$container" || true
  docker rm -f "$container" >/dev/null 2>&1 || true
  echo "::endgroup::"
  echo "::warning::Boot profile $profile did not reach readiness"
  return 1
}

profile=net-admin-no-ujail
if ! start_openwrt "$profile" --network "$network" --cap-add NET_ADMIN; then
  report "FAIL: NET_ADMIN startup readiness"
  exit 1
fi

echo "Startup profile: $profile"
docker inspect --format 'AppArmor={{.AppArmorProfile}} SecurityOpt={{json .HostConfig.SecurityOpt}} CapAdd={{json .HostConfig.CapAdd}}' "$container" | tee -a "$summary"
docker exec "$container" /bin/sh -ec '
  cat /etc/openwrt_release
  echo "Container kernel: $(uname -r)"
  ip addr
  ip route
'

failed=0
check() {
  local name="$1"
  shift
  if docker exec "$container" /bin/sh -ec "$@"; then
    report "PASS: $name"
  else
    report "FAIL: $name"
    echo "::error::FAIL: $name"
    failed=1
  fi
}

# Give asynchronous services time to finish starting without masking failure.
for ((attempt = 0; attempt < 20; attempt++)); do
  if docker exec "$container" /bin/sh -ec '
    nslookup localhost 127.0.0.1 >/dev/null 2>&1
    pidof rpcd >/dev/null
    pidof nginx >/dev/null
  ' >/dev/null 2>&1; then
    break
  fi
  sleep 2
done

check 'ujail absent' 'if apk info -e procd-ujail; then exit 1; fi; test ! -e /sbin/ujail'
check 'core packages retained' 'for pkg in procd ubus ubusd uci netifd dnsmasq-full firewall4 rpcd luci-base; do apk info -e "$pkg" || exit 1; done'
check UCI 'uci -q get network.lan.proto'
check netifd 'pidof netifd >/dev/null; test "$(ubus call network.interface.lan status | jsonfilter -e "@.up")" = true; ip -4 addr show dev br-lan'
check dnsmasq 'pidof dnsmasq; nslookup localhost 127.0.0.1'
check APK 'apk --version; apk info >/dev/null'
# LuCI deliberately returns HTTP 403 with a login-required header before authentication.
check LuCI 'pidof rpcd; pidof nginx
  lan_ip=$(ubus call network.interface.lan status | jsonfilter -e "@[\"ipv4-address\"][0].address")
  test -n "$lan_ip"
  status=$(curl --noproxy "*" --interface "$lan_ip" -ksSL --max-time 15 -D /tmp/luci-test.headers -o /tmp/luci-test.html -w "%{http_code}" "https://$lan_ip/cgi-bin/luci/")
  echo "LuCI LAN address: $lan_ip; HTTP $status"
  test -s /tmp/luci-test.html
  grep -qi "name=\"luci_username\"" /tmp/luci-test.html
  grep -qi "name=\"luci_password\"" /tmp/luci-test.html
  case "$status" in
    200) ;;
    403) grep -qi "^X-LuCI-Login-Required: yes" /tmp/luci-test.headers ;;
    *) exit 1 ;;
  esac'
if ((failed)); then
  docker exec "$container" /bin/sh -c 'logread -e dnsmasq; logread -e nginx; ss -lntup 2>/dev/null || netstat -lntup; grep -E "^[[:space:]]*(allow|deny|listen|server_name|include|location)[[:space:]]" /etc/nginx/uci.conf /etc/nginx/restrict_locally /etc/nginx/conf.d/luci.locations 2>/dev/null || true; logread -e ujail; logread -e uwsgi; ls -l /var/run/luci-webui.socket' || true
fi
docker logs --tail 100 "$container"
((failed == 0)) || exit "$failed"
report "PASS: native basic runtime"

# All addresses and UCI changes are local to this disposable test.
docker rm -f "$container" >/dev/null
docker network rm "$network" >/dev/null
docker network create --driver bridge --internal --subnet 192.168.1.0/24 \
  --gateway 192.168.1.254 --ip-range 192.168.1.0/26 "$lan" >/dev/null
docker network create --driver bridge --subnet 192.168.200.0/24 \
  --gateway 192.168.200.1 "$wan" >/dev/null
docker pull "$peer"
report "START: LAN/WAN integration"
if ! start_openwrt lan-wan --cap-add NET_ADMIN --sysctl net.ipv4.ip_forward=1 \
  --network "name=$lan,ip=192.168.1.1,driver-opt=com.docker.network.endpoint.ifname=eth0" \
  --network "name=$wan,ip=192.168.200.2,driver-opt=com.docker.network.endpoint.ifname=eth1"; then
  report "FAIL: LAN/WAN startup"
  exit 1
fi
docker exec "$container" /bin/sh -ec '
  ip link show eth0
  ip link show eth1
  uci set network.wan=interface
  uci set network.wan.device=eth1
  uci set network.wan.proto=static
  uci set network.wan.ipaddr=192.168.200.2
  uci set network.wan.netmask=255.255.255.0
  uci -q delete network.wan.gateway || true
  uci set dhcp.lan.ignore=0
  uci set dhcp.lan.start=100
  uci set dhcp.lan.limit=50
  uci add_list dhcp.@dnsmasq[0].address=/wan-test.example.test/192.168.200.3
  uci commit network
  uci commit dhcp
  /etc/init.d/network reload
  /etc/init.d/dnsmasq restart
'
ready=0
for ((attempt = 0; attempt < 30; attempt++)); do
  if docker exec "$container" /bin/sh -ec '
    test "$(ubus call network.interface.wan status | jsonfilter -e "@.up")" = true
    ip -4 addr show dev eth1 | grep -F "192.168.200.2/24"
    ip -4 addr show dev br-lan | grep -F "192.168.1.1/24"
    test "$(cat /proc/sys/net/ipv4/ip_forward)" = 1
    nslookup wan-test.example.test 127.0.0.1 | grep -F "192.168.200.3"
  '; then
    ready=1
    break
  fi
  sleep 2
done
if ((ready == 0)); then
  report "FAIL: LAN/WAN readiness"
  docker exec "$container" /bin/sh -c 'ip addr; ip route; logread -e netifd; logread -e dnsmasq' || true
  exit 1
fi
report "PASS: LAN/WAN interfaces and forwarding"
if ! docker exec "$container" /bin/sh -ec 'fw4 reload; nft list table inet fw4 >/dev/null'; then
  report "FAIL: firewall4 reload"
  exit 1
fi
report "PASS: firewall4 ruleset"

docker run --detach --name "$server" --network "$wan" --ip 192.168.200.3 \
  "$peer" python -u -c '
from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = self.client_address[0].encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
'
docker run --detach --name "$client" --network "$lan" --ip 192.168.1.10 \
  --cap-add NET_ADMIN "$peer" sleep infinity
# Remove the Docker-assigned address and require an actual OpenWrt DHCP lease.
docker exec -i "$client" /bin/sh -ec 'cat > /tmp/ci-dhcp.sh; chmod +x /tmp/ci-dhcp.sh' <<'DHCP_SCRIPT'
#!/bin/sh
set -eu
case "$1" in
  bound|renew)
    case "$ip" in
      192.168.1.1[0-4][0-9]) ;;
      *) exit 1 ;;
    esac
    test "$subnet" = 255.255.255.0
    test "${router%% *}" = 192.168.1.1
    test "${dns%% *}" = 192.168.1.1
    ip -4 addr flush dev "$interface"
    ip addr add "$ip/24" dev "$interface"
    ip route replace default via "${router%% *}" dev "$interface"
    printf '%s\n' "$ip" > /tmp/ci-lease
    ;;
esac
DHCP_SCRIPT
if ! docker exec "$client" /bin/sh -ec '
  ip -4 addr flush dev eth0
  udhcpc -n -q -t 5 -T 2 -i eth0 -s /tmp/ci-dhcp.sh
  lease=$(cat /tmp/ci-lease)
  ip -4 addr show dev eth0 | grep -F "$lease/24"
  ip route get 192.168.200.3 | grep -F "via 192.168.1.1"
'; then
  report "FAIL: DHCP lease or gateway"
  docker exec "$container" /bin/sh -c 'logread -e dnsmasq; cat /tmp/dhcp.leases' || true
  exit 1
fi
report "PASS: OpenWrt DHCP lease and gateway"
if ! docker exec "$client" /bin/sh -ec 'nslookup wan-test.example.test 192.168.1.1 | grep -F "192.168.200.3"'; then
  report "FAIL: LAN DNS"
  exit 1
fi
report "PASS: LAN DNS"
check_nat() {
  local source_ip
  source_ip=$(docker exec "$client" python -c '
import urllib.request
with urllib.request.urlopen("http://192.168.200.3:8080/", timeout=5) as response:
    print(response.read().decode())
') || return 1
  if [[ "$source_ip" != 192.168.200.2 ]]; then
    report "FAIL: WAN source $source_ip, expected 192.168.200.2"
    return 1
  fi
  report "PASS: routed HTTP and NAT source $source_ip"
}
check_nat || { report "FAIL: LAN to WAN NAT"; exit 1; }
# Prove firewall control with a temporary reject rule on the synthetic endpoint.
docker exec "$container" /bin/sh -ec '
  uci set firewall.ci_block=rule
  uci set firewall.ci_block.name=CI-block-WAN-test
  uci set firewall.ci_block.src=lan
  uci set firewall.ci_block.dest=wan
  uci set firewall.ci_block.dest_ip=192.168.200.3
  uci set firewall.ci_block.proto=tcp
  uci set firewall.ci_block.dest_port=8080
  uci set firewall.ci_block.target=REJECT
  uci commit firewall
  fw4 reload
'
if ! docker exec "$client" python -c '
import socket
try:
    with socket.create_connection(("192.168.200.3", 8080), timeout=3):
        raise SystemExit("FAIL: connection unexpectedly allowed")
except OSError:
    pass
'; then
  report "FAIL: firewall4 reject rule"
  exit 1
fi
report "PASS: firewall4 rejects new connection"
docker exec "$container" /bin/sh -ec 'uci delete firewall.ci_block; uci commit firewall; fw4 reload'
check_nat || { report "FAIL: forwarding after rule removal"; exit 1; }
report "PASS: firewall4 rule removal restores forwarding"
report "PASS: LAN/WAN integration"

# Extend only the disposable WAN configuration; LAN has no Docker egress.
report "START: WAN internet and APK integration"
if ! docker exec "$container" /bin/sh -ec '
  uci set network.wan.gateway=192.168.200.1
  uci set network.wan.peerdns=0
  uci -q delete network.wan.dns || true
  uci add_list network.wan.dns=1.1.1.1
  uci add_list network.wan.dns=8.8.8.8
  uci commit network
  /etc/init.d/network reload
'; then
  report "FAIL: WAN gateway configuration"
  exit 1
fi
ready=0
for ((attempt = 0; attempt < 20; attempt++)); do
  if docker exec "$container" /bin/sh -ec '
    test "$(ubus call network.interface.wan status | jsonfilter -e "@.up")" = true
    ip -4 route show default | grep -F "via 192.168.200.1 dev eth1"
  '; then
    ready=1
    break
  fi
  sleep 2
done
if ((ready == 0)); then
  report "FAIL: WAN default route"
  docker exec "$container" /bin/sh -c 'ip route; logread -e netifd' || true
  exit 1
fi
report "PASS: WAN default route through Docker bridge gateway"
# Preserve the image's resolver policy, including any existing DNS proxy.
ready=0
for ((attempt = 0; attempt < 5; attempt++)); do
  if docker exec "$container" /bin/sh -ec 'nslookup downloads.openwrt.org 127.0.0.1'; then
    ready=1
    break
  fi
  sleep 2
done
if ((ready == 0)); then
  report "FAIL: upstream DNS"
  docker exec "$container" /bin/sh -c 'cat /tmp/resolv.conf.d/resolv.conf.auto; logread -e dnsmasq; logread -e https-dns-proxy' || true
  exit 1
fi
report "PASS: router upstream DNS"
if ! docker exec "$container" /bin/sh -ec '
  curl -4 --noproxy "*" --connect-timeout 10 --max-time 30 -fsSL \
    -o /dev/null -w "HTTPS status: %{http_code}\\n" https://downloads.openwrt.org/
'; then
  report "FAIL: router WAN HTTPS"
  exit 1
fi
report "PASS: router WAN HTTPS"
if ! docker exec "$client" /bin/sh -ec '
  nslookup downloads.openwrt.org 192.168.1.1
  printf "nameserver 192.168.1.1\\n" > /etc/resolv.conf
'; then
  report "FAIL: LAN upstream DNS"
  exit 1
fi
report "PASS: LAN upstream DNS via OpenWrt"
if ! docker exec "$client" python -c '
import urllib.request

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open("https://downloads.openwrt.org/", timeout=20) as response:
    print("LAN HTTPS status:", response.status)
    assert response.status == 200
'; then
  report "FAIL: LAN internet via OpenWrt"
  exit 1
fi
report "PASS: LAN internet via OpenWrt"
# Exercise the configured signed repositories and install one small new package.
if ! docker exec "$container" /bin/sh -ec '
  if apk info -e tree; then
    echo "tree already installed; cannot establish a new installation"
    exit 1
  fi
  apk update
  apk add tree
  apk info -e tree
  tree --version
'; then
  report "FAIL: online APK update or installation"
  exit 1
fi
report "PASS: online APK update and tree installation"
report "PASS: WAN internet and APK integration"

# Reuse the live test containers before EXIT cleanup.
source application/openwrt/setup-container-ci.sh
