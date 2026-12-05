#!/bin/sh
# Reuse stable startup commands with fresh containers and file-mounted secrets.
# Unknown: actual release CLI login and QUIC connectivity on the hosted Runner.
# Risk: login arguments are transient; never trace commands or export raw logs.
set -eu
umask 077
export LC_ALL=C

read_single_line() {
    secret_file=$1
    [ -f "$secret_file" ] && [ ! -L "$secret_file" ] && [ -r "$secret_file" ] && [ -s "$secret_file" ] || return 1
    secret_value=
    secret_extra=
    {
        IFS= read -r secret_value || [ -n "$secret_value" ] || return 1
        if IFS= read -r secret_extra || [ -n "$secret_extra" ]; then
            return 1
        fi
    } < "$secret_file"
    [ -n "$secret_value" ] || return 1
    case $secret_value in *[![:print:]]*) return 1 ;; esac
    printf '%s' "$secret_value"
}

escape_xml() {
    sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'
}

start_warp() {
    organization=$(read_single_line /run/secrets/warp_organization)
    client_id=$(read_single_line /run/secrets/warp_client_id)
    client_secret=$(read_single_line /run/secrets/warp_client_secret)
    mkdir -p /var/lib/cloudflare-warp
    chmod 0700 /var/lib/cloudflare-warp
    {
        printf '<dict>\n'
        printf '<key>organization</key><string>'
        printf '%s' "$organization" | escape_xml
        printf '</string>\n<key>auth_client_id</key><string>'
        printf '%s' "$client_id" | escape_xml
        printf '</string>\n<key>auth_client_secret</key><string>'
        printf '%s' "$client_secret" | escape_xml
        printf '</string>\n'
        printf '%s\n' \
            '<key>auto_connect</key><integer>1</integer>' \
            '<key>onboarding</key><false/>' \
            '<key>service_mode</key><string>warp</string>' \
            '</dict>'
    } > /var/lib/cloudflare-warp/mdm.xml
    chmod 0600 /var/lib/cloudflare-warp/mdm.xml
    unset organization client_id client_secret
    exec /bin/warp-svc
}

authentication_available() {
    if ! status_output=$(adguardvpn-cli status 2>&1); then
        return 1
    fi
    if printf '%s\n' "$status_output" | grep -qiE 'not logged in|authentication required|login required|unauthorized|session expired|invalid session'; then
        return 1
    fi
    return 0
}

start_adguard() {
    # Keep account state only in the temporary per-run volume; do not log raw CLI output.
    {
        adguardvpn-cli config set-mode socks
        adguardvpn-cli config set-socks-port 14664
        adguardvpn-cli config set-socks-host 127.0.0.1
        adguardvpn-cli config set-tun-routing-mode none
        adguardvpn-cli config set-change-system-dns off
        adguardvpn-cli config set-crash-reporting off
        adguardvpn-cli config set-telemetry off
        adguardvpn-cli config set-protocol quic
        adguardvpn-cli config set-debug-logging off
        adguardvpn-cli config set-show-hints off
        adguardvpn-cli config set-show-notifications off
    } >/dev/null 2>&1

    if authentication_available; then
        printf '%s\n' 'AdGuard CLI session reused.'
    else
        login_log=/run/adguard-login.log
        : > "$login_log"
        chmod 0600 "$login_log"
        adguardvpn-cli login > "$login_log" 2>&1 &
        login_pid=$!
        printf '%s\n' 'AdGuard CLI browser login started.'
        if wait "$login_pid"; then
            rm -f "$login_log"
            printf '%s\n' 'AdGuard CLI login succeeded.'
        else
            rc=$?
            category=unknown
            if grep -qiE 'too many requests|rate limit' "$login_log"; then
                category=rate-limited
            elif grep -qiE 'certificate|tls' "$login_log"; then
                category=tls
            elif grep -qiE 'timed out|connection refused|network' "$login_log"; then
                category=network
            elif grep -qiE 'captcha|two.factor|one.time code' "$login_log"; then
                category=interaction-required
            fi
            rm -f "$login_log"
            printf 'AdGuard CLI login failed (exit %s, category=%s).\n' "$rc" "$category" >&2
            exit "$rc"
        fi
    fi
    if [ "${WARP_ENABLED:-0}" = 1 ]; then
        adguardvpn-cli config set-bound-if-override CloudflareWARP >/dev/null 2>&1
    fi
    exec adguardvpn-cli connect --location Dallas --no-fork --verbose
}

case ${1:-} in
    warp) start_warp ;;
    adguard) start_adguard ;;
    *) exit 2 ;;
esac
