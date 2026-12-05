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

start_adguard() {
    username=$(read_single_line /run/secrets/adguard_username)
    password=$(read_single_line /run/secrets/adguard_password)

    # Fresh container: no state reset, account pool or host-specific DNS.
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
        adguardvpn-cli logout || true
    } >/dev/null 2>&1

    if adguardvpn-cli login --username "$username" --password "$password" >/dev/null 2>&1; then
        unset username password
        printf '%s\n' 'AdGuard CLI login succeeded.'
    else
        rc=$?
        unset username password
        printf 'AdGuard CLI login failed (exit %s).\n' "$rc" >&2
        exit "$rc"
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
