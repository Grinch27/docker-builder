#!/usr/bin/env bash
# Requirements: build/test only cloudflare-warp and adguardvpn-cli on linux/amd64.
# Unknowns: GitHub-hosted TUN support and upstream AdGuard login compatibility require a real run.
# Optimization: use the Runner's curl through nsenter; no curl, DNS, 3proxy or watchdog container.
# Risks/verification: never print raw trace/config/logs; record only versions and sanitized outcomes.
set -euo pipefail
export LC_ALL=C

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
COMPOSE_FILE="$ROOT/tests/integration/warp-adguard/compose.yml"
PROJECT="warp-adguard-cli-test"
RESULT_DIR="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/warp-adguard-results"
SUMMARY="$RESULT_DIR/summary.json"
mkdir -p "$RESULT_DIR"
chmod 0700 "$RESULT_DIR"
rm -f "$SUMMARY"

stage=preflight
result=FAIL
warp_version=unknown
adguard_version=unknown
warp_direct=not-tested
adguard_status=not-tested
bound_if=not-tested
http_code=000
tls_result=unknown
elapsed=unknown

compose() {
    docker compose --project-name "$PROJECT" --file "$COMPOSE_FILE" "$@"
}

write_summary() {
    python3 - "$SUMMARY" "$result" "$stage" "$warp_version" "$adguard_version" \
        "$warp_direct" "$adguard_status" "$bound_if" "$http_code" "$tls_result" "$elapsed" <<'PY'
import json
import sys
from pathlib import Path

(path, result, stage, warp_version, adguard_version, warp_direct,
 adguard_status, bound_if, http_code, tls_result, elapsed) = sys.argv[1:]
record = {
    "result": result,
    "stage": stage,
    "platform": "linux/amd64",
    "warp_cli_version": warp_version,
    "adguardvpn_cli_version": adguard_version,
    "warp_direct_trace": warp_direct,
    "adguard_status": adguard_status,
    "adguard_outbound_interface": bound_if,
    "adguard_socks_http_status": http_code,
    "tls_verify_result": tls_result,
    "adguard_socks_elapsed_seconds": elapsed,
}
Path(path).write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PY
}

cleanup() {
    rc=$?
    trap - EXIT
    if ! compose down --remove-orphans --volumes >/dev/null 2>&1; then
        printf '%s\n' '::warning::Integration container cleanup failed.' >&2
        if [[ "$rc" -eq 0 ]]; then
            stage=cleanup
            rc=1
        fi
    fi
    if [[ "$rc" -eq 0 ]]; then result=PASS; else result=FAIL; fi
    if write_summary; then
        printf '%s\n' 'Sanitized result written to RUNNER_TEMP/warp-adguard-results/summary.json'
    elif [[ "$rc" -eq 0 ]]; then
        rc=1
    fi
    exit "$rc"
}
trap cleanup EXIT

fail() {
    printf '::error::%s\n' "$1" >&2
    exit 1
}

stage=runner-capabilities
for tool in docker curl nsenter getent python3 sudo; do
    command -v "$tool" >/dev/null || fail "Required Runner tool is unavailable: $tool"
done
docker info >/dev/null || fail 'Docker Engine is unavailable.'
docker compose version >/dev/null
[[ -c /dev/net/tun ]] || fail 'GitHub Runner does not expose /dev/net/tun.'

stage=compose-validation
[[ -n "${APP_WARP_CLI_ORGANIZATION:-}" ]] || fail 'Required GitHub secret is missing: APP_WARP_CLI_ORGANIZATION.'
[[ -n "${APP_WARP_CLI_CLIENT_ID:-}" ]] || fail 'Required GitHub secret is missing: APP_WARP_CLI_CLIENT_ID.'
[[ -n "${APP_WARP_CLI_CLIENT_SECRET:-}" ]] || fail 'Required GitHub secret is missing: APP_WARP_CLI_CLIENT_SECRET.'
[[ -n "${APP_ADGUARDVPN_CLI_USERNAME:-}" ]] || fail 'Required GitHub secret is missing: APP_ADGUARDVPN_CLI_USERNAME.'
[[ -n "${APP_ADGUARDVPN_CLI_PASSWORD:-}" ]] || fail 'Required GitHub secret is missing: APP_ADGUARDVPN_CLI_PASSWORD.'
compose config --quiet

stage=warp-start
compose up -d warp >/dev/null
warp_id="$(compose ps -q warp)"
[[ -n "$warp_id" ]] || fail 'WARP container was not created.'
warp_pid="$(docker inspect --format '{{.State.Pid}}' "$warp_id")"
[[ "$warp_pid" =~ ^[1-9][0-9]*$ ]] || fail 'WARP container PID is unavailable.'

stage=warp-registration
registered=false
for _ in $(seq 1 90); do
    if compose exec -T warp warp-cli --accept-tos registration show 2>/dev/null |
        tr -d '\r' | grep -Eq '^Device ID: [[:alnum:]][[:alnum:]-]*$'; then
        registered=true
        break
    fi
    sleep 1
done
[[ "$registered" == true ]] || fail 'WARP service-token registration did not complete.'

stage=warp-connect
compose exec -T warp warp-cli --accept-tos connect >/dev/null 2>&1 ||
    fail 'warp-cli connect returned a failure.'
warp_state=unknown
for _ in $(seq 1 90); do
    warp_state="$(compose exec -T warp warp-cli --accept-tos status 2>/dev/null |
        tr -d '\r' | sed -n 's/^Status update: //p' | tail -n 1 || true)"
    [[ "$warp_state" == Connected ]] && break
    sleep 1
done
[[ "$warp_state" == Connected ]] || fail 'warp-cli did not reach Connected.'
compose exec -T warp ip link show CloudflareWARP >/dev/null 2>&1 ||
    fail 'CloudflareWARP interface is missing.'
warp_version="$(compose exec -T warp warp-cli --version 2>/dev/null | awk 'NR == 1 {print $NF}')"
[[ -n "$warp_version" ]] || fail 'Could not read warp-cli version.'

stage=warp-data-plane
trace_host=connectivity.cloudflareclient.com
trace_url="https://$trace_host/cdn-cgi/trace"
trace_ip="$(getent ahostsv4 "$trace_host" | awk 'NR == 1 {print $1; exit}')"
[[ -n "$trace_ip" ]] || fail 'Could not resolve the WARP trace endpoint on the Runner.'
direct_trace="$(sudo nsenter --target "$warp_pid" --net -- curl -q \
    --noproxy '*' --resolve "$trace_host:443:$trace_ip" \
    --proto '=https' --connect-timeout 5 --max-time 15 \
    --silent --show-error "$trace_url")" ||
    fail 'WARP direct HTTPS probe failed.'
warp_direct="$(printf '%s\n' "$direct_trace" | awk -F= '$1 == "warp" {print $2; exit}')"
unset direct_trace
[[ "$warp_direct" == on ]] || fail 'WARP direct data plane did not report warp=on.'

stage=adguard-start
compose up -d adguard >/dev/null
adguard_state=unknown
for _ in $(seq 1 180); do
    adguard_output="$(compose exec -T adguard adguardvpn-cli status 2>/dev/null || true)"
    if printf '%s\n' "$adguard_output" | tr -d '\r' | grep -Eq '^AdGuard Connected$'; then
        adguard_state=Connected
        break
    fi
    sleep 1
done
[[ "$adguard_state" == Connected ]] || fail 'adguardvpn-cli did not reach Connected.'
adguard_status=Connected
adguard_version="$(compose exec -T adguard adguardvpn-cli --version 2>/dev/null | awk 'NR == 1 {print $NF}')"
[[ -n "$adguard_version" ]] || fail 'Could not read adguardvpn-cli version.'

stage=adguard-binding
bound_if="$(compose exec -T adguard adguardvpn-cli config show 2>/dev/null |
    awk -F: 'tolower($1) ~ /outbound interface override/ {
        sub(/^[[:space:]]+/, "", $2)
        sub(/[[:space:]]+$/, "", $2)
        print $2
        exit
    }')"
[[ "$bound_if" == CloudflareWARP ]] || fail 'AdGuard outbound interface is not CloudflareWARP.'
compose exec -T adguard /bin/sh -ec \
    "grep -q '0100007F:3948 .* 0A' /proc/net/tcp" ||
    fail 'AdGuard SOCKS listener 127.0.0.1:14664 is not listening.'

stage=adguard-data-plane
probe_output="$(sudo nsenter --target "$warp_pid" --net -- curl -q \
    --proxy socks5h://127.0.0.1:14664 --noproxy '' \
    --proto '=https' --connect-timeout 5 --max-time 20 \
    --silent --show-error --output /dev/null \
    --write-out '%{http_code} %{ssl_verify_result} %{time_total}' \
    "$trace_url")" || fail 'AdGuard SOCKS HTTPS probe failed.'
read -r http_code tls_result elapsed <<< "$probe_output"
unset probe_output
[[ "$http_code" == 200 && "$tls_result" == 0 ]] ||
    fail 'AdGuard SOCKS HTTPS probe did not return HTTP 200 with valid TLS.'

warp_state="$(compose exec -T warp warp-cli --accept-tos status 2>/dev/null |
    tr -d '\r' | sed -n 's/^Status update: //p' | tail -n 1 || true)"
[[ "$warp_state" == Connected ]] || fail 'WARP left Connected during AdGuard validation.'
adguard_output="$(compose exec -T adguard adguardvpn-cli status 2>/dev/null || true)"
printf '%s\n' "$adguard_output" | tr -d '\r' | grep -Eq '^AdGuard Connected$' ||
    fail 'AdGuard VPN left Connected during SOCKS validation.'

stage=complete
printf 'WARP=%s AdGuard=%s WARP-direct=%s AdGuard-SOCKS-HTTP=%s TLS=%s elapsed=%ss\n' \
    "$warp_version" "$adguard_version" "$warp_direct" "$http_code" "$tls_result" "$elapsed"
