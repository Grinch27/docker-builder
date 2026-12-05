#!/usr/bin/env bash
# Requirements: start the actual image with its default /sbin/init and test services.
# Unknowns: minimum capabilities, netifd interface ownership, nginx readiness.
# Optimization: test NET_ADMIN alone after default-permission boot succeeded but network setup failed.
# Risks/verification: isolated Docker bridge; no host network/devices/socket.
set -euo pipefail

container=openwrt-runtime-test
network=openwrt-runtime-test
image=local/openwrt:test

cleanup() {
  docker rm -f "$container" >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker network create --driver bridge "$network" >/dev/null
echo "Runner kernel: $(uname -r)"

start_openwrt() {
  local profile="$1"
  shift
  echo "::group::Boot profile: $profile"
  if docker run --detach --name "$container" --network "$network" \
    "$@" "$image"; then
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
        echo "PASS: procd PID 1, ubus, service and netifd API ($profile)"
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

profile=net-admin
if ! start_openwrt "$profile" --cap-add NET_ADMIN; then
  echo "::error::NET_ADMIN startup did not reach OpenWrt readiness"
  exit 1
fi

echo "Startup profile: $profile"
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
    echo "PASS: $name"
  else
    echo "::error::FAIL: $name"
    failed=1
  fi
}

# Give asynchronous services time to finish starting without masking failure.
for ((attempt = 0; attempt < 20; attempt++)); do
  if docker exec "$container" /bin/sh -ec '
    pidof dnsmasq >/dev/null
    pidof rpcd >/dev/null
    pidof nginx >/dev/null
  ' >/dev/null 2>&1; then
    break
  fi
  sleep 2
done

check UCI 'uci -q get network.lan.proto'
check netifd 'pidof netifd >/dev/null; ubus call network.interface dump >/dev/null'
check dnsmasq 'pidof dnsmasq; nslookup localhost 127.0.0.1'
check APK 'apk --version; apk info >/dev/null'
check LuCI 'pidof rpcd; pidof nginx; curl -kfsSL --max-time 15 https://127.0.0.1/cgi-bin/luci/ -o /tmp/luci-test.html; test -s /tmp/luci-test.html; grep -qi luci /tmp/luci-test.html'
if ((failed)); then
  docker exec "$container" /bin/sh -c "ip addr; ip route; ubus call network.interface dump; ubus call service list '{\"name\":\"dnsmasq\"}'; logread -e dnsmasq; logread -e netifd; logread -e nginx; ls -l /etc/nginx/conf.d /var/run/*luci*; curl -ksSL --max-time 10 -o /dev/null -w 'LuCI HTTPS status: %{http_code}\\n' https://127.0.0.1/cgi-bin/luci/" || true
fi
docker logs --tail 100 "$container"
exit "$failed"
