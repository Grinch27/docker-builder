#!/usr/bin/env bash
# Requirements: independent 180-second startup tests, then ordinary/enhanced connectivity.
# Unknown: auto-connect and release CLI runtime behavior; actual Runner result is required.
# Risks: no raw auth/config/trace logs; only test containers are removed.
set -euo pipefail
export LC_ALL=C

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
COMPOSE_FILE="$ROOT/tests/integration/warp-adguard/simple-compose.yml"
WARP=warp-adguard-simple-warp
ADGUARD=warp-adguard-simple-adguard
TRACE_HOST=connectivity.cloudflareclient.com
TRACE_URL="https://$TRACE_HOST/cdn-cgi/trace"

compose() {
  docker compose --project-name warp-adguard-simple-test --file "$COMPOSE_FILE" "$@"
}

running() {
  local state
  state="$(docker inspect --format '{{.State.Running}} {{.State.ExitCode}}' "$1")"
  printf '%s running/exit: %s\n' "$1" "$state"
  [[ "$state" == 'true 0' ]]
}

login_result() {
  docker logs "$ADGUARD" 2>&1 |
    grep -E '^AdGuard CLI login (succeeded\.|failed \(exit [0-9]+\)\.)$' || true
}

warp_connected() {
  timeout 15s docker exec "$WARP" warp-cli --accept-tos status 2>/dev/null |
    tr -d '\r' | grep -x 'Status update: Connected' >/dev/null
}

adguard_connected() {
  timeout 15s docker exec "$ADGUARD" adguardvpn-cli status 2>/dev/null |
    tr -d '\r' | grep -x 'AdGuard Connected' >/dev/null
}

warp_https() {
  local pid ip
  pid="$(docker inspect --format '{{.State.Pid}}' "$WARP")"
  ip="$(getent ahostsv4 "$TRACE_HOST" | awk 'NR == 1 {print $1}')"
  [[ -n "$ip" ]]
  sudo nsenter --target "$pid" --net -- curl -q --fail --silent --show-error \
    --noproxy '*' --resolve "$TRACE_HOST:443:$ip" --connect-timeout 5 \
    --max-time 20 "$TRACE_URL" | grep -E '^warp=(on|plus)$'
}

adguard_https() {
  local pid result
  pid="$(docker inspect --format '{{.State.Pid}}' "$ADGUARD")"
  result="$(sudo nsenter --target "$pid" --net -- curl -q --fail --silent --show-error \
    --proxy socks5h://127.0.0.1:14664 --noproxy '' --connect-timeout 5 \
    --max-time 20 --output /dev/null --write-out '%{http_code} %{ssl_verify_result}' \
    "$TRACE_URL")"
  [[ "$result" == '200 0' ]]
  printf '%s\n' 'AdGuard SOCKS HTTPS: HTTP 200, TLS verified'
}

case ${1:-} in
  warp-standalone)
    compose up -d --no-deps warp
    sleep 180
    running "$WARP"
    warp_connected
    warp_https
    docker rm -fv "$WARP"
    ;;
  adguard-standalone)
    ADGUARD_NETWORK_MODE=bridge WARP_ENABLED=0 compose up -d --no-deps adguard
    sleep 180
    login_result
    running "$ADGUARD"
    # Keep this fresh instance for the next ordinary-network step.
    ;;
  without-warp)
    adguard_connected
    adguard_https
    adguard_connected
    docker rm -fv "$ADGUARD"
    ;;
  with-warp)
    compose up -d --no-deps warp
    sleep 180
    running "$WARP"
    warp_connected
    warp_https
    ADGUARD_NETWORK_MODE="container:$WARP" WARP_ENABLED=1 compose up -d --no-deps adguard
    sleep 180
    login_result
    running "$ADGUARD"
    adguard_connected
    timeout 15s docker exec "$ADGUARD" adguardvpn-cli config show 2>/dev/null |
      grep -Ei '^[[:space:]]*outbound interface override:[[:space:]]*CloudflareWARP[[:space:]]*$' >/dev/null
    adguard_https
    adguard_connected
    warp_connected
    ;;
  cleanup)
    # Remove the namespace consumer before its owner, including anonymous volumes.
    for container in "$ADGUARD" "$WARP"; do
      if [[ "$(docker ps -a --filter "name=^/${container}$" --format '{{.Names}}')" == "$container" ]]; then
        docker rm -fv "$container"
      fi
    done
    compose down --timeout 3 --remove-orphans --volumes
    ;;
  *)
    exit 2
    ;;
esac
