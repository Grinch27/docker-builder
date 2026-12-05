#!/usr/bin/env bash
# Requirements: one 60-second standalone observation immediately after each build; retain 180-second combined observations.
# Reuse status and connectivity reporting for standalone and combined tests; ordinary tests reuse the AdGuard instance.
# Unknown: auto-connect and release CLI runtime behavior; actual Runner result is required.
# Authentication is separate from the observation window; follow-up: compare actual startup latency.
# Risks: no raw auth/config/trace logs; only test containers are removed.
set -euo pipefail
export LC_ALL=C

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
COMPOSE_FILE="$ROOT/tests/integration/warp-adguard/simple-compose.yml"
AUTH_SCRIPT="$ROOT/tests/integration/warp-adguard/adguard_device_auth.py"
AUTH_PYTHON="${ADGUARD_AUTH_PYTHON:-python3}"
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

wait_container_alive() {
  local container="$1" duration="$2" elapsed=0 state
  while (( elapsed < duration )); do
    state="$(docker inspect --format '{{.State.Running}} {{.State.ExitCode}}' "$container" 2>/dev/null || true)"
    if [[ "$state" != 'true 0' ]]; then
      printf '%s stopped before %ss: %s\n' "$container" "$duration" "${state:-not-found}" >&2
      return 1
    fi
    sleep 5
    elapsed=$((elapsed + 5))
  done
}

login_result() {
  local logs
  logs="$(docker logs "$ADGUARD" 2>&1 || true)"
  printf '%s\n' "$logs" |
    grep -E '^AdGuard CLI (session reused\.|browser login started\.|login succeeded\.|login failed \(exit [0-9]+, category=[a-z-]+\)\.)$' || true
}

wait_for_adguard_auth_url() {
  local attempt logs url state
  for ((attempt=0; attempt<30; attempt++)); do
    logs="$(docker logs "$ADGUARD" 2>&1 || true)"
    if [[ "$logs" == *"AdGuard CLI session reused."* || "$logs" == *"AdGuard CLI login succeeded."* ]]; then
      return 0
    fi
    if [[ "$logs" == *"AdGuard CLI login failed"* ]]; then
      return 1
    fi
    url="$(docker exec "$ADGUARD" sh -c 'grep -oE "https://auth\.adguard\.io/device_code\?user_code=[A-Za-z0-9-]+" /run/adguard-login.log 2>/dev/null | head -n 1' 2>/dev/null || true)"
    if [[ -n "$url" ]]; then
      printf '%s\n' "$url"
      return 0
    fi
    state="$(docker inspect --format '{{.State.Running}}' "$ADGUARD" 2>/dev/null || true)"
    [[ "$state" == 'true' ]] || return 1
    sleep 2
  done
  return 1
}

wait_for_adguard_login() {
  local attempt logs state
  for ((attempt=0; attempt<90; attempt++)); do
    logs="$(docker logs "$ADGUARD" 2>&1 || true)"
    if [[ "$logs" == *"AdGuard CLI session reused."* || "$logs" == *"AdGuard CLI login succeeded."* ]]; then
      return 0
    fi
    if [[ "$logs" == *"AdGuard CLI login failed"* ]]; then
      return 1
    fi
    state="$(docker inspect --format '{{.State.Running}}' "$ADGUARD" 2>/dev/null || true)"
    [[ "$state" == 'true' ]] || return 1
    sleep 2
  done
  return 1
}

authenticate_adguard() {
  local auth_url
  auth_url="$(wait_for_adguard_auth_url)" || {
    login_result
    printf '%s\n' 'AdGuard device-code URL was not available.' >&2
    return 1
  }
  if [[ -n "$auth_url" ]]; then
    printf '%s\n' "$auth_url" | "$AUTH_PYTHON" "$AUTH_SCRIPT"
  fi
  wait_for_adguard_login || {
    login_result
    printf '%s\n' 'AdGuard CLI did not complete device-code login.' >&2
    return 1
  }
  login_result
}

warp_connected() {
  timeout 15s docker exec "$WARP" warp-cli --accept-tos status 2>/dev/null |
    tr -d '\r' | grep -x 'Status update: Connected'
}

adguard_connected() {
  timeout 15s docker exec "$ADGUARD" adguardvpn-cli status 2>/dev/null |
    tr -d '\r' | grep -x 'AdGuard Connected'
}

warp_https() {
  local pid ip
  pid="$(docker inspect --format '{{.State.Pid}}' "$WARP")"
  ip="$(timeout 15s getent ahostsv4 "$TRACE_HOST" | awk 'NR == 1 {print $1}' || true)"
  if [[ -z "$ip" ]]; then
    printf 'Runner DNS lookup failed for %s within 15 seconds\n' "$TRACE_HOST" >&2
    return 1
  fi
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

observe_container() {
  local container="$1" duration="$2"
  printf '%s: observing for %ss\n' "$container" "$duration"
  wait_container_alive "$container" "$duration"
  running "$container"
}

verify_warp() {
  observe_container "$WARP" "$1"
  warp_connected
  warp_https
}

observe_adguard() {
  authenticate_adguard
  observe_container "$ADGUARD" "$1"
}

verify_adguard_network() {
  adguard_connected
  adguard_https
  adguard_connected
}

case ${1:-} in
  warp-standalone)
    compose up -d --no-deps warp
    verify_warp 60
    docker rm -fv "$WARP"
    ;;
  adguard-standalone)
    ADGUARD_NETWORK_MODE=bridge WARP_ENABLED=0 compose up -d --no-deps adguard
    observe_adguard 60
    # Keep this fresh instance for the next ordinary-network step.
    ;;
  without-warp)
    verify_adguard_network
    docker rm -fv "$ADGUARD"
    ;;
  with-warp)
    compose up -d --no-deps warp
    verify_warp 180
    ADGUARD_NETWORK_MODE="container:$WARP" WARP_ENABLED=1 compose up -d --no-deps adguard
    observe_adguard 180
    timeout 15s docker exec "$ADGUARD" adguardvpn-cli config show 2>/dev/null |
      grep -Ei '^[[:space:]]*outbound interface override:[[:space:]]*CloudflareWARP[[:space:]]*$' >/dev/null
    verify_adguard_network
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
