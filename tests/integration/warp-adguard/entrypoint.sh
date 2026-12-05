#!/bin/sh
# Requirements: use only Cloudflare WARP and AdGuard VPN CLI runtime images.
# Unknowns: current upstream CLI login flags and first-registration timing require runner execution.
# Optimization: one entrypoint selects the WARP or AdGuard role; no proxy/DNS/watchdog sidecars.
# Risks/verification: secrets are file-mounted; MDM XML is mode 0600; AdGuard login argv is transient.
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
    if [ "${WARP_ENABLED:-0}" = 0 ]; then
        printf '%s\n' 'WARP disabled; keeping only the shared network namespace.'
        exec sleep infinity
    fi
    state_dir=/var/lib/cloudflare-warp
    mkdir -p "$state_dir"
    chmod 0700 "$state_dir"

    organization=$(read_single_line /run/secrets/warp_organization) || {
        printf '%s\n' 'WARP organization secret is missing or invalid.' >&2
        exit 1
    }
    case $organization in
        *[!A-Za-z0-9-]*|-*|*-)
            printf '%s\n' 'WARP organization secret has an invalid team-name format.' >&2
            exit 1
            ;;
    esac
    client_id=$(read_single_line /run/secrets/warp_client_id) || {
        printf '%s\n' 'WARP client ID secret is missing or invalid.' >&2
        exit 1
    }
    client_secret=$(read_single_line /run/secrets/warp_client_secret) || {
        printf '%s\n' 'WARP client secret is missing or invalid.' >&2
        exit 1
    }

    mdm_tmp=$(mktemp "$state_dir/.mdm.XXXXXX")
    {
        printf '<dict>\n'
        printf '  <key>organization</key>\n  <string>%s</string>\n' "$organization"
        printf '  <key>auth_client_id</key>\n  <string>'
        printf '%s' "$client_id" | escape_xml
        printf '</string>\n  <key>auth_client_secret</key>\n  <string>'
        printf '%s' "$client_secret" | escape_xml
        printf '</string>\n'
        printf '  <key>auto_connect</key>\n  <integer>0</integer>\n'
        printf '  <key>switch_locked</key>\n  <false/>\n'
        printf '  <key>onboarding</key>\n  <false/>\n'
        printf '  <key>service_mode</key>\n  <string>warp</string>\n'
        printf '</dict>\n'
    } > "$mdm_tmp"
    chmod 0600 "$mdm_tmp"
    mv -f "$mdm_tmp" "$state_dir/mdm.xml"
    unset organization client_id client_secret
    exec /bin/warp-svc
}

login_failure_category() {
    # Return fixed diagnostic labels, never the response or its interpolated data.
    case "$1" in
        *'unknown option'*|*'unrecognized option'*|*'unexpected argument'*|*'unknown argument'*|*'invalid option'*|*'unknown flag'*)
            printf '%s\n' cli-arguments ;;
        *'too many requests'*|*'rate limit'*)
            printf '%s\n' rate-limited ;;
        *'certificate'*|*'ssl'*|*'tls'*)
            printf '%s\n' tls ;;
        *'could not resolve'*|*'name resolution'*|*'network is unreachable'*|*'connection refused'*|*'connection reset'*|*'timed out'*|*'timeout'*|*'failed to connect'*)
            printf '%s\n' network ;;
        *'incorrect password'*|*'invalid password'*|*'wrong password'*|*'invalid credentials'*|*'invalid username'*|*'incorrect email'*|*'unauthorized'*|*'invalid login'*)
            printf '%s\n' account-rejected ;;
        *'two-factor'*|*'2fa'*|*'verification code'*|*'captcha'*|*'open your browser'*|*'browser login'*)
            printf '%s\n' interaction-required ;;
        *'license agreement'*|*'terms of service'*|*'eula'*)
            printf '%s\n' agreement-required ;;
        *)
            printf '%s\n' unknown ;;
    esac
}

start_adguard() {
    username=$(read_single_line /run/secrets/adguard_username) || {
        printf '%s\n' 'AdGuard username secret is missing or invalid.' >&2
        exit 1
    }
    password=$(read_single_line /run/secrets/adguard_password) || {
        printf '%s\n' 'AdGuard password secret is missing or invalid.' >&2
        exit 1
    }

    adguardvpn-cli config set-mode socks
    adguardvpn-cli config set-socks-host 127.0.0.1
    adguardvpn-cli config set-socks-port 14664
    adguardvpn-cli config set-tun-routing-mode none
    adguardvpn-cli config set-change-system-dns off
    adguardvpn-cli config set-crash-reporting off
    adguardvpn-cli config set-telemetry off
    adguardvpn-cli config set-protocol http2
    adguardvpn-cli config set-debug-logging off
    adguardvpn-cli config set-show-hints off
    adguardvpn-cli config set-show-notifications off
    if [ "${WARP_ENABLED:-0}" = 1 ]; then
        adguardvpn-cli config set-bound-if-override CloudflareWARP
    fi

    printf '%s\n' 'AdGuard CLI login started.'
    if login_output=$(adguardvpn-cli login -u "$username" -p "$password" 2>&1); then
        unset login_output
    else
        login_rc=$?
        login_category=$(login_failure_category "$(printf '%s' "$login_output" | tr '[:upper:]' '[:lower:]')")
        unset login_output username password
        printf 'AdGuard CLI login failed: exit=%s category=%s\n' "$login_rc" "$login_category" >&2
        exit "$login_rc"
    fi
    printf '%s\n' 'AdGuard CLI login succeeded.'
    unset username password
    exec adguardvpn-cli connect --location "${ADGUARD_LOCATION:-Dallas}" --no-fork
}

case ${1:-} in
    warp) start_warp ;;
    adguard) start_adguard ;;
    *)
        printf '%s\n' 'Expected role: warp or adguard.' >&2
        exit 2
        ;;
esac
