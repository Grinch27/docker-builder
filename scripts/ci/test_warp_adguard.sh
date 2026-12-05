#!/usr/bin/env bash
# Requirements: build/test only cloudflare-warp and adguardvpn-cli on linux/amd64.
# Unknowns: GitHub-hosted TUN support and upstream AdGuard login compatibility require a real run.
# Optimization: use the Runner's curl through nsenter; no curl, DNS, 3proxy or watchdog container.
# Risks/verification: follow normal container logs; exclude raw authentication, credentials and trace/config output.
set -euo pipefail
export LC_ALL=C
export WARP_ENABLED="${WARP_ENABLED:-0}"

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
log_pids=()

compose() {
    docker compose --project-name "$PROJECT" --file "$COMPOSE_FILE" "$@"
}

start_logs() {
    python3 -u - "$PROJECT" "$COMPOSE_FILE" "$1" <<'PY' &
import os
import re
import signal
import subprocess
import sys

project, compose_file, service = sys.argv[1:]
values = tuple(value for name, value in os.environ.items()
               if name.startswith(("APP_WARP_CLI_", "APP_ADGUARDVPN_CLI_")) and value)
sensitive = re.compile(r"auth|token|password|passwd|secret|credential|cookie|private.?key|session.?id",
                       re.IGNORECASE)
with subprocess.Popen(
    ["docker", "compose", "--project-name", project, "--file", compose_file,
     "logs", "--follow", "--no-color", "--timestamps", service],
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    text=True, encoding="utf-8", errors="replace",
) as process:
    def stop(_signum, _frame):
        if process.poll() is None:
            process.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        for line in process.stdout:
            line = line.rstrip("\r\n")
            if sensitive.search(line) or any(value in line for value in values):
                line = "[authentication-related line omitted]"
            line = "".join(c if c.isprintable() or c == "\t" else " " for c in line)
            print(f"[{service}] {line.replace('::', ': :')}", flush=True)
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
PY
    log_pids+=("$!")
}

require_running() {
    local service=$1 id=$2 state
    state="$(timeout --foreground --kill-after=1s 5s docker inspect --format '{{.State.Status}} {{.State.ExitCode}}' "$id" 2>/dev/null)" ||
        fail "$service container state query failed."
    [[ "$state" == running\ * ]] && return 0
    if [[ "$state" =~ ^(created|restarting|removing|paused|exited|dead)\ ([0-9]+)$ ]]; then
        fail "$service container is ${BASH_REMATCH[1]} (exit ${BASH_REMATCH[2]})."
    fi
    fail "$service container is not running."
}

compose_query() {
    timeout --foreground --kill-after=1s 5s docker compose --project-name "$PROJECT" --file "$COMPOSE_FILE" exec -T "$@"
}

warp_connected() {
    local status
    status="$(compose_query warp warp-cli --accept-tos status 2>/dev/null |
        tr -d '\r' | sed -n 's/^Status update: //p' | tail -n 1)" || return 1
    [[ "$status" == Connected ]]
}

adguard_connected() {
    local status
    status="$(compose_query adguard adguardvpn-cli status 2>/dev/null)" || return 1
    printf '%s\n' "$status" | tr -d '\r' | grep -x 'AdGuard Connected' >/dev/null
}

write_summary() {
    python3 - "$SUMMARY" "$result" "$stage" "$warp_version" "$adguard_version" \
        "$warp_direct" "$adguard_status" "$bound_if" "$http_code" "$tls_result" "$elapsed" <<'PY'
import json
import os
import sys
from pathlib import Path

(path, result, stage, warp_version, adguard_version, warp_direct,
 adguard_status, bound_if, http_code, tls_result, elapsed) = sys.argv[1:]
record = {
    "result": result,
    "stage": stage,
    "platform": "linux/amd64",
    "warp_enabled": os.environ["WARP_ENABLED"] == "1",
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
    if ! timeout --kill-after=1s 8s docker compose --project-name "$PROJECT" --file "$COMPOSE_FILE" \
        down --timeout 3 --remove-orphans --volumes; then
        printf '%s\n' '::warning::Integration container cleanup failed.' >&2
        if [[ "$rc" -eq 0 ]]; then
            stage=cleanup
            rc=1
        fi
    fi
    local pid
    for pid in "${log_pids[@]}"; do
        kill "$pid" 2>/dev/null || true
        wait "$pid" || true
    done
    if [[ "$rc" -eq 0 ]]; then result=PASS; else result=FAIL; fi
    if write_summary; then
        printf '%s\n' 'Sanitized result written to RUNNER_TEMP/warp-adguard-results/summary.json'
    elif [[ "$rc" -eq 0 ]]; then
        rc=1
    fi
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 124' TERM INT

fail() {
    printf '::error::%s\n' "$1" >&2
    exit 1
}

stage=runner-capabilities
printf 'Stage: %s\n' "$stage"
for tool in docker curl nsenter getent python3 sudo; do
    command -v "$tool" >/dev/null || fail "Required Runner tool is unavailable: $tool"
done
docker info >/dev/null || fail 'Docker Engine is unavailable.'
docker compose version >/dev/null
[[ -c /dev/net/tun ]] || fail 'GitHub Runner does not expose /dev/net/tun.'

[[ "$WARP_ENABLED" == 0 || "$WARP_ENABLED" == 1 ]] || fail 'WARP_ENABLED must be 0 or 1.'
printf 'WARP enhancement enabled: %s\n' "$WARP_ENABLED"

stage=compose-validation
printf 'Stage: %s\n' "$stage"
[[ -n "${APP_WARP_CLI_ORGANIZATION:-}" ]] || fail 'Required GitHub secret is missing: APP_WARP_CLI_ORGANIZATION.'
[[ -n "${APP_WARP_CLI_CLIENT_ID:-}" ]] || fail 'Required GitHub secret is missing: APP_WARP_CLI_CLIENT_ID.'
[[ -n "${APP_WARP_CLI_CLIENT_SECRET:-}" ]] || fail 'Required GitHub secret is missing: APP_WARP_CLI_CLIENT_SECRET.'
[[ -n "${APP_ADGUARDVPN_CLI_USERNAME:-}" ]] || fail 'Required GitHub secret is missing: APP_ADGUARDVPN_CLI_USERNAME.'
[[ -n "${APP_ADGUARDVPN_CLI_PASSWORD:-}" ]] || fail 'Required GitHub secret is missing: APP_ADGUARDVPN_CLI_PASSWORD.'
compose config --quiet

stage=warp-start
printf 'Stage: %s\n' "$stage"
compose up -d warp
start_logs warp
warp_id="$(compose ps -a -q warp)"
[[ -n "$warp_id" ]] || fail 'WARP container was not created.'
require_running warp "$warp_id"
warp_pid="$(docker inspect --format '{{.State.Pid}}' "$warp_id")"
[[ "$warp_pid" =~ ^[1-9][0-9]*$ ]] || fail 'WARP container PID is unavailable.'

trace_host=connectivity.cloudflareclient.com
trace_url="https://$trace_host/cdn-cgi/trace"

if [[ "$WARP_ENABLED" == 1 ]]; then
    stage=warp-registration
    printf 'Stage: %s\n' "$stage"
    registered=false
    for _ in $(seq 1 90); do
        require_running warp "$warp_id"
        if compose_query warp warp-cli --accept-tos registration show 2>/dev/null |
            tr -d '\r' | grep -Eq '^Device ID: [[:alnum:]][[:alnum:]-]*$'; then
            registered=true
            break
        fi
        sleep 1
    done
    [[ "$registered" == true ]] || fail 'WARP service-token registration did not complete.'

    stage=warp-connect
    printf 'Stage: %s\n' "$stage"
    compose exec -T warp warp-cli --accept-tos connect >/dev/null 2>&1 ||
        fail 'warp-cli connect returned a failure.'
    warp_state=unknown
    for _ in $(seq 1 90); do
        require_running warp "$warp_id"
        if warp_connected; then
            warp_state=Connected
            break
        fi
        sleep 1
    done
    [[ "$warp_state" == Connected ]] || fail 'warp-cli did not reach Connected.'
    compose exec -T warp ip link show CloudflareWARP >/dev/null 2>&1 ||
        fail 'CloudflareWARP interface is missing.'
    warp_version="$(compose exec -T warp warp-cli --version 2>/dev/null | awk 'NR == 1 {print $NF}')"
    [[ -n "$warp_version" ]] || fail 'Could not read warp-cli version.'

    stage=warp-data-plane
    printf 'Stage: %s\n' "$stage"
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
else
    warp_direct=disabled
    printf '%s\n' 'WARP tunnel disabled; using the shared ordinary network namespace.'
fi

stage=adguard-start
printf 'Stage: %s\n' "$stage"
compose up -d adguard
start_logs adguard
adguard_id="$(compose ps -a -q adguard)"
[[ -n "$adguard_id" ]] || fail 'AdGuard container was not created.'
adguard_state=unknown
for _ in $(seq 1 180); do
    require_running warp "$warp_id"
    require_running adguard "$adguard_id"
    if adguard_connected; then
        adguard_state=Connected
        break
    fi
    sleep 1
done
[[ "$adguard_state" == Connected ]] || fail 'adguardvpn-cli did not reach Connected.'
adguard_status=Connected
adguard_version="$(compose exec -T adguard adguardvpn-cli --version 2>/dev/null | awk 'NR == 1 {print $NF}')"
[[ -n "$adguard_version" ]] || fail 'Could not read adguardvpn-cli version.'

if [[ "$WARP_ENABLED" == 1 ]]; then
    stage=adguard-binding
    printf 'Stage: %s\n' "$stage"
    bound_if="$(compose exec -T adguard adguardvpn-cli config show 2>/dev/null |
        awk -F: 'tolower($1) ~ /outbound interface override/ {
            sub(/^[[:space:]]+/, "", $2)
            sub(/[[:space:]]+$/, "", $2)
            print $2
            exit
        }')"
    [[ "$bound_if" == CloudflareWARP ]] || fail 'AdGuard outbound interface is not CloudflareWARP.'
else
    bound_if=disabled
    printf '%s\n' 'AdGuard uses ordinary container networking without WARP interface binding.'
fi
compose exec -T adguard /bin/sh -ec \
    "grep -q '0100007F:3948 .* 0A' /proc/net/tcp" ||
    fail 'AdGuard SOCKS listener 127.0.0.1:14664 is not listening.'

stage=adguard-data-plane
printf 'Stage: %s\n' "$stage"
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

if [[ "$WARP_ENABLED" == 1 ]]; then
    warp_connected || fail 'WARP left Connected or status query failed during AdGuard validation.'
else
    require_running warp "$warp_id"
fi
adguard_connected || fail 'AdGuard VPN left Connected or status query failed during SOCKS validation.'

stage=complete
printf 'Stage: %s\n' "$stage"
printf 'WARP=%s AdGuard=%s WARP-direct=%s AdGuard-SOCKS-HTTP=%s TLS=%s elapsed=%ss\n' \
    "$warp_version" "$adguard_version" "$warp_direct" "$http_code" "$tls_result" "$elapsed"
