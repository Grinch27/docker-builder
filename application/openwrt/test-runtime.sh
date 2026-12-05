#!/usr/bin/env bash
# Requirements: test the existing rootfs after APK removes procd-ujail in CI only.
# Unknowns: reverse dependencies and dnsmasq operation without its service jail.
# Optimization: keep the published rootfs and Dockerfile unchanged.
# Risks/verification: reduced service-level isolation; retain default Docker security and NET_ADMIN.
set -euo pipefail

container=openwrt-runtime-test
network=openwrt-runtime-test
source_image=local/openwrt:test
image=local/openwrt:no-ujail-test
prepare=openwrt-package-test
summary_dir="${RUNNER_TEMP:-/tmp}/openwrt-results"
mkdir -p "$summary_dir"
summary="$summary_dir/summary.txt"
: > "$summary"

report() {
  printf '%s\n' "$*" | tee -a "$summary"
}

cleanup() {
  docker rm -f "$container" "$prepare" >/dev/null 2>&1 || true
  docker image rm "$image" >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
}
trap cleanup EXIT

report "Runner kernel: $(uname -r)"
echo "::group::Remove procd-ujail in a disposable container"
if docker run --name "$prepare" --network none "$source_image" /bin/sh -ec '
  apk info -e procd-ujail
  apk del procd-ujail
  if apk info -e procd-ujail; then exit 1; fi
  test ! -e /sbin/ujail
  for pkg in procd ubus ubusd uci netifd dnsmasq-full firewall4 rpcd luci-base; do
    apk info -e "$pkg"
  done
  test -x /sbin/init
' ; then
  report "PASS: APK removal of procd-ujail; core packages retained"
else
  report "FAIL: APK removal or core package retention"
  exit 1
fi
# Commit only the temporary container filesystem to a local test image.
# Restore the original CMD, not a wrapper or a replacement init.
docker commit --change 'CMD ["/sbin/init"]' "$prepare" "$image" >/dev/null
docker rm "$prepare" >/dev/null
echo "::endgroup::"
docker network create --driver bridge "$network" >/dev/null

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
if ! start_openwrt "$profile" --cap-add NET_ADMIN; then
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
exit "$failed"
