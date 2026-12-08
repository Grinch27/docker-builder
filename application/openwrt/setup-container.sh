#!/bin/bash
# Requirements: public-resolver DNS Core test on disposable x86_64 OpenWrt Docker.
# Scope: AliDNS DoH helper, AliDNS proxy, Cisco OpenDNS Sandbox; no private resolver or credentials.
# Unknowns: installed DNSCrypt version, signed list compatibility, upstream reachability.
# Future work: separately authorize Quad9 compatibility and full LAN migration.
# Risks/verification: temporary container DNS changes; preserve signature/TLS checks, Runner clock and LAN/WAN.
# No physical-device deployment, clock adjustment, Wi-Fi, PPPoE or shared account setup.

_setup_dns_multi_worker() {
set -Eeuo pipefail
trap 'printf "FAIL line=%s rc=%s\n" "$LINENO" "$?" >&2' ERR
ROOT=/etc/dnscrypt-proxy2
ALI_INIT=/etc/init.d/dnscrypt-proxy_bootstrap_ali
Q9_INIT=/etc/init.d/dnscrypt-proxy_quad9

ready() {
    timeout 6 nslookup -type=A example.org "$1" 2>/dev/null |
      awk '/^Name:/ {seen=1} seen && /^Address/ {ok=1} END {exit !ok}'
}
wait_ready() {
    local address=$1 deadline=$((SECONDS+90))
    until ready "$address"; do
        (( SECONDS < deadline )) || { echo "DNS_NOT_READY $address" >&2; return 1; }
        sleep 2
    done
    echo "DNS_READY $address"
}
check() {
    local config=$1 output prog=/usr/sbin/dnscrypt-proxy
    output=$(timeout 60 "$prog" -check -config "$config" 2>&1) || { echo "$output"; return 1; }
    if [[ "$output" == *'Configuration successfully checked'* ]]; then
        echo "$output"
        return 0
    fi
    # log_level=6隐藏Notice；先确认原配置正常退出，再核验仅提高诊断日志级别的副本。
    # 超时/无成功标记仍失败；正式配置与运行时日志开关均不改变。
    grep -Eq '^log_level[[:space:]]*=[[:space:]]*6[[:space:]]*$' "$config" || { echo "$output"; return 1; }
    local diagnostic
    diagnostic=$(mktemp "${config%/*}/.dns-check.XXXXXXXX")
    if ! sed 's/^log_level[[:space:]]*=.*/log_level = 2/' "$config" > "$diagnostic"; then
        rm -f "$diagnostic"
        return 1
    fi
    if ! output=$(timeout 60 "$prog" -check -config "$diagnostic" 2>&1); then
        rm -f "$diagnostic"
        echo "$output"
        return 1
    fi
    rm -f "$diagnostic"
    echo "$output"
    [[ "$output" == *'Configuration successfully checked'* ]]
}
install_file() {
    local src=$1 dst=$2 mode=$3 temp
    [[ ! -L "$dst" && ( ! -e "$dst" || -f "$dst" ) ]]
    temp=$(mktemp "${dst%/*}/.dns-multi.XXXXXXXX")
    cp "$src" "$temp"; chmod "$mode" "$temp"; mv -f "$temp" "$dst"
}
preflight_common() {
    [[ $EUID == 0 && -r /etc/openwrt_release ]]
    for dep in uci timeout nslookup ip awk mktemp grep; do command -v "$dep" >/dev/null; done
    for f in "$ROOT" /usr/libexec /etc/hotplug.d/iface; do [[ -d "$f" && ! -L "$f" ]]; done
    [[ $(uci get network.lan.device) == br-lan && $(uci get network.lan.proto) == static ]]
    case $(uci get network.lan.ipaddr) in 192.168.1.1/24|192.168.1.1) ;; *) echo 'UNKNOWN_LAN' >&2; return 1;; esac
    [[ -z $(uci changes) ]]
    [[ -z $(uci -q get dhcp.dns_local || true) ]]
    grep -Fq '/etc/dnscrypt-proxy2/dnscrypt-proxy.toml' /etc/init.d/dnscrypt-proxy
    [[ $(uci -X show dhcp | awk -F= '$2=="dnsmasq" {n++} END {print n+0}') == 1 ]]
    [[ $(uci -X show firewall | awk -F= '$1~/\.name$/ && $2=="\047lan\047" {n++} END {print n+0}') == 1 ]]
    for f in "$ROOT/instances" "$ROOT/instances/cisco" "$ROOT/instances/ali" "$ROOT/instances/cisco/cache"; do
        [[ ! -L "$f" && ( ! -e "$f" || -d "$f" ) ]]
    done
    for f in "$ROOT/instances/ali/dnscrypt-proxy.toml" "$ROOT/dnscrypt-proxy.toml" "$ROOT/instances/cisco/dnscrypt-proxy.toml" /etc/sysupgrade.conf; do
        [[ ! -L "$f" && ( ! -e "$f" || -f "$f" ) ]]
    done
    for f in "$ROOT/instances/cisco/cache/public-resolvers.md" "$ROOT/instances/cisco/cache/public-resolvers.md.minisig"; do
        [[ ! -L "$f" && ( ! -e "$f" || -f "$f" ) ]]
    done
    if uci -q get network.dns_local >/dev/null; then
        [[ $(uci get network.dns_local.device) == @lan && $(uci get network.dns_local.proto) == static ]]
    fi
    for f in "$ALI_INIT" /etc/init.d/dnscrypt-proxy_bootstrap_cisco; do
        [[ ! -L "$f" ]]
        [[ ! -e "$f" ]] || grep -Fq 'dns-multi-owned-v1' "$f"
    done
}

preflight_container() {
    # Explicit mode is restricted to the fresh Docker test environment, not a physical router.
    if [[ $EUID != 0 || ! -f /.dockerenv || ! -r /etc/openwrt_release ||
          $(uname -m) != x86_64 || $(cat /proc/1/comm) != procd ]]; then
        echo 'CONTAINER_PREFLIGHT_FAILED: expected x86_64 OpenWrt Docker with procd PID 1' >&2
        return 1
    fi
    preflight_common
    [[ -z $(uci -q get network.dns_local || true) ]]
    [[ ! -e "$Q9_INIT" && ! -L "$Q9_INIT" ]]
    for dep in curl; do command -v "$dep" >/dev/null; done
    for f in /usr/sbin/dnscrypt-proxy /etc/init.d/https-dns-proxy /etc/init.d/dnsmasq; do
        [[ -x "$f" ]]
    done
    echo CONTAINER_PREFLIGHT_OK
}
check_runner_clock() {
    # Verify certificate validity with the inherited clock; no clock adjustment or false Chrony status.
    curl -4 --noproxy '*' --connect-timeout 10 --max-time 30 -fsSL \
        -o /dev/null https://downloads.openwrt.org/
    echo RUNNER_CLOCK_TLS_OK
}
_dnscrypt_render_ali() {
    [[ $# == 1 ]] || return 2
    cat > "$1" <<__SETUP_ALI_TOML__
# Public AliDNS DoH endpoints; no user-specific resolver or account configuration.
# UI and query logging disabled; verify listener readiness in the container.
server_names = ['alidns-number', 'alidns']
listen_addresses = ['127.53.1.1:53', '[::1]:15311', '127.0.0.151:53']
max_clients = 1024
ipv4_servers = true
ipv6_servers = true
dnscrypt_servers = true
doh_servers = true
odoh_servers = true
require_dnssec = false
require_nolog = false
require_nofilter = false
disabled_server_names = []
force_tcp = false
http3 = false
http3_probe = false
timeout = 10000
keepalive = 30
tls_disable_session_tickets = true
dnscrypt_ephemeral_keys = false
bootstrap_resolvers = ['223.5.5.5:53', '[2400:3200::1]:53', '223.6.6.6:53', '[2400:3200:baba::1]:53']
ignore_system_dns = true
netprobe_timeout = -1
netprobe_address = '223.5.5.5:53'
block_ipv6 = false
block_unqualified = false
block_undelegated = true
reject_ttl = 600
cache = true
cache_size = 8192
cache_min_ttl = 10800
cache_max_ttl = 86400
cache_neg_min_ttl = 10800
cache_neg_max_ttl = 86400
log_level = 6
log_file = ""
use_syslog = false
[sources]
[monitoring_ui]
enabled = false
listen_address = "127.53.1.1:80"
enable_query_log = false
privacy_level = 0
max_query_log_entries = 1000
max_memory_mb = 1
[static]
  [static.'alidns']
  stamp = 'sdns://AgAAAAAAAAAAAAAOZG5zLmFsaWRucy5jb20KL2Rucy1xdWVyeQ'
  [static.'alidns-number']
  stamp = 'sdns://AgAAAAAAAAAAAAAJMjIzLjUuNS41Ci9kbnMtcXVlcnk'
__SETUP_ALI_TOML__
}
install_ali() {
    local stage
    if [[ ! -e "$ALI_INIT" ]]; then
        [[ ! -e "$ROOT/instances/ali/dnscrypt-proxy.toml" ]]
        # 未知既有DNS实例不得被覆盖；UI已关闭，无80端口监听。
        awk '$2 == "0101357F:0035" || $2 == "9700007F:0035" || $2 == "00000000000000000000000001000000:3BCF" {found=1} END {exit found}' /proc/net/tcp /proc/net/tcp6 /proc/net/udp /proc/net/udp6 || { echo ALI_PORT_OCCUPIED >&2; return 1; }
    else
        [[ ! -L "$ALI_INIT" ]] && grep -Fq dns-multi-owned-v1 "$ALI_INIT"
    fi
    stage=$(mktemp -d /tmp/ali-instance.XXXXXXXX)
    _dnscrypt_render_ali "$stage/ali.toml"
    check "$stage/ali.toml"
    cat > "$stage/ali.init" <<'ALIINIT'
#!/bin/sh /etc/rc.common
# dns-multi-owned-v1；需求：独立Ali实例，静态DoH节点，不占https-dns-proxy的IPv4端口。
# 歧义：程序名DNSCrypt不代表静态节点协议；后续研究/优化：长期和高并发。
# 风险：日志关闭降低诊断能力；验证：配置失败exit1、三个监听、UI禁用、boot恢复。
START=20
STOP=85
USE_PROCD=1
CONF=/etc/dnscrypt-proxy2/instances/ali/dnscrypt-proxy.toml
start_service() {
    [ -x /usr/sbin/dnscrypt-proxy ] && [ -r "$CONF" ] || exit 1
    timeout 20 /usr/sbin/dnscrypt-proxy -check -config "$CONF" >/dev/null 2>&1 || exit 1
    procd_open_instance ali
    procd_set_param command /usr/sbin/dnscrypt-proxy -config "$CONF"
    procd_set_param file "$CONF"
    procd_set_param respawn 3600 5 5
    procd_set_param stdout 0
    procd_set_param stderr 0
    procd_close_instance
}
ALIINIT
    sh -n "$stage/ali.init"
    mkdir -p "$ROOT/instances/ali"
    install_file "$stage/ali.toml" "$ROOT/instances/ali/dnscrypt-proxy.toml" 0600
    install_file "$stage/ali.init" "$ALI_INIT" 0755
    "$ALI_INIT" enable
    if "$ALI_INIT" status >/dev/null 2>&1; then "$ALI_INIT" restart; else "$ALI_INIT" start; fi
    wait_ready 127.53.1.1
    grep -Fxq "$ALI_INIT" /etc/sysupgrade.conf || printf '%s\n' "$ALI_INIT" >> /etc/sysupgrade.conf
}

_dnscrypt_render_cisco() {
    [[ $# == 5 ]] || return 2
    local out=$1 listen_v4=$2 listen_v6=$3 bootstrap=$4 cache_file=$5
    [[ -n "$out" && -n "$cache_file" ]] || return 2
    cat > "$out" <<__SETUP_CISCO_TOML__
server_names = ['public-cisco-sandbox']
listen_addresses = ['${listen_v4}', '${listen_v6}']
max_clients = 1024
ipv4_servers = true
ipv6_servers = true
dnscrypt_servers = true
doh_servers = false
odoh_servers = false
require_dnssec = false
require_nolog = false
require_nofilter = false
force_tcp = false
timeout = 10000
keepalive = 30
bootstrap_resolvers = ['${bootstrap}']
ignore_system_dns = true
netprobe_timeout = -1
block_ipv6 = false
block_unqualified = false
block_undelegated = true
cache = true
cache_size = 8192
cache_min_ttl = 60
cache_max_ttl = 86400
cache_neg_min_ttl = 60
cache_neg_max_ttl = 86400
log_level = 6
log_file = ""
use_syslog = false
[sources]
  [sources.public-resolvers]
    urls = [
      'https://raw.githubusercontent.com/DNSCrypt/dnscrypt-resolvers/master/v3/public-resolvers.md',
      'https://download.dnscrypt.info/resolvers-list/v3/public-resolvers.md',
    ]
    minisign_key = 'RWQf6LRCGA9i53mlYecO4IzT51TGPpvWucNSCh1CBM0QTaLn73Y7GFO3'
    cache_file = '${cache_file}'
    refresh_delay = 73
    prefix = 'public-'
[monitoring_ui]
enabled = false
enable_query_log = false
__SETUP_CISCO_TOML__
}

prepare_bootstrap() {
    local section addr url sections
    sections=$(uci -X show https-dns-proxy | awk -F= '$2=="https-dns-proxy" {sub(/^https-dns-proxy\./,"",$1); print $1}')
    for section in $sections; do
        url=$(uci -q get "https-dns-proxy.$section.resolver_url" || true)
        case "$url" in https://cloudflare-dns.com/dns-query|https://dns.google/dns-query|https://223.5.5.5/dns-query) ;;
            *) echo "UNKNOWN_DOH_INSTANCE $section" >&2; return 1;; esac
    done
    # 全新默认实例已核验；先禁止官方 init 改写 dnsmasq，再替换已确认的默认实例。
    uci set https-dns-proxy.config.dnsmasq_config_update='-'
    uci set https-dns-proxy.config.force_dns=0
    uci set https-dns-proxy.config.notrack_dns=0
    uci set https-dns-proxy.config.canary_domains_icloud=0
    uci set https-dns-proxy.config.canary_domains_mozilla=0
    uci set https-dns-proxy.config.heartbeat_domain='-'
    uci commit https-dns-proxy
    /etc/init.d/https-dns-proxy stop
    for section in $sections; do uci delete "https-dns-proxy.$section"; done
    uci set https-dns-proxy.bootstrap_ali=https-dns-proxy
    uci set https-dns-proxy.bootstrap_ali.resolver_url='https://223.5.5.5/dns-query'
    uci set https-dns-proxy.bootstrap_ali.bootstrap_dns='223.5.5.5:53,[2400:3200::1]:53,223.6.6.6:53,[2400:3200:baba::1]:53'
    uci set https-dns-proxy.bootstrap_ali.listen_addr=127.0.0.1
    uci set https-dns-proxy.bootstrap_ali.listen_port=15311
    uci commit https-dns-proxy
    /etc/init.d/https-dns-proxy enable
    /etc/init.d/https-dns-proxy start
    if [[ $(uci -q get dhcp.localdns || true) != dnsmasq ]]; then
        section=$(uci -X show dhcp | awk -F= '$2=="dnsmasq" {sub(/^dhcp\./,"",$1);print $1}')
        uci rename "dhcp.$section=localdns"
    fi
    for addr in doh_backup_noresolv doh_backup_server doh_server interface server addsubnet; do
        if uci -q get "dhcp.localdns.$addr" >/dev/null; then uci delete "dhcp.localdns.$addr"; fi
    done
    uci set dhcp.localdns.noresolv=1
    uci add_list dhcp.localdns.server='127.0.0.1#15311'
    uci commit dhcp
    /etc/init.d/dnsmasq restart
}

prepare_ali() {
    wait_ready 127.0.0.1:15311
    install_ali
}

prepare_cisco() {
    wait_ready 127.53.1.1
    mkdir -p "$ROOT/instances/cisco/cache"
    _dnscrypt_render_cisco "$ROOT/instances/cisco/dnscrypt-proxy.toml" \
        127.53.2.1:53 '[::1]:15321' 127.53.1.1:53 "$ROOT/instances/cisco/cache/public-resolvers.md"
    check "$ROOT/instances/cisco/dnscrypt-proxy.toml"
    local stage
    stage=$(mktemp -d /tmp/dns-multi-stage.XXXXXXXX)
    cat > "$stage/cisco.init" <<'CISCO'
#!/bin/sh /etc/rc.common
# dns-multi-owned-v1；待确认：长时间稳定；歧义：启动顺序不证明依赖就绪。
# 后续研究/优化：恢复时延；风险：DNS暂停；验证：配置失败exit1、独立respawn和真实DNS。
START=21
STOP=85
USE_PROCD=1
CONF=/etc/dnscrypt-proxy2/instances/cisco/dnscrypt-proxy.toml
start_service() {
    [ -x /usr/sbin/dnscrypt-proxy ] && [ -r "$CONF" ] || exit 1
    timeout 20 /usr/sbin/dnscrypt-proxy -check -config "$CONF" >/dev/null 2>&1 || exit 1
    procd_open_instance cisco
    procd_set_param command /usr/sbin/dnscrypt-proxy -config "$CONF"
    procd_set_param file "$CONF"
    procd_set_param respawn 3600 5 5
    procd_set_param stdout 0
    procd_set_param stderr 0
    procd_close_instance
}
CISCO
    sh -n "$stage/cisco.init"
    install_file "$stage/cisco.init" /etc/init.d/dnscrypt-proxy_bootstrap_cisco 0755
    /etc/init.d/dnscrypt-proxy_bootstrap_cisco enable
    /etc/init.d/dnscrypt-proxy_bootstrap_cisco restart
    wait_ready 127.53.2.1
    chmod 0644 "$ROOT/instances/cisco/dnscrypt-proxy.toml"
}

prepare_dnscrypt_core() {
    prepare_ali
    prepare_cisco
}

prepare_container_bootstrap() {
    preflight_container
    check_runner_clock
    prepare_bootstrap
    wait_ready 127.0.0.1:15311
}

prepare_container_core() {
    preflight_container
    check_runner_clock
    prepare_bootstrap
    prepare_dnscrypt_core
    # Keep dnsmasq on the public Ali helper; do not change LAN addressing.
    wait_ready 127.0.0.1
    echo CONTAINER_DNS_CORE_READY
}

case "${1:-}" in
    --container)
        [[ $# == 2 ]] || return 2
        case "$2" in
            --check) preflight_container ;;
            --prepare-core) prepare_container_core ;;
            --prepare-bootstrap) prepare_container_bootstrap ;;
            --prepare-ali) preflight_container; prepare_ali ;;
            --prepare-cisco) preflight_container; prepare_cisco ;;
            *) return 2 ;;
        esac ;;
    *) return 2 ;;
esac
}

setup_usage() {
    printf '%s\n' 'Usage: bash setup-container.sh --container --check' \
        '       bash setup-container.sh --container --prepare-core' \
        '       bash setup-container.sh --container --prepare-bootstrap' \
        '       bash setup-container.sh --container --prepare-ali' \
        '       bash setup-container.sh --container --prepare-cisco'
}

setup_dns_multi() {
    # 新bash避免调用者if/||环境抑制函数内部errexit；参数通过数组传递，不拼入代码。
    bash -Eeuo pipefail -c "$(declare -f _setup_dns_multi_worker)
_setup_dns_multi_worker \"\$@\"" setup-dns-multi "$@"
}

main() {
    case "${1:-}" in
        ''|--help|-h) [[ $# -le 1 ]] || return 2; setup_usage ;;
        --container)
            [[ $# == 2 ]] || { setup_usage >&2; return 2; }
            case "$2" in
                --check|--prepare-core|--prepare-bootstrap|--prepare-ali|--prepare-cisco) setup_dns_multi "$@" ;;
                *) setup_usage >&2; return 2 ;;
            esac ;;
        *) setup_usage >&2; return 2 ;;
    esac
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
