#!/bin/bash
# Requirements: sanitized setup.sh functional modules, isolated x86_64 OpenWrt CI only.
# Unknowns: exact installed package versions, current UCI schema and actual OpenWrt runtime; no Docker here.
# Scope: fixture-only UCI/file configuration and display; preserve DNS Core and network topology.
# Follow-up: actual DHCPv4/v6/PPPoE, offload, hardware, boot tasks, nested Docker require separate environments.
# Risks/verification: no credential defaults, host clock changes, live firewall changes, reboot, or privilege expansion.
# v9-R2: synthetic bridge, 802.1Q, bridge VLAN, static IPv4 interface and DHCP host configuration.
# Pending: actual OpenWrt UCI/CI run; no live network operation or new dependencies.
# v9-R4: separate AP/radio defaults, DHCP-only composition and explicit IPv6 hybrid profile.
# Verify target odhcpd/netifd behavior in OpenWrt; preserve the public DNS profile.
set +x
set -Eeuo pipefail

require_container() {
    [[ $EUID == 0 && -f /.dockerenv && -r /etc/openwrt_release &&
       $(uname -m) == x86_64 && $(cat /proc/1/comm) == procd ]] || {
        echo 'Expected disposable x86_64 OpenWrt Docker with procd PID 1' >&2
        return 1
    }
}

# Each fixture is a fresh synthetic config, never the live UCI config or its delta directory.
fixture() {
    umask 077
    work=$(mktemp -d /tmp/openwrt-module.XXXXXXXX)
    trap 'rm -rf -- "$work"' EXIT
    mkdir -p "$work/config" "$work/override" "$work/delta"
}
# Raw error text is used only for exact missing-entry detection; never print it.
uci_raw() {
    LC_ALL=C uci -c "$work/config" -C "$work/override" -t "$work/delta" "$@"
}
fu() {
    local rc
    if uci_raw "$@" 2>/dev/null; then return 0; else rc=$?; fi
    printf 'ERROR: isolated UCI operation failed (rc=%s)\n' "$rc" >&2
    return "$rc"
}
new_config() {
    : > "$work/config/$1"
}
expect() {
    local value
    value=$(fu get "$1") || return $?
    [[ "$value" == "$2" ]] || { echo "Unexpected fixture field: $1" >&2; return 1; }
}
expect_missing() {
    local output
    if output=$(uci_raw get "$1" 2>&1); then
        echo "Unexpected existing fixture field: $1" >&2
        return 1
    fi
    [[ "$output" == 'uci: Entry not found' ]] || {
        echo 'ERROR: cannot establish that fixture field is absent' >&2; return 1;
    }
    printf 'ABSENT %s (isolated configuration)\n' "$1"
}

system_general_timesync() {
    new_config system
    fu set system.ci=system
    fu set system.ntp=timeserver
    fu commit system
    source_system_general_timesync
    expect system.ci.hostname openwrt-ci
    expect system.ci.zonename UTC
    expect system.ci.timezone UTC0
    expect system.ntp.use_dhcp 0
    expect system.ntp.server ntp.ntsc.ac.cn
    # Configuration only: no service restart, time setting, or proof of NTP sync.
}

network_firewall_zones() {
    new_config firewall
    fu set firewall.defaults=defaults
    for zone in lan wan; do
        fu set "firewall.$zone=zone"
        fu set "firewall.$zone.name=$zone"
    done
    fu commit firewall
    source_network_firewall_zones
    expect firewall.lan.network lan
    expect firewall.wan.network "wan wan6"
    expect firewall.defaults.synflood_protect 1
    expect firewall.defaults.flow_offloading 1
    expect firewall.defaults.flow_offloading_hw 0
    expect firewall.lan.mtu_fix 1
    expect firewall.wan.mtu_fix 1
    # No live fw4 reload; not evidence of effective flow offload.
}

network_globals_ula() {
    new_config network
    fu set network.globals=globals
    fu set network.globals.ula_prefix=fd00:1234:5678::/48
    fu commit network
    source_network_globals_ula
    expect network.globals.packet_steering 2
    expect_missing network.globals.ula_prefix
}

fixture_wan() {
    new_config network
    new_config firewall
    fu set firewall.wan=zone
    fu set firewall.wan.name=wan
    fu commit firewall
}

network_interface_wan() {
    fixture_wan
    source_network_interface_wan --if_device eth1
    expect firewall.wan.network wan
    expect network.wan.proto dhcp
    expect network.wan.device eth1
    expect network.wan.force_link 1
    expect network.wan.peerdns 0
    expect network.wan.dns 127.0.0.1
    expect network.wan.delegate 0
    # Docker bridge does not provide an upstream DHCP server; keep live WAN static.
}

network_interface_wan6() {
    fixture_wan
    new_config dhcp
    source_network_interface_wan6 --if_device eth1
    expect firewall.wan.network wan6
    expect network.wan6.proto dhcpv6
    expect network.wan6.device eth1
    expect network.wan6.reqprefix auto
    expect network.wan6.reqaddress try
    expect network.wan6.ip6ifaceid random
    expect network.wan6.peerdns 0
    expect network.wan6.dns ::1
    expect dhcp.wan6.ignore 1
    expect dhcp.wan6.master 1
    for option in ra dhcpv6 ndp; do expect "dhcp.wan6.$option" hybrid; done
    # No IPv6 routing or prefix delegation claim.
}

network_interface_pppoe() {
    fixture_wan
    source_network_interface_pppoe --if_device eth1
    expect firewall.wan.network pppoe
    expect network.pppoe.proto pppoe
    expect network.pppoe.device eth1
    expect network.pppoe.disabled 1
    expect network.pppoe.auto 0
    expect network.pppoe.force_link 1
    expect network.pppoe.ipv6 1
    expect network.pppoe.keepalive '2 5'
    expect network.pppoe.peerdns 0
    expect network.pppoe.dns 127.0.0.1
    expect_missing network.pppoe.username
    expect_missing network.pppoe.password
    # No authentication, peer, dial, or live firewall membership.
}

system_admin_dropbear() {
    new_config dropbear
    fu set dropbear.ci=dropbear
    fu commit dropbear
    source_system_admin_dropbear
    expect dropbear.ci.Interface lan
    expect dropbear.ci.Port 22
    expect dropbear.ci.enable 1
}
source_system_admin_dropbear() {
    printf '========== system_admin_dropbear ==========\n'
    local -A PARAMS=([port_ssh]=22 [flag_enable]=1)
    _PARAMS_args "$@" || return $?
    # 三项始终操作同一现有实例，不假定具名 main 存在。
    [[ $(fu get 'dropbear.@dropbear[0]') == dropbear ]] || return 1
    fu set 'dropbear.@dropbear[0].Interface=lan' || return $?
    fu set "dropbear.@dropbear[0].Port=${PARAMS[port_ssh]}" || return $?
    fu set "dropbear.@dropbear[0].enable=${PARAMS[flag_enable]}" || return $?
    fu commit dropbear || return $?
}

etc_crontab() {
    # Historical maintenance schedules are deliberately omitted.
    printf '%s\n' '# No scheduled tasks in the public CI profile.' > "$work/root"
    test -s "$work/root"
}

etc_config_nginx() {
    source_etc_config_nginx --port 80
    expect nginx.global.uci_enable true
    expect nginx._lan.listen "'80 default_server' '[::]:80 default_server'"
    expect nginx._lan.access_log off
    # Fixture only: do not replace the accepted HTTPS LuCI profile.
}
source_etc_config_nginx() {
    echo -e "========== etc_config_nginx =========="
    local -A PARAMS=(
        [port]="80"
    )
    _PARAMS_args "$@" || return $?
    local port="${PARAMS[port]}"
    # /etc/config/nginx
    cat <<- EOF > "$work/config/nginx" || return $?
    config main global
        option uci_enable 'true'

    config server '_lan'
        list listen '${port} default_server'
        list listen '[::]:${port} default_server'
        list include 'restrict_locally'
        list include 'conf.d/*.locations'
        option access_log 'off'
EOF
}

etc_config_nginx_template() {
    # Synthetic input; never dump the live template, which may contain private vhosts.
    printf '%s\n' 'worker_processes auto;' 'http {' '    gzip on;' '}' > "$work/uci.conf.template"
    source_etc_config_nginx_template
    grep -Eq '^[[:space:]]*gzip off;' "$work/uci.conf.template"
    grep -Eq '^worker_processes 1;' "$work/uci.conf.template"
}


source_etc_config_nginx_template() {
    echo -e "========== etc_config_nginx_template =========="
    sed -i 's/gzip on;/gzip off;/g' "$work/uci.conf.template" || return $?
    sed -i 's/worker_processes auto;/worker_processes 1;/g' "$work/uci.conf.template" || return $?
}


etc_squid_hosts() {
    source_etc_squid_hosts
    grep -Eq '^[[:space:]]*127\.0\.0\.1[[:space:]]+localhost$' "$work/hosts"
    grep -Eq '^[[:space:]]*::1[[:space:]]+localhost ip6-localhost ip6-loopback$' "$work/hosts"
}
source_etc_squid_hosts() {
    echo -e "========== etc_squid_hosts =========="
    cat <<- 'EOF' > "$work/hosts" || return $?
    127.0.0.1 localhost
    ::1     localhost ip6-localhost ip6-loopback
    ff02::1 ip6-allnodes
    ff02::2 ip6-allrouters
EOF
}

# Source-derived isolated UCI functions. See inventory for line provenance.
_uci_optional() {
    local output rc
    if output=$(uci_raw "$@" 2>&1); then
        [[ -z "$output" ]] || printf '%s\n' "$output"
        return 0
    else
        rc=$?
    fi
    [[ "$output" == 'uci: Entry not found' ]] && return 0
    printf 'ERROR: isolated UCI operation failed (rc=%s)\n' "$rc" >&2
    return "$rc"
}


_uci_sections() {
    local package=$1 type=$2 listing key value section
    listing=$(fu -X show "$package") || return $?
    while IFS='=' read -r key value; do
        [[ "$key" == "$package."* && "$value" == "$type" ]] || continue
        section=${key#*.}
        [[ "$section" != *.* ]] || continue
        printf '%s\n' "$section"
    done <<< "$listing"
    return 0
}

_valid_uint() {
    [[ "$1" =~ ^[0-9]{1,10}$ ]] && (( 10#$1 >= $2 && 10#$1 <= $3 ))
}

_valid_ipv4() {
    local value=$1 part
    local -a parts=()
    [[ "$value" =~ ^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$ ]] || return 2
    IFS=. read -r -a parts <<< "$value"
    for part in "${parts[@]}"; do
        (( 10#$part <= 255 )) || return 2
    done
}

find_section_id() {
    local -A PARAMS=([namespace]="" [section]="" [option]="" [value]="" [NOPRINT]=1)
    _PARAMS_args "$@" || return $?
    local namespace=${PARAMS[namespace]} type=${PARAMS[section]} option=${PARAMS[option]}
    local sections section actual found=''
    [[ -n "$namespace" && -n "$type" && -n "$option" ]] || return 2
    sections=$(_uci_sections "$namespace" "$type") || return $?
    while IFS= read -r section; do
        [[ -n "$section" ]] || continue
        actual=$(_uci_optional get "$namespace.$section.$option") || return $?
        [[ "$actual" == "${PARAMS[value]}" ]] || continue
        if [[ -n "$found" ]]; then
            printf 'ERROR: %s 的 %s 匹配不唯一。\n' "$namespace" "$type" >&2
            return 1
        fi
        found=$section
    done <<< "$sections"
    [[ -n "$found" ]] || return 3
    printf '%s\n' "$found"
}

add_interface_to_firewall_zone() {
    printf '========== add_interface_to_firewall_zone ==========\n'
    local -A PARAMS=([zone]=wan [interface]=wan)
    _PARAMS_args "$@" || return $?
    local zone=${PARAMS[zone]} interface=${PARAMS[interface]}
    local zone_id current_network net found=false
    local -a networks=()
    [[ "$zone" =~ ^[a-zA-Z0-9_-]+$ && "$interface" =~ ^[a-zA-Z0-9_]+$ ]] || {
        printf 'ERROR: 防火墙区域或逻辑接口名无效。\n' >&2; return 2;
    }
    zone_id=$(find_section_id --namespace firewall --section zone --option name --value "$zone") || return $?
    current_network=$(_uci_optional get "firewall.$zone_id.network") || return $?
    IFS=$' \t\n' read -r -a networks <<< "$current_network"
    for net in "${networks[@]}"; do
        if [[ "$net" == "$interface" ]]; then
            found=true
            break
        fi
    done
    if [[ "$found" == false ]]; then
        fu add_list "firewall.$zone_id.network=$interface" || return $?
    fi
    # 已存在也提交：上次 add_list 成功、commit 失败时，重试不能跳过落盘。
    fu commit firewall || return $?
    printf '接口 %s 已归属防火墙区域 %s。\n' "$interface" "$zone"
}

_uci_read_optional() {
    _uci_optional get "$1"
}

_uci_ensure_type() {
    local current
    current=$(_uci_read_optional "$1") || return $?
    if [[ -z "$current" ]]; then
        fu set "$1=$2" || return $?
    elif [[ "$current" != "$2" ]]; then
        printf 'ERROR: fixture section type mismatch; refusing replacement.\n' >&2
        return 1
    fi
}

_uci_set_if_changed() {
    local path=${1%%=*} expected=${1#*=} current
    current=$(_uci_read_optional "$path") || return $?
    [[ "$current" != "$expected" ]] || return 0
    fu set "$1" || return $?
}

_uci_delete_if_present() {
    local current
    current=$(_uci_read_optional "$1") || return $?
    [[ -n "$current" ]] || return 0
    fu delete "$1" || return $?
}

_uci_replace_list_if_changed() {
    local path=$1 current joined item
    shift
    local -a values=("$@")
    # 本脚本仅管理无空白字符的 DNS 监听及转发列表，避免 UCI get 丢失元素边界。
    for item in "${values[@]}"; do
        [[ -n "$item" && "$item" != *[[:space:]]* ]] || return 2
    done
    local IFS=' '
    joined="${values[*]}"
    current=$(_uci_read_optional "$path") || return $?
    [[ "$current" != "$joined" ]] || return 0
    _uci_delete_if_present "$path" || return $?
    for item in "${values[@]}"; do
        fu add_list "$path=$item" || return $?
    done
}

_uci_commit_if_pending() {
    local pending
    pending=$(fu changes "$1") || return $?
    [[ -z "$pending" ]] || fu commit "$1" || return $?
}

_PARAMS_args() {
    local DELIMITER='|'
    local -a FIELDS=()
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --*)
                local arg_key="${1#--}"
                if [[ ! "$arg_key" =~ ^[a-zA-Z_][a-zA-Z0-9_]*$ ]] ||
                   [[ $# -lt 2 || "$2" == --* ]]; then
                    echo "Invalid option or missing value" >&2
                    return 2
                fi
                # heredoc/UCI 元数据分隔符尚未统一转义；拒绝破坏语法的值，不打印原值。
                if [[ "$2" == *$'\n'* || "$2" == *$'\r'* || "$2" == *'|'* ||
                      "$2" == *'"'* || "$2" == *"'"* || "$2" == *'\'* ]]; then
                    echo "Invalid parameter value format" >&2
                    return 2
                fi
                if [[ -v "PARAMS[$arg_key]" ]]; then
                    IFS="${DELIMITER}" read -r -a FIELDS <<< "${PARAMS[$arg_key]}"
                    # 若原值分割后段数 > 1，仅替换第 1 段并按原段数重组
                    if [ "${#FIELDS[@]}" -gt 1 ]; then
                        FIELDS[0]="$2"
                        {
                            local IFS="${DELIMITER}"
                            PARAMS["$arg_key"]="${FIELDS[*]}"
                        }
                    else
                        PARAMS["$arg_key"]="$2"
                    fi
                    case "$arg_key" in
                        ip_lan|dp_ipaddr)
                            _valid_ipv4 "$2" || { printf 'ERROR: %s 必须为 IPv4。\n' "$arg_key" >&2; return 2; } ;;
                        port|port_ssh|listen_port|nginx_port)
                            _valid_uint "$2" 1 65535 || return 2 ;;
                        dp_ipmask) _valid_uint "$2" 1 32 || return 2 ;;
                        dp_start|dp_limit) _valid_uint "$2" 1 65535 || return 2 ;;
                        wifi_24G_channel|wifi_5G_channel|channel)
                            [[ "$2" == auto ]] || _valid_uint "$2" 1 233 || return 2 ;;
                        upper|lower|delete|create|led)
                            [[ "$2" == true || "$2" == false ]] || return 2 ;;
                        clean_old|flag_enable) [[ "$2" == 0 || "$2" == 1 || -z "$2" ]] || return 2 ;;
                        namespace|section|option)
                            [[ -z "$2" || "$2" =~ ^[a-zA-Z0-9_-]+$ ]] || return 2 ;;
                        if_name|wifinet|radio|wifi_device|zone_name)
                            [[ "$2" =~ ^[a-zA-Z0-9_]+$ ]] || return 2 ;;
                        DEVICE_WAN|if_device|device)
                            [[ "$2" =~ ^[a-zA-Z0-9_.:-]+$ && ${#2} -le 15 ]] || return 2 ;;
                        ntp|server)
                            # server also carries dnsmasq list metadata, validated by its consumer.
                            [[ "$2" != *[[:space:]]* ]] || return 2 ;;
                    esac
                    shift 2
                else
                    echo "Unknown option" >&2
                    return 2
                fi
                ;;
            *)
                echo "Unexpected positional argument" >&2
                return 2
                ;;
        esac
    done
    return 0  # Public CI: never print parameter values.
}

source_network_interface_dhcp() {
    echo -e "========== network_interface_dhcp =========="
    local -A PARAMS=(
        [if_name]="lan"
        [if_device]="br-lan"
        [dp_ipaddr]="192.168.1.1"
        [dp_ipmask]="24"
        [dp_force]="1"
        [dp_ignore]=""
        [dp_start]="100"
        [dp_limit]="50"
        [dp_leasetime]="24h"
        [dp_option]=""
        [dpv6_master]=""
        [dpv6_ra]="server"
        [dhcpv6]="server"
        [ndp]="hybrid"
        [ra_default]="1"
        [ra_flags]="managed-config;other-config"
        [ntp]="ntp.ntsc.ac.cn"
        [dns_service]=""
        [peerdns]=""
        [dns_interface]=""
        [ip6ifaceid]=""
        [configure_network]="1"
        [ra_slaac]=""
    )
    _PARAMS_args "$@" || return $?
    local if_name="${PARAMS[if_name]}"
    local if_device="${PARAMS[if_device]}"
    local dp_ipaddr="${PARAMS[dp_ipaddr]}"
    local dp_ipmask="${PARAMS[dp_ipmask]}"
    local dp_force="${PARAMS[dp_force]}"
    local dp_ignore="${PARAMS[dp_ignore]}"
    local dp_start="${PARAMS[dp_start]}"
    local dp_limit="${PARAMS[dp_limit]}"
    local dp_leasetime="${PARAMS[dp_leasetime]}"
    local dp_option="${PARAMS[dp_option]}"
    local dpv6_master="${PARAMS[dpv6_master]}"
    local dpv6_ra="${PARAMS[dpv6_ra]}"
    local dhcpv6="${PARAMS[dhcpv6]}"
    local ndp="${PARAMS[ndp]}"
    local ra_default="${PARAMS[ra_default]}"
    local ra_flags="${PARAMS[ra_flags]}"
    local ntp="${PARAMS[ntp]}"
    local dns_service="${PARAMS[dns_service]}"
    local peerdns="${PARAMS[peerdns]}"
    local dns_interface="${PARAMS[dns_interface]}"
    local ip6ifaceid="${PARAMS[ip6ifaceid]}"
    local configure_network="${PARAMS[configure_network]}" ra_slaac="${PARAMS[ra_slaac]}"
    local -a list_ra_flags=() list_ntp=() list_dp_option=() list_dns_interface=()
    local each_ra_flag each_ntp each_dhcp_option each_dns_interface
    _valid_ipv4 "$dp_ipaddr" && _valid_uint "$dp_ipmask" 1 32 || return 2

    [[ "$configure_network" == 0 || "$configure_network" == 1 ]] || return 2
    [[ -z "$ra_slaac" || "$ra_slaac" == 0 || "$ra_slaac" == 1 ]] || return 2
    # Both modes require an existing logical interface; DHCP-only does not touch network.
    [[ $(fu get "network.$if_name") == interface ]] || return 2
    # /etc/config/dhcp
    _uci_ensure_type "dhcp.$if_name" dhcp || return $?
    fu set "dhcp.${if_name}.interface=${if_name}" || return $?
    fu set "dhcp.${if_name}.force=${dp_force}" || return $?
    fu set "dhcp.${if_name}.start=${dp_start}" || return $?
    fu set "dhcp.${if_name}.limit=${dp_limit}" || return $?
    fu set "dhcp.${if_name}.leasetime=${dp_leasetime}" || return $?
    fu set "dhcp.${if_name}.ra=${dpv6_ra}" || return $?
    fu set "dhcp.${if_name}.dhcpv6=${dhcpv6}" || return $?
    fu set "dhcp.${if_name}.ndp=${ndp}" || return $?
    fu set "dhcp.${if_name}.ra_default=${ra_default}" || return $?
    if [[ -n "$ra_slaac" ]]; then
        fu set "dhcp.${if_name}.ra_slaac=$ra_slaac" || return $?
    fi
    _uci_optional delete "dhcp.${if_name}.dns" || return $?
    fu add_list "dhcp.${if_name}.dns=::ffff:${dp_ipaddr}" || return $?
    if [ -n "${dp_ignore}" ]; then
        fu set "dhcp.${if_name}.ignore=${dp_ignore}" || return $?
    fi
    if [ -n "${dns_service}" ]; then
        fu set "dhcp.${if_name}.dns_service=${dns_service}" || return $?
    fi
    if [ -n "${dpv6_master}" ]; then
        fu set "dhcp.${if_name}.master=${dpv6_master}" || return $?
    fi

    _uci_optional delete "dhcp.${if_name}.ra_flags" || return $?
    IFS=';' read -ra list_ra_flags <<< "${ra_flags}"
    for each_ra_flag in "${list_ra_flags[@]}"; do
        fu add_list "dhcp.${if_name}.ra_flags=${each_ra_flag}" || return $?
    done
    _uci_optional delete "dhcp.${if_name}.ntp" || return $?
    IFS=';' read -ra list_ntp <<< "${ntp}"
    for each_ntp in "${list_ntp[@]}"; do
        fu add_list "dhcp.${if_name}.ntp=${each_ntp}" || return $?
    done
    if [ -n "${dp_option}" ]; then
        _uci_optional delete "dhcp.${if_name}.dhcp_option" || return $?
        IFS=';' read -ra list_dp_option <<< "${dp_option}"
        for each_dhcp_option in "${list_dp_option[@]}"; do
            fu add_list "dhcp.${if_name}.dhcp_option=${each_dhcp_option}" || return $?
        done
    fi
    fu commit "dhcp" || return $?
    [[ "$configure_network" == 1 ]] || return 0

    # /etc/config/network
    fu set "network.${if_name}.device=${if_device}" || return $?
    _uci_optional delete "network.${if_name}.ipaddr" || return $?
    fu add_list "network.${if_name}.ipaddr=${dp_ipaddr}/${dp_ipmask}" || return $?
    if [ -n "${peerdns}" ]; then
        fu set "network.${if_name}.peerdns=${peerdns}" || return $?
    fi
    if [ -n "${ip6ifaceid}" ]; then
        fu set "network.${if_name}.ip6ifaceid=${ip6ifaceid}" || return $?
    fi
    if [ -n "${dns_interface}" ]; then
        _uci_optional delete "network.${if_name}.dns" || return $?
        IFS=';' read -ra list_dns_interface <<< "${dns_interface}"
        for each_dns_interface in "${list_dns_interface[@]}"; do
            fu add_list "network.${if_name}.dns=${each_dns_interface}" || return $?
        done
    fi
    fu commit "network" || return $?
}

source_network_lan_dns_address() {
    # 复用 LAN 二层设备，/32 避免额外的同网段路由；DHCP 只由原 lan 节管理。
    local configured primary prefix block_size primary_num dns_num network broadcast dns_ip address
    local pending config type proto device zone
    local -a addresses=() octets=() keep=()
    local ipv4_cidr_re='^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})/([0-9]{1,2})$'
    [[ $# -le 1 ]] || return 2
    if [[ $# == 1 ]]; then
        configured=$1
    else
        configured=$(fu get network.lan.ipaddr) || return $?
    fi
    read -r -a addresses <<< "$configured"
    primary="${addresses[0]:-}"
    if [[ ! "$primary" =~ $ipv4_cidr_re ]]; then
        echo 'ERROR: LAN 首地址必须是 IPv4/CIDR。' >&2
        return 2
    fi
    octets=("${BASH_REMATCH[@]:1:4}")
    prefix=$((10#${BASH_REMATCH[5]}))
    local i
    for i in 0 1 2 3; do
        octets[i]=$((10#${octets[i]}))
        (( octets[i] <= 255 )) || { echo 'ERROR: LAN IPv4 无效。' >&2; return 2; }
    done
    (( prefix >= 1 && prefix <= 30 )) || {
        echo 'ERROR: 独立 .53 要求 LAN 前缀为 1–30。' >&2; return 2;
    }
    # 采用乘除计算网络边界，避免位移符与 heredoc 高亮混淆。
    primary_num=$(( ((octets[0] * 256 + octets[1]) * 256 + octets[2]) * 256 + octets[3] ))
    block_size=$(( 2 ** (32 - prefix) ))
    network=$(( primary_num / block_size * block_size ))
    broadcast=$(( network + block_size - 1 ))
    dns_num=$(( primary_num / 256 * 256 + 53 ))
    if (( primary_num == network || primary_num == broadcast ||
          dns_num <= network || dns_num >= broadcast )); then
        echo 'ERROR: LAN 主地址或候选 .53 不是同子网的可用主机地址。' >&2
        return 2
    fi
    printf -v dns_ip '%s.%s.%s.53' "${octets[0]}" "${octets[1]}" "${octets[2]}"
    (( primary_num != dns_num )) || {
        echo 'ERROR: LAN 主地址不能与独立 dns_local 的 .53 重合。' >&2; return 2;
    }
    [[ $# == 0 ]] || return 0  # 传入 CIDR 时只预检，不读取或写入 UCI。
    # 拒绝混合提交其他未提交配置，并在写入前检查接口所有权、DHCP 与 LAN 区域。
    for config in network firewall dhcp; do
        pending=$(fu changes "$config") || return $?
        [[ -z "$pending" ]] || { printf 'ERROR: %s 有未提交修改，停止 .53 部署。\n' "$config" >&2; return 1; }
    done
    type=$(_uci_read_optional network.dns_local) || return $?
    if [[ -n "$type" ]]; then
        proto=$(_uci_read_optional network.dns_local.proto) || return $?
        device=$(_uci_read_optional network.dns_local.device) || return $?
        [[ "$type" == interface && "$proto" == static && "$device" == @lan ]] || {
            echo 'ERROR: dns_local 已有其他用途，拒绝覆盖。' >&2; return 1;
        }
    fi
    type=$(_uci_read_optional dhcp.dns_local) || return $?
    [[ -z "$type" ]] || {
        echo 'ERROR: 存在 dhcp.dns_local；共用 LAN 设备不能另建 DHCP/ignore 节，请先确认迁移。' >&2; return 1;
    }
    zone=$(find_section_id --namespace firewall --section zone --option name --value lan) || return $?
    [[ -n "$zone" ]] || return 1
    # 迁移此前追加到 lan 的 .53；保留主地址和所有其他地址的顺序。
    for address in "${addresses[@]}"; do
        [[ "${address%/*}" == "$dns_ip" ]] || keep+=("$address")
    done
    _uci_ensure_type network.dns_local interface || return $?
    _uci_set_if_changed network.dns_local.proto=static || return $?
    _uci_set_if_changed network.dns_local.device=@lan || return $?
    _uci_set_if_changed "network.dns_local.ipaddr=$dns_ip/32" || return $?
    _uci_delete_if_present network.dns_local.netmask || return $?
    _uci_delete_if_present network.dns_local.disabled || return $?
    _uci_delete_if_present network.dns_local.auto || return $?
    if (( ${#keep[@]} != ${#addresses[@]} )); then
        _uci_replace_list_if_changed network.lan.ipaddr "${keep[@]}" || return $?
    fi
    _uci_commit_if_pending network || return $?
    add_interface_to_firewall_zone --zone lan --interface dns_local || return $?
    printf '独立 dns_local：%s/32，device=@lan，zone=lan；DHCP 通告不变。\n' "$dns_ip"
}


fixture_lan() {
    for package in network dhcp firewall; do new_config "$package"; done
    fu set network.lan=interface
    fu set network.lan.proto=static
    fu set network.lan.device=br-lan
    fu add_list network.lan.ipaddr=192.168.1.1/24
    fu set firewall.lan=zone
    fu set firewall.lan.name=lan
    fu add_list firewall.lan.network=lan
    fu commit network
    fu commit firewall
}

configure_lan_dhcp() {
    source_network_interface_dhcp --dp_ipaddr 192.168.1.1 --dp_ipmask 24 \
        --dp_start 100 --dp_limit 50 --dp_ignore 0 --dp_option '6,192.168.1.1' \
        --ntp ntp.ntsc.ac.cn
}

network_interface_dhcp() {
    fixture_lan
    configure_lan_dhcp
    expect network.lan.ipaddr 192.168.1.1/24
    expect dhcp.lan.interface lan
    expect dhcp.lan.force 1
    expect dhcp.lan.ignore 0
    expect dhcp.lan.start 100
    expect dhcp.lan.limit 50
    expect dhcp.lan.leasetime 24h
    expect dhcp.lan.dhcp_option '6,192.168.1.1'
    expect dhcp.lan.dns ::ffff:192.168.1.1
    expect dhcp.lan.ra server
    expect dhcp.lan.dhcpv6 server
    expect dhcp.lan.ndp hybrid
    expect dhcp.lan.ra_flags 'managed-config other-config'
    expect dhcp.lan.ntp ntp.ntsc.ac.cn
    # Compose an independently configured static interface with DHCP-only options.
    source_network_interface_static lan br-lan 192.168.1.1/24 192.0.2.53 64 ::1
    fu add_list network.lan.ipaddr=192.168.1.2/24
    fu commit network
    source_network_interface_dhcp --configure_network 0 --dp_ipaddr 192.168.1.1 \
        --dp_ignore 0 --dp_option '6,192.168.1.1' --ra_slaac 1
    expect network.lan.ipaddr '192.168.1.1/24 192.168.1.2/24'
    expect network.lan.dns 192.0.2.53
    expect network.lan.ip6assign 64
    expect network.lan.ip6ifaceid ::1
    expect dhcp.lan.ra_slaac 1
    # Existing runtime DHCP Step covers lease acquisition; this is configuration only.
}

network_lan_dns_address() {
    fixture_lan
    source_network_lan_dns_address
    expect network.dns_local.ipaddr 192.168.1.53/32
    expect network.dns_local.device @lan
    expect network.dns_local.proto static
    expect network.lan.ipaddr 192.168.1.1/24
    expect firewall.lan.network 'lan dns_local'
    expect_missing dhcp.dns_local
}

source_network_wireless_delete() {
    echo -e "========== network_wireless_delete =========="
    local -A PARAMS=(
        [radio]="radio0"
    )
    _PARAMS_args "$@" || return $?
    local radio="${PARAMS[radio]}"
    # /etc/config/wireless
    # uci del wireless."default_${radio}"
    _uci_optional delete "wireless.${radio}" || return $?
    fu commit "wireless" || return $?
}

source_etc_wireless_enable() {
    echo -e "========== etc_wireless_enable =========="
    local -A PARAMS=(
        [radio]="wifinet0"
    )
    _PARAMS_args "$@" || return $?
    local radio="${PARAMS[radio]}"
    # /etc/config/wireless
    _uci_optional delete "wireless.${radio}.disabled" || return $?
    _uci_optional delete "wireless.default_${radio}.disabled" || return $?
    fu commit "wireless" || return $?
}

source_etc_wireless_disable() {
    echo -e "========== etc_wireless_disable =========="
    local -A PARAMS=(
        [radio]="wifinet0"
    )
    _PARAMS_args "$@" || return $?
    local radio="${PARAMS[radio]}"
    # /etc/config/wireless
    fu set "wireless.${radio}.disabled=1" || return $?
    fu set "wireless.default_${radio}.disabled=1" || return $?
    fu commit "wireless" || return $?
}

source_network_firewall_rule_allowlocal() {
    printf '========== network_firewall_rule_allowlocal ==========\n'
    local sections id name rule='' value key listing item
    local -a duplicates=()
    sections=$(_uci_sections firewall rule) || return $?
    while IFS= read -r id; do
        [[ -n "$id" ]] || continue
        name=$(_uci_optional get "firewall.$id.name") || return $?
        [[ "$name" == Allow-Local ]] || continue
        # 同名但已被用户改写的规则不当作本脚本拥有的旧规则。
        for key in src target src_ip; do
            value=$(_uci_optional get "firewall.$id.$key") || return $?
            case "$key:$value" in
                src:wan|target:ACCEPT|src_ip:192.168.0.0/16) ;;
                *) printf 'ERROR: 同名 Allow-Local 规则内容不同，停止。\n' >&2; return 1 ;;
            esac
        done
        listing=$(fu -X show "firewall.$id") || return $?
        while IFS='=' read -r key value; do
            item=${key#"firewall.$id"}
            case "$item" in
                ''|.name|.src|.target|.src_ip) ;;
                *) printf 'ERROR: Allow-Local 含自定义选项，停止。\n' >&2; return 1 ;;
            esac
        done <<< "$listing"
        if [[ -z "$rule" ]]; then rule=$id; else duplicates+=("$id"); fi
    done <<< "$sections"
    if [[ -z "$rule" ]]; then
        rule=$(fu add firewall rule) || return $?
        [[ -n "$rule" ]] || return 1
    fi
    fu set "firewall.$rule.name=Allow-Local" || return $?
    fu set "firewall.$rule.src=wan" || return $?
    _uci_optional delete "firewall.$rule.src_ip" || return $?
    fu add_list "firewall.$rule.src_ip=192.168.0.0/16" || return $?
    fu set "firewall.$rule.target=ACCEPT" || return $?
    for id in "${duplicates[@]}"; do
        fu delete "firewall.$id" || return $?
    done
    fu commit firewall || return $?
}

source_system_general_timesync() {
    echo -e "========== system_general_timesync =========="
    local DEVICE_MODEL=openwrt-ci
    local -A PARAMS=(
        [server]="ntp.ntsc.ac.cn"
    )
    _PARAMS_args "$@" || return $?
    local server="${PARAMS[server]}"
    # /etc/config/system
    fu set "system.@system[0].zonename=UTC" || return $?
    fu set "system.@system[0].timezone=UTC0" || return $?
    fu set "system.@system[0].log_proto=udp" || return $?
    fu set "system.@system[0].conloglevel=8" || return $?
    fu set "system.@system[0].cronloglevel=5" || return $?
    fu set "system.@system[0].hostname=${DEVICE_MODEL}" || return $?
    _uci_optional delete "system.ntp.enabled" || return $?
    _uci_optional delete "system.ntp.enable_server" || return $?
    fu set "system.ntp.use_dhcp=0" || return $?
    _uci_optional delete "system.ntp.server" || return $?
    fu add_list "system.ntp.server=${server}" || return $?
    fu commit "system" || return $?
}

source_network_firewall_zones() {
    printf '========== network_firewall_zones ==========\n'
    local lan_zone wan_zone
    lan_zone=$(find_section_id --namespace firewall --section zone --option name --value lan) || return $?
    wan_zone=$(find_section_id --namespace firewall --section zone --option name --value wan) || return $?
    _uci_optional delete 'firewall.@defaults[0].syn_flood' || return $?
    fu set 'firewall.@defaults[0].synflood_protect=1' || return $?
    fu set 'firewall.@defaults[0].flow_offloading=1' || return $?
    fu set 'firewall.@defaults[0].flow_offloading_hw=0' || return $?
    fu set "firewall.${lan_zone}.mtu_fix=1" || return $?
    fu set "firewall.${wan_zone}.mtu_fix=1" || return $?
    fu commit firewall || return $?
    # 网络重建函数可能未调用；区域归属在这里独立补齐，保留原有成员。
    add_interface_to_firewall_zone --zone lan --interface lan || return $?
    add_interface_to_firewall_zone --zone wan --interface wan || return $?
    add_interface_to_firewall_zone --zone wan --interface wan6 || return $?
}

source_network_globals_ula() {
    echo -e "========== network_globals_ula =========="
    local -A PARAMS=(
        [ula_prefix]=""
        [packet_steering]="2"
    )
    _PARAMS_args "$@" || return $?
    local ula_prefix="${PARAMS[ula_prefix]}"
    local packet_steering="${PARAMS[packet_steering]}"
    if [ -n "$ula_prefix" ]; then
        fu set "network.globals.ula_prefix=${ula_prefix}" || return $?
    else
        _uci_optional delete "network.globals.ula_prefix" || return $?
    fi
    fu set "network.globals.packet_steering=${packet_steering}" || return $?
    # /etc/config/network
    fu commit "network" || return $?
}

source_network_interface_wan() {
    echo -e "========== network_interface_wan =========="
    local -A PARAMS=(
        [if_name]="wan"
        [if_device]="wan"
    )
    _PARAMS_args "$@" || return $?
    local if_name="${PARAMS[if_name]}"
    local if_device="${PARAMS[if_device]}"
    # /etc/config/network
    fu set "network.${if_name}=interface" || return $?
    fu set "network.${if_name}.proto=dhcp" || return $?
    fu set "network.${if_name}.device=${if_device}" || return $?
    fu set "network.${if_name}.force_link=1" || return $?
    fu set "network.${if_name}.peerdns=0" || return $?
    _uci_optional delete "network.${if_name}.dns" || return $?
    fu add_list "network.${if_name}.dns=127.0.0.1" || return $?
    # uci add_list network."${if_name}".dns='223.5.5.5'
    fu set "network.${if_name}.delegate=0" || return $?
    fu commit "network" || return $?
    # /etc/config/firewall
    add_interface_to_firewall_zone --zone "wan" --interface "${if_name}" || return $?
}

source_network_interface_wan6() {
    echo -e "========== network_interface_wan6 =========="
    local -A PARAMS=(
        [if_name]="wan6"
        [if_device]="wan"
        [prefix_len]="auto"
        [assign_mode]="random"
    )
    _PARAMS_args "$@" || return $?
    local if_name="${PARAMS[if_name]}"
    local if_device="${PARAMS[if_device]}"
    local prefix_len="${PARAMS[prefix_len]}"
    local assign_mode="${PARAMS[assign_mode]}"
    # /etc/config/dhcp
    fu set "dhcp.${if_name}=dhcp" || return $?
    fu set "dhcp.${if_name}.interface=${if_name}" || return $?
    fu set "dhcp.${if_name}.ignore=1" || return $?
    fu set "dhcp.${if_name}.master=1" || return $?
    fu set "dhcp.${if_name}.ra=hybrid" || return $?
    fu set "dhcp.${if_name}.dhcpv6=hybrid" || return $?
    fu set "dhcp.${if_name}.ndp=hybrid" || return $?
    fu commit "dhcp" || return $?
    # /etc/config/network
    fu set "network.${if_name}=interface" || return $?
    fu set "network.${if_name}.proto=dhcpv6" || return $?
    fu set "network.${if_name}.device=${if_device}" || return $?
    fu set "network.${if_name}.force_link=1" || return $?
    fu set "network.${if_name}.reqaddress=try" || return $?
    fu set "network.${if_name}.reqprefix=${prefix_len}" || return $?
    # uci set network.wan6.ip6assign='64'
    _uci_optional delete "network.${if_name}.ip6assign" || return $?
    fu set "network.${if_name}.ip6ifaceid=${assign_mode}" || return $?
    fu set "network.${if_name}.peerdns=0" || return $?
    _uci_optional delete "network.${if_name}.dns" || return $?
    fu add_list "network.${if_name}.dns=::1" || return $?
    # uci add_list network."${if_name}".dns='::ffff:223.5.5.5'
    fu commit "network" || return $?
    # /etc/config/firewall
    add_interface_to_firewall_zone --zone "wan" --interface "${if_name}" || return $?
}

source_network_interface_pppoe() {
    echo -e "========== network_interface_pppoe =========="
    local -A PARAMS=(
        [if_name]="pppoe"
        [if_device]="wan"
    )
    _PARAMS_args "$@" || return $?
    local if_name="${PARAMS[if_name]}"
    local if_device="${PARAMS[if_device]}"
    # /etc/config/network
    fu set "network.${if_name}=interface" || return $?
    fu set "network.${if_name}.proto=pppoe" || return $?
    fu set "network.${if_name}.device=${if_device}" || return $?
    fu set "network.${if_name}.force_link=1" || return $?
    fu set "network.${if_name}.disabled=1" || return $?
    fu set "network.${if_name}.auto=0" || return $?
    fu set "network.${if_name}.ipv6=1" || return $?
    fu set "network.${if_name}.keepalive=2 5" || return $?
    fu set "network.${if_name}.peerdns=0" || return $?
    _uci_optional delete "network.${if_name}.dns" || return $?
    fu add_list "network.${if_name}.dns=127.0.0.1" || return $?
    fu commit "network" || return $?
    # /etc/config/firewall
    add_interface_to_firewall_zone --zone "wan" --interface "${if_name}" || return $?
}

source_network_wireless_ap() {
    echo -e "========== network_wireless_ap =========="
    local -A PARAMS=(
        [wifinet]="wifinet0"
        [mode]="ap"
        [wifi_device]="radio0"
        [network]="lan"
        [country]=""
        [channel]=""
        [ssid]=""
        [encryption]="psk2+ccmp"
        [password]=""
        [isolate]="0"
        [cell_density]=""
        [rea_ddl]="20000"
        [proxy_arp]="0"
    )
    _PARAMS_args "$@" || return $?
    local wifinet="${PARAMS[wifinet]}"
    local mode="${PARAMS[mode]}"
    local wifi_device="${PARAMS[wifi_device]}"
    local network="${PARAMS[network]}"
    local country="${PARAMS[country]}"
    local channel="${PARAMS[channel]}"
    local ssid="${PARAMS[ssid]}"
    local encryption="${PARAMS[encryption]}"
    local password="${PARAMS[password]}"
    local isolate="${PARAMS[isolate]}"
    local cell_density="${PARAMS[cell_density]}"
    local rea_ddl="${PARAMS[rea_ddl]}"
    local proxy_arp="${PARAMS[proxy_arp]}"
    local nas_id=ci-nas
    [[ -n "$ssid" && ${#password} -ge 8 ]] || return 2
    # Radio owns its defaults. Keep explicit legacy AP radio overrides, never implicit ones.
    [[ $(fu get "wireless.$wifi_device") == wifi-device && "$mode" == ap ]] || return 2
    [[ -z "$country" || "$country" =~ ^([A-Z]{2}|00)$ ]] || return 2
    [[ -z "$cell_density" ]] || _valid_uint "$cell_density" 0 3 || return 2
    local current
    current=$(_uci_read_optional "wireless.$wifinet.mode") || return $?
    [[ -z "$current" || "$current" == ap ]] || return 2
    _uci_ensure_type "wireless.$wifinet" wifi-iface || return $?
    [[ -z "$channel" ]] || _uci_set_if_changed "wireless.$wifi_device.channel=$channel" || return $?
    [[ -z "$country" ]] || _uci_set_if_changed "wireless.$wifi_device.country=$country" || return $?
    [[ -z "$cell_density" ]] || _uci_set_if_changed "wireless.$wifi_device.cell_density=$cell_density" || return $?
    _uci_optional delete "wireless.${wifinet}.disabled" || return $?
    fu set "wireless.${wifinet}.mode=${mode}" || return $?
    fu set "wireless.${wifinet}.device=${wifi_device}" || return $?
    fu set "wireless.${wifinet}.network=${network}" || return $?
    fu set "wireless.${wifinet}.ssid=${ssid}" || return $?
    fu set "wireless.${wifinet}.encryption=${encryption}" || return $?
    fu set "wireless.${wifinet}.key=${password}" >/dev/null 2>&1 || { echo "Synthetic wireless key write failed" >&2; return 1; }
    fu set "wireless.${wifinet}.isolate=${isolate}" || return $?
    fu set "wireless.${wifinet}.ieee80211k=1" || return $?
    fu set "wireless.${wifinet}.bss_transition=1" || return $?
    fu set "wireless.${wifinet}.time_advertisement=2" || return $?
    fu set "wireless.${wifinet}.time_zone=UTC0" || return $?
    fu set "wireless.${wifinet}.wnm_sleep_mode=1" || return $?
    fu set "wireless.${wifinet}.wnm_sleep_mode_no_keys=1" || return $?
    fu set "wireless.${wifinet}.ieee80211r=1" || return $?
    fu set "wireless.${wifinet}.nasid=${nas_id}" || return $?
    fu set "wireless.${wifinet}.reassociation_deadline=${rea_ddl}" || return $?
    fu set "wireless.${wifinet}.ft_over_ds=0" || return $?
    fu set "wireless.${wifinet}.ft_psk_generate_local=1" || return $?
    fu set "wireless.${wifinet}.pmk_r1_push=1" || return $?
    fu set "wireless.${wifinet}.ieee80211w=1" || return $?
    fu set "wireless.${wifinet}.ocv=2" || return $?
    fu set "wireless.${wifinet}.proxy_arp=${proxy_arp}" || return $?
    fu commit "wireless" || return $?
}

source_etc_system_led() {
    printf '========== etc_system_led ==========\n'
    local -A PARAMS=([delete]=false [create]=false)
    _PARAMS_args "$@" || return $?
    local sections section new_section i old_name old_path
    local -a ids=() names=() paths=()
    sections=$(_uci_sections system led) || return $?
    while IFS= read -r section; do
        [[ -n "$section" ]] || continue
        ids+=("$section")
        old_name=$(_uci_optional get "system.$section.name") || return $?
        old_path=$(_uci_optional get "system.$section.sysfs") || return $?
        names+=("$old_name")
        paths+=("$old_path")
    done <<< "$sections"
    if [[ "${PARAMS[delete]}" == true ]]; then
        for section in "${ids[@]}"; do fu delete "system.$section" || return $?; done
    fi
    if [[ "${PARAMS[create]}" == true ]]; then
        for ((i=0; i<${#ids[@]}; i++)); do
            new_section=$(fu add system led) || return $?
            [[ -n "$new_section" ]] || return 1
            fu set "system.$new_section.name=${names[i]}" || return $?
            fu set "system.$new_section.sysfs=${paths[i]}" || return $?
            fu set "system.$new_section.trigger=none" || return $?
            fu set "system.$new_section.default=0" || return $?
        done
    fi
    fu commit system || return $?
    # No live LED service restart in a fixture.
}

generate_wifi_fixture() {
    cat > "$work/wifi.sh" <<'CI_SCRIPT'
#!/bin/bash
# CI configuration preview: definitions only; not installed, scheduled or executed.
# 待确认：设备无线节名；歧义：radio 可为 wifi-device 或 wifi-iface。
# 研究/优化：保持现有阈值；风险：修改无线状态；验证：参数、节类型和 UCI 返回码。
update_wifi_status() {
    local radio=wifinet0 action=disable threshold_seconds=300 uptime_seconds type listing key value target disabled
    local -a targets=()
    while (( $# )); do
        case "$1" in
            -r|--radio|-a|--action|-t|--threshold)
                [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || { printf 'ERROR: invalid option or missing value\n' >&2; return 2; }
                case "$1" in
                    -r|--radio) radio=$2 ;;
                    -a|--action) action=$2 ;;
                    -t|--threshold) threshold_seconds=$2 ;;
                esac
                shift 2 ;;
            *) printf 'ERROR: invalid option or missing value\n' >&2; return 2 ;;
        esac
    done
    [[ "$radio" =~ ^[a-zA-Z0-9_]+$ && ( "$action" == enable || "$action" == disable ) ]] || return 2
    [[ "$threshold_seconds" =~ ^[0-9]{1,10}$ ]] && (( 10#$threshold_seconds <= 2147483647 )) || return 2
    threshold_seconds=$((10#$threshold_seconds))
    uptime_seconds=$(cut -d. -f1 /proc/uptime) || return $?
    [[ "$uptime_seconds" =~ ^[0-9]+$ ]] || return 1
    if (( uptime_seconds < threshold_seconds )); then
        printf '开机时间未达到 %s 秒，跳过。\n' "$threshold_seconds"
        return 0
    fi
    type=$(uci get "wireless.$radio") || return $?
    [[ "$type" == wifi-device || "$type" == wifi-iface ]] || return 2
    targets=("$radio")
    if [[ "$type" == wifi-device ]]; then
        listing=$(uci -X show wireless) || return $?
        while IFS='=' read -r key value; do
            if [[ "$key" == "wireless.default_$radio" && "$value" == wifi-iface ]]; then
                targets+=("default_$radio")
            fi
        done <<< "$listing"
    fi
    disabled=1
    [[ "$action" != enable ]] || disabled=0
    for target in "${targets[@]}"; do
        uci set "wireless.$target.disabled=$disabled" || return $?
    done
    uci commit wireless || return $?
    wifi || return $?
    printf 'WiFi %s 已执行 %s。\n' "$radio" "$action"
}
CI_SCRIPT
    bash -n "$work/wifi.sh"
}

generate_reboot_fixture() {
    cat > "$work/reboot.sh" <<'CI_SCRIPT'
#!/bin/bash
# CI configuration preview: definitions only; not installed, scheduled or executed.
# 待确认：设备运行时间；歧义：仅辅助定时重启阈值；研究/优化：无新增策略。
# 风险：触发重启；验证：参数缺值、未知参数、十进制整数和阈值边界。
check_and_reboot() {
    local threshold_seconds=3600 current_uptime
    while (( $# )); do
        case "$1" in
            -t|--threshold)
                [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || return 2
                threshold_seconds=$2
                shift 2 ;;
            *) printf 'ERROR: invalid option or missing value\n' >&2; return 2 ;;
        esac
    done
    [[ "$threshold_seconds" =~ ^[0-9]{1,10}$ ]] && (( 10#$threshold_seconds <= 2147483647 )) || return 2
    threshold_seconds=$((10#$threshold_seconds))
    current_uptime=$(cut -d. -f1 /proc/uptime) || return $?
    [[ "$current_uptime" =~ ^[0-9]+$ ]] || return 1
    if (( current_uptime >= threshold_seconds )); then
        printf '开机时间达到 %s 秒，重启。\n' "$threshold_seconds"
        sync || return $?
        reboot || return $?
    else
        printf '开机时间未达到 %s 秒，跳过重启。\n' "$threshold_seconds"
    fi
}
CI_SCRIPT
    bash -n "$work/reboot.sh"
}

generate_led_fixture() {
    cat > "$work/led.sh" <<'CI_SCRIPT'
#!/bin/bash
# Synthetic LED configuration only; no actual LED or service action.
# Verify UCI create/update and script permissions inside the fixture.
generated_led_main() {
    local listing section
    listing=$(fu -X show system) || return $?
    if [[ "$listing" != *'=led'* ]]; then
        section=$(fu add system led) || return $?
        [[ -n "$section" ]] || return 1
        fu set "system.$section.name=ci-status" || return $?
        fu set "system.$section.sysfs=ci:status" || return $?
        fu set "system.$section.trigger=none" || return $?
    else
        section='@led[0]'
    fi
    fu set "system.$section.default=0" || return $?
    fu commit system || return $?
    # No hardware action.
}
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then generated_led_main "$@"; fi
CI_SCRIPT
    chmod 0700 "$work/led.sh"
    bash -n "$work/led.sh"
}

generate_ipv6_fixture() {
    cat > "$work/ipv6.sh" <<'CI_SCRIPT'
#!/bin/bash
# CI configuration preview: definitions only; not installed, scheduled or executed.
monitor_ipv6_gateway() {
    local device=eth1 interface=wan6
    local routes count gateway
    while (( $# )); do
        case "$1" in
            --device|--interface)
                [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || return 2
                case "$1" in --device) device=$2 ;; --interface) interface=$2 ;; esac
                shift 2 ;;
            *) printf 'ERROR: invalid option or missing value\n' >&2; return 2 ;;
        esac
    done
    [[ "$device" =~ ^[a-zA-Z0-9_.:-]+$ && ${#device} -le 15 && "$interface" =~ ^[a-zA-Z0-9_]+$ ]] || return 2
    routes=$(ip -6 route show dev "$device") || return $?
    count=$(awk '/from/ && /::\/64/ {n++} END {print n+0}' <<< "$routes") || return $?
    if (( count <= 1 )); then
        gateway=$(awk '$1 == "default" {for (i=1;i<NF;i++) if ($i=="via") {print $(i+1); exit}}' <<< "$routes") || return $?
        if [[ -z "$gateway" ]]; then
            printf '未找到默认路由下一跳，跳过。\n'
            return 0
        fi
        # -I 同时限定出接口并支持 fe80:: 链路本地下一跳。
        if ping6 -I "$device" -c 2 -W 2 "$gateway" >/dev/null 2>&1; then return 0; fi
    fi
    ifdown "$interface" || return $?
    sleep 1 || return $?
    ifup "$interface" || return $?
}
CI_SCRIPT
    bash -n "$work/ipv6.sh"
}

# All new tests below use synthetic UCI or explicitly replaced action functions.
fixture_wireless() {
    new_config wireless
    fu set wireless.radio0=wifi-device
    fu set wireless.default_radio0=wifi-iface
    fu set wireless.default_radio0.device=radio0
    fu set wireless.unrelated=wifi-iface
    fu set wireless.unrelated.disabled=0
    fu commit wireless
}
network_wireless_delete() {
    fixture_wireless
    source_network_wireless_delete --radio default_radio0
    expect_missing wireless.default_radio0
    expect wireless.radio0 wifi-device
    expect wireless.unrelated.disabled 0
}
etc_wireless_enable() {
    fixture_wireless
    fu set wireless.radio0.disabled=1
    fu set wireless.default_radio0.disabled=1
    source_etc_wireless_enable --radio radio0
    for section in radio0 default_radio0; do
        expect_missing "wireless.$section.disabled"
    done
    expect wireless.unrelated.disabled 0
}
etc_wireless_disable() {
    fixture_wireless
    source_etc_wireless_disable --radio radio0
    expect wireless.radio0.disabled 1
    expect wireless.default_radio0.disabled 1
    expect wireless.unrelated.disabled 0
}
network_wireless_ap() {
    fixture_wireless
    source_network_wireless_radio radio0 5g 36 HE80 00 1
    local test_psk
    # Synthetic fixture only, not a real wireless credential.
    printf -v test_psk '%04x' "$RANDOM" "$RANDOM" "$RANDOM" "$RANDOM" \
        "$RANDOM" "$RANDOM" "$RANDOM" "$RANDOM"
    [[ ${#test_psk} == 32 ]]
    source_network_wireless_ap --wifinet ci_ap --ssid openwrt-ci-fixture --password "$test_psk"
    expect wireless.ci_ap.ssid openwrt-ci-fixture
    # Do not print the synthetic key, even on assertion failure.
    [[ $(fu get wireless.ci_ap.key) == "$test_psk" ]]
    expect wireless.ci_ap.device radio0
    expect wireless.ci_ap.mode ap
    expect wireless.ci_ap.network lan
    expect wireless.ci_ap.encryption psk2+ccmp
    expect wireless.ci_ap.ieee80211k 1
    expect wireless.ci_ap.ieee80211r 1
    expect wireless.ci_ap.bss_transition 1
    expect wireless.ci_ap.nasid ci-nas
    expect wireless.radio0.band 5g
    expect wireless.radio0.channel 36
    expect wireless.radio0.htmode HE80
    expect wireless.radio0.country 00
    expect wireless.radio0.cell_density 1
    expect wireless.unrelated.disabled 0
}
network_firewall_rule_allowlocal() {
    new_config firewall
    source_network_firewall_rule_allowlocal
    local id
    id=$(find_section_id --namespace firewall --section rule --option name --value Allow-Local)
    expect "firewall.$id.src" wan
    expect "firewall.$id.src_ip" 192.168.0.0/16
    expect "firewall.$id.target" ACCEPT
    # Broad WAN rule is displayed in the synthetic fixture only, never applied.
}
etc_led() {
    new_config system
    generate_led_fixture
    # Generated source is our fixture-only derivative, not the original device script.
    source "$work/led.sh"
    generated_led_main
    local id
    id=$(find_section_id --namespace system --section led --option name --value ci-status)
    expect "system.$id.sysfs" ci:status
    expect "system.$id.default" 0
    [[ $(_uci_sections system led | wc -l) == 1 ]]
}
etc_system_led() {
    new_config system
    fu set system.fixture=led
    fu set system.fixture.name=ci-status
    fu set system.fixture.sysfs=ci:status
    fu commit system
    source_etc_system_led --delete true --create true
    local id
    id=$(find_section_id --namespace system --section led --option name --value ci-status)
    expect "system.$id.sysfs" ci:status
    expect "system.$id.trigger" none
    expect "system.$id.default" 0
}
etc_wifi_sh() {
    generate_wifi_fixture
    # Display-only source definitions; no runtime actions.
}
etc_reboot_sh() {
    generate_reboot_fixture
    # Display-only source definitions; no runtime actions.
}
create_ipv6_gw_monitor() {
    generate_ipv6_fixture
    # Display-only source definitions; no runtime actions.
}
etc_config_docker() {
    new_config dockerd
    fu set dockerd.globals=globals
    fu set dockerd.globals.remote_endpoint=0
    fu set dockerd.globals.data_root=/var/lib/docker
    fu set dockerd.globals.iptables=1
    fu set dockerd.globals.ip6tables=1
    fu commit dockerd
    # Safe adapted fixture, not an instruction to change the live daemon.
    # The fixture is wholly synthetic; write its final JSON directly.
    printf '%s\n' '{"debug":false,"iptables":true,"ip6tables":true}' > "$work/daemon.json"
    expect dockerd.globals.remote_endpoint 0
    expect dockerd.globals.data_root /var/lib/docker
    expect dockerd.globals.iptables 1
    expect dockerd.globals.ip6tables 1
}

etc_chrony() {
    # Extracted source templates; no real /etc write, daemon start, clock change or network request.
    cat > "$work/chrony.conf" <<'CHRONY_CONF'
confdir /var/etc/chrony.d
sourcedir /var/run/chrony-dhcp
stratumweight 0.020
reselectdist 0.005
maxclockerror 20
maxupdateskew 20
refresh 3600
clientloglimit 524288
driftfile /var/run/chrony/drift interval 3600
CHRONY_CONF
    cat > "$work/config/chrony" <<'CHRONY_UCI'
config server 'ntsc'
        option disabled '0'
        option nts '0'
        option xleave '0'
        option hostname 'ntp.ntsc.ac.cn'
        option iburst '1'
        option prefer '1'
        option minpoll '6'
        option maxpoll '9'
        option maxdelay '0.800'
        option minsamples '8'
        option maxsamples '32'

config pool 'pool'
        option disabled '0'
        option nts '0'
        option xleave '0'
        option hostname 'ntp1.nim.ac.cn'
        option iburst '1'
        option minpoll '6'
        option maxpoll '9'
        option maxdelay '0.800'
        option minsamples '8'
        option maxsamples '32'
        option maxsources '3'

config allow 'allow'
        list interface 'lan'

config makestep 'makestep'
        option threshold '0.100'
        option limit '3'

config logging 'logging'
        option logchange '0.010'

config systemclock 'systemclock'
        option leapsecmode 'system'

config nts 'nts'
        option rtccheck '0'
        option systemcerts '1'

config dhcp_ntp_server 'dhcp_ntp_server'
        option disabled '1'
        option iburst '1'
CHRONY_UCI
    expect chrony.ntsc.hostname ntp.ntsc.ac.cn
    expect chrony.pool.hostname ntp1.nim.ac.cn
    expect chrony.allow.interface lan
    expect chrony.dhcp_ntp_server.disabled 1
    # makestep and other original clock-policy options are only displayed, not applied.
}

install_recovery() {
    cat > "$work/recovery-worker" <<'RECOVERY_WORKER'
#!/bin/sh
deadline=$(( $(cut -d. -f1 /proc/uptime) + 180 ))
last_ali=0
last_cisco=0
dns_ok() {
    timeout 5 nslookup -type=A example.org "$1" 2>/dev/null |
      awk '/^Name:/ {seen=1} seen && /^Address/ {ok=1} END {exit !ok}'
}
while [ "$(cut -d. -f1 /proc/uptime)" -lt "$deadline" ]; do
    now=$(cut -d. -f1 /proc/uptime)
    if ! { ip -4 route show default; ip -6 route show default; } | grep -q '^default'; then sleep 3; continue; fi
    if ! dns_ok 127.0.0.1:15311; then sleep 3; continue; fi
    if ! dns_ok 127.53.1.1; then
        if [ $((now-last_ali)) -ge 20 ]; then
            /etc/init.d/dnscrypt-proxy_bootstrap_ali restart
            last_ali=$now
        fi
        sleep 3; continue
    fi
    if ! dns_ok 127.53.2.1; then
        if [ $((now-last_cisco)) -ge 20 ]; then
            /etc/init.d/dnscrypt-proxy_bootstrap_cisco restart
            last_cisco=$now
        fi
        sleep 3; continue
    fi
    logger -t dnscrypt-chain-ready 'DoH helper + Ali/Cisco DNS ready'
    exit 0
done
logger -t dnscrypt-chain-ready 'readiness deadline exceeded; next interface event retries'
exit 1
RECOVERY_WORKER
    cat > "$work/recovery.init" <<'RECOVERY_INIT'
#!/bin/sh /etc/rc.common
START=95
STOP=10
USE_PROCD=1
extra_command "trigger" "Start one bounded readiness task under an exclusive lock"
trigger() {
    (
        flock 9 || exit 1
        if [ "${1:-}" != --force ] && /etc/init.d/dnscrypt-chain-ready status >/dev/null 2>&1; then exit 0; fi
        /etc/init.d/dnscrypt-chain-ready restart >/dev/null 2>&1 || exit 1
        # procd启动是异步的；锁覆盖登记窗口，后续事件只能在实例已就绪后检查状态。
        sleep 1
    ) 9>/var/lock/dnscrypt-chain-trigger.lock
}
boot() { trigger; }
start_service() {
    [ -x /usr/libexec/dnscrypt-chain-ready ] || exit 1
    procd_open_instance ready
    procd_set_param command /usr/libexec/dnscrypt-chain-ready
    procd_set_param stdout 1
    procd_set_param stderr 1
    procd_close_instance
}
RECOVERY_INIT
    cat > "$work/recovery.hotplug" <<'RECOVERY_HOTPLUG'
#!/bin/sh
case "$ACTION:$INTERFACE" in
    ifup:wan|ifup:wan6|ifup:lan|ifupdate:wan|ifupdate:wan6|ifupdate:lan)
        # 与开机共用加锁入口；活跃任务不再重复登记，已退出任务才重启。
        /etc/init.d/dnscrypt-chain-ready trigger >/dev/null 2>&1 ;;
esac
RECOVERY_HOTPLUG
    for file in recovery-worker recovery.init recovery.hotplug; do
        sh -n "$work/$file"
        test -s "$work/$file"
    done
    # No install_file, enable, trigger or execution; display-only templates.
}

public_dns_fixture() {
    fixture_lan
    fu set dhcp.localdns=dnsmasq
    fu set dhcp.lan=dhcp
    fu set dhcp.lan.interface=lan
    fu set network.wan=interface
    fu set network.wan6=interface
    fu set network.wan.proto=dhcp
    fu set network.wan6.proto=dhcpv6
    fu commit dhcp
    fu commit network
}

configure_public_dns_upstream() {
    _uci_replace_list_if_changed dhcp.localdns.server '127.0.0.1#15311'
    _uci_set_if_changed dhcp.localdns.noresolv=1
}

apply() {
    public_dns_fixture
    # Reuse the extracted DHCP and LAN alias functions, only in synthetic UCI.
    configure_lan_dhcp
    source_network_lan_dns_address
    for section in wan wan6; do
        _uci_set_if_changed "network.$section.peerdns=0"
        if [[ $section == wan ]]; then _uci_replace_list_if_changed "network.$section.dns" 127.0.0.1
        else _uci_replace_list_if_changed "network.$section.dns" ::1; fi
    done
    configure_public_dns_upstream
    _uci_delete_if_present dhcp.localdns.addsubnet
    _uci_commit_if_pending network
    _uci_commit_if_pending dhcp
    expect network.lan.ipaddr 192.168.1.1/24
    expect network.dns_local.ipaddr 192.168.1.53/32
    expect dhcp.localdns.server '127.0.0.1#15311'
    expect dhcp.localdns.noresolv 1
    expect_missing dhcp.localdns.addsubnet
    # Configuration projection only: does not represent original Quad9 apply or change live LAN.
}

activate_ali() {
    public_dns_fixture
    new_config https-dns-proxy
    fu set https-dns-proxy.bootstrap_ali=https-dns-proxy
    fu set https-dns-proxy.bootstrap_ali.resolver_url=https://223.5.5.5/dns-query
    fu set https-dns-proxy.bootstrap_ali.listen_addr=127.0.0.1
    fu set https-dns-proxy.bootstrap_ali.listen_port=15311
    fu commit https-dns-proxy
    # Original activate_ali resets dnsmasq's upstream; adapt to the accepted CI profile.
    fu add_list dhcp.localdns.server=192.0.2.53
    configure_public_dns_upstream
    _uci_commit_if_pending dhcp
    expect dhcp.localdns.server '127.0.0.1#15311'
    expect dhcp.localdns.noresolv 1
    expect https-dns-proxy.bootstrap_ali.resolver_url https://223.5.5.5/dns-query
    expect https-dns-proxy.bootstrap_ali.listen_addr 127.0.0.1
    expect https-dns-proxy.bootstrap_ali.listen_port 15311
    # No DNSCrypt activation or restart. Existing public DNS Step covers actual services.
}

# v9-R2 candidate: five isolated network configuration modules.
# Requirements: preserve existing v8-F1 modules; reuse UCI and DHCP helpers.
# Unknowns: native UCI execution in the target OpenWrt image is not yet verified.
# Follow-up: wireless binding, additional interface variants and service modules remain separate.
# Scope/risk: synthetic configuration only; no live interfaces, service reload or device changes.

# Resolve an existing device by its UCI name before choosing a new named section.
# The name is the Linux device name; the fallback is a UCI section identifier.
_network_device_section() {
    local section=$1 name=$2 found rc current
    if found=$(find_section_id --namespace network --section device --option name --value "$name"); then
        printf '%s\n' "$found"
        return 0
    else
        rc=$?
    fi
    [[ $rc == 3 ]] || return "$rc"
    current=$(_uci_read_optional "network.$section.name") || return $?
    [[ -z "$current" || "$current" == "$name" ]] || return 2
    printf '%s\n' "$section"
}

# ax3000t/vlan.sh L456-469: create/update a bridge without deleting the section.
source_network_device_bridge() {
    local section=$1 name=$2 current
    shift 2
    [[ "$section" =~ ^[a-zA-Z0-9_]+$ && "$name" =~ ^[a-zA-Z0-9_.-]+$ && ${#name} -le 15 && $# -gt 0 ]] || return 2
    section=$(_network_device_section "$section" "$name") || return $?
    _uci_ensure_type "network.$section" device || return $?
    current=$(_uci_read_optional "network.$section.type") || return $?
    [[ -z "$current" || "$current" == bridge ]] || return 2
    _uci_set_if_changed "network.$section.name=$name" || return $?
    _uci_set_if_changed "network.$section.type=bridge" || return $?
    _uci_replace_list_if_changed "network.$section.ports" "$@" || return $?
    _uci_commit_if_pending network
}

# ax3000t/vlan.sh L471-484: 802.1Q device, not a bridge-vlan section.
source_network_device_vlan() {
    local section=$1 parent=$2 vid=$3 name current
    [[ "$section" =~ ^[a-zA-Z0-9_]+$ && "$parent" =~ ^[a-zA-Z0-9_.-]+$ ]] && _valid_uint "$vid" 1 4094 || return 2
    vid=$((10#$vid))
    name="$parent.$vid"
    [[ ${#name} -le 15 ]] || return 2
    section=$(_network_device_section "$section" "$name") || return $?
    _uci_ensure_type "network.$section" device || return $?
    current=$(_uci_read_optional "network.$section.type") || return $?
    [[ -z "$current" || "$current" == 8021q ]] || return 2
    _uci_set_if_changed "network.$section.type=8021q" || return $?
    _uci_set_if_changed "network.$section.ifname=$parent" || return $?
    _uci_set_if_changed "network.$section.vid=$vid" || return $?
    _uci_set_if_changed "network.$section.name=$name" || return $?
    _uci_commit_if_pending network
}

# AX3000T-DIY-2F.sh L671-699: reuse the (bridge, VID) identity, not @bridge-vlan[-1].
source_network_bridge_vlan_add() {
    local section=$1 bridge=$2 vid=$3 sections candidate device vlan found='' port
    shift 3
    [[ "$section" =~ ^[a-zA-Z0-9_]+$ && "$bridge" =~ ^[a-zA-Z0-9_.-]+$ && ${#bridge} -le 15 && $# -gt 0 ]] && _valid_uint "$vid" 1 4094 || return 2
    vid=$((10#$vid))
    for port in "$@"; do
        [[ "$port" =~ ^[a-zA-Z0-9_.-]+(:[tu]\*?)?$ ]] || return 2
    done
    sections=$(_uci_sections network bridge-vlan) || return $?
    while IFS= read -r candidate; do
        [[ -n "$candidate" ]] || continue
        device=$(_uci_read_optional "network.$candidate.device") || return $?
        vlan=$(_uci_read_optional "network.$candidate.vlan") || return $?
        [[ "$device" == "$bridge" && "$vlan" == "$vid" ]] || continue
        [[ -z "$found" ]] || return 2
        found=$candidate
    done <<< "$sections"
    if [[ -n "$found" ]]; then
        section=$found
    else
        device=$(_uci_read_optional "network.$section.device") || return $?
        vlan=$(_uci_read_optional "network.$section.vlan") || return $?
        [[ -z "$device" || "$device" == "$bridge" ]] || return 2
        [[ -z "$vlan" || "$vlan" == "$vid" ]] || return 2
    fi
    _uci_ensure_type "network.$section" bridge-vlan || return $?
    _uci_set_if_changed "network.$section.device=$bridge" || return $?
    _uci_set_if_changed "network.$section.vlan=$vid" || return $?
    _uci_replace_list_if_changed "network.$section.ports" "$@" || return $?
    _uci_commit_if_pending network
}

# ax3000t/vlan.sh L486-505: independent static IPv4 interface.
# Optional DNS, IPv6 prefix delegation length and interface ID are set when supplied.
# DHCP, RA and NDP stay with source_network_interface_dhcp.
source_network_interface_static() {
    local section=$1 device=$2 cidr=$3 dns=${4:-} ip6assign=${5:-} ip6ifaceid=${6:-} current
    [[ "$section" =~ ^[a-zA-Z0-9_]+$ && "$device" =~ ^[a-zA-Z0-9_.-]+$ && ${#device} -le 15 && "$cidr" == */* ]] || return 2
    _valid_ipv4 "${cidr%/*}" && _valid_uint "${cidr##*/}" 1 32 || return 2
    [[ -z "$ip6assign" ]] || _valid_uint "$ip6assign" 1 64 || return 2
    _uci_ensure_type "network.$section" interface || return $?
    current=$(_uci_read_optional "network.$section.proto") || return $?
    [[ -z "$current" || "$current" == static ]] || return 2
    _uci_set_if_changed "network.$section.device=$device" || return $?
    _uci_set_if_changed "network.$section.proto=static" || return $?
    _uci_replace_list_if_changed "network.$section.ipaddr" "$cidr" || return $?
    if [[ -n "$dns" ]]; then
        _uci_replace_list_if_changed "network.$section.dns" "$dns" || return $?
    fi
    if [[ -n "$ip6assign" ]]; then
        _uci_set_if_changed "network.$section.ip6assign=$ip6assign" || return $?
    fi
    if [[ -n "$ip6ifaceid" ]]; then
        _uci_set_if_changed "network.$section.ip6ifaceid=$ip6ifaceid" || return $?
    fi
    _uci_commit_if_pending network
}

# R5: ax3000t/vlan.sh L781-796, unmanaged logical interface for L2 composition.
# Unknowns: target netifd runtime, device presence and link activation are not tested here.
# Preserve other fields; never convert an existing managed interface or touch live networking.
source_network_interface_unmanaged() {
    local section=$1 device=$2 force_link=${3:-} auto=${4:-} current
    [[ "$section" =~ ^[a-zA-Z0-9_]+$ && "$device" =~ ^[a-zA-Z0-9_.-]+$ && ${#device} -le 15 ]] || return 2
    [[ -z "$force_link" || "$force_link" == 0 || "$force_link" == 1 ]] || return 2
    [[ -z "$auto" || "$auto" == 0 || "$auto" == 1 ]] || return 2
    current=$(_uci_read_optional "network.$section.proto") || return $?
    [[ -z "$current" || "$current" == none ]] || return 2
    _uci_ensure_type "network.$section" interface || return $?
    _uci_set_if_changed "network.$section.proto=none" || return $?
    _uci_set_if_changed "network.$section.device=$device" || return $?
    if [[ -n "$force_link" ]]; then
        _uci_set_if_changed "network.$section.force_link=$force_link" || return $?
    fi
    if [[ -n "$auto" ]]; then
        _uci_set_if_changed "network.$section.auto=$auto" || return $?
    fi
    _uci_commit_if_pending network
}

# Route-1.sh L350-363: static lease. Reuse an existing host matching the MAC.
# Preserve additional MACs in a matching host and refuse an ambiguous match.
source_network_dhcp_leases() {
    local section=$1 name=$2 mac=${3,,} ip=$4 leasetime=${5:-infinite}
    local sections candidate existing item found=''
    local -a macs=()
    [[ "$section" =~ ^[a-zA-Z0-9_]+$ && "$name" =~ ^[a-zA-Z0-9_-]+$ && "$mac" =~ ^([0-9a-f]{2}:){5}[0-9a-f]{2}$ ]] || return 2
    _valid_ipv4 "$ip" || return 2
    sections=$(_uci_sections dhcp host) || return $?
    while IFS= read -r candidate; do
        [[ -n "$candidate" ]] || continue
        existing=$(_uci_read_optional "dhcp.$candidate.mac") || return $?
        IFS=' ' read -r -a macs <<< "$existing"
        for item in "${macs[@]}"; do
            [[ "${item,,}" == "$mac" ]] || continue
            [[ -z "$found" || "$found" == "$candidate" ]] || return 2
            found=$candidate
        done
    done <<< "$sections"
    if [[ -n "$found" ]]; then
        section=$found
    else
        existing=$(_uci_read_optional "dhcp.$section.mac") || return $?
        [[ -z "$existing" ]] || return 2
    fi
    _uci_ensure_type "dhcp.$section" host || return $?
    _uci_set_if_changed "dhcp.$section.name=$name" || return $?
    if [[ -z "$found" ]]; then
        _uci_replace_list_if_changed "dhcp.$section.mac" "$mac" || return $?
    fi
    _uci_set_if_changed "dhcp.$section.ip=$ip" || return $?
    _uci_set_if_changed "dhcp.$section.leasetime=$leasetime" || return $?
    _uci_commit_if_pending dhcp
}

network_device_bridge() {
    new_config network
    source_network_device_bridge ci_bridge br-ci lan1 lan2
    fu set network.ci_bridge.mtu=1500
    fu commit network
    source_network_device_bridge ci_bridge br-ci lan1 lan2 lan3
    expect network.ci_bridge device
    expect network.ci_bridge.name br-ci
    expect network.ci_bridge.type bridge
    expect network.ci_bridge.ports 'lan1 lan2 lan3'
    expect network.ci_bridge.mtu 1500
}

network_device_vlan() {
    new_config network
    source_network_device_vlan ci_vlan10 eth0 10
    source_network_device_vlan ci_vlan20 eth0 20
    source_network_device_vlan ci_vlan10 eth0 10
    expect network.ci_vlan10 device
    expect network.ci_vlan10.type 8021q
    expect network.ci_vlan10.ifname eth0
    expect network.ci_vlan10.vid 10
    expect network.ci_vlan10.name eth0.10
    expect network.ci_vlan20.vid 20
    expect network.ci_vlan20.name eth0.20
}

network_bridge_vlan_add() {
    new_config network
    source_network_device_bridge ci_bridge br-ci lan1 lan2 lan3
    _uci_set_if_changed network.ci_bridge.vlan_filtering=1
    _uci_commit_if_pending network
    source_network_bridge_vlan_add ci_bv10 br-ci 10 'lan1:u*' lan3:t
    source_network_bridge_vlan_add ci_bv20 br-ci 20 'lan2:u*' lan3:t
    # Same tuple, different requested section: reuse the existing section.
    source_network_bridge_vlan_add ci_duplicate br-ci 10 'lan1:u*' lan3:t
    expect_missing network.ci_duplicate
    expect network.ci_bridge.vlan_filtering 1
    expect network.ci_bv10 bridge-vlan
    expect network.ci_bv10.device br-ci
    expect network.ci_bv10.vlan 10
    expect network.ci_bv10.ports 'lan1:u* lan3:t'
    expect network.ci_bv20.vlan 20
    expect network.ci_bv20.ports 'lan2:u* lan3:t'
}

network_interface_static() {
    new_config network
    fu set network.ci_static=interface
    fu set network.ci_static.metric=20
    fu commit network
    source_network_interface_static ci_static eth0.10 192.0.2.1/24 192.0.2.53 64 ::1
    expect network.ci_static interface
    expect network.ci_static.device eth0.10
    expect network.ci_static.proto static
    expect network.ci_static.ipaddr 192.0.2.1/24
    expect network.ci_static.dns 192.0.2.53
    expect network.ci_static.ip6assign 64
    expect network.ci_static.ip6ifaceid ::1
    expect network.ci_static.metric 20
}

network_interface_unmanaged() {
    new_config network
    source_network_device_bridge ci_bridge br-ci lan1 lan2
    _uci_set_if_changed network.ci_bridge.vlan_filtering=1
    _uci_commit_if_pending network
    source_network_bridge_vlan_add ci_bv10 br-ci 10 'lan1:u*' lan2:t
    source_network_interface_unmanaged ci_unmanaged br-ci.10 1 1
    # Omitted optional fields are preserved, not silently reset.
    source_network_interface_unmanaged ci_unmanaged br-ci.10
    source_network_interface_static ci_management eth0 192.0.2.1/24
    expect network.ci_unmanaged interface
    expect network.ci_unmanaged.proto none
    expect network.ci_unmanaged.device br-ci.10
    expect network.ci_unmanaged.force_link 1
    expect network.ci_unmanaged.auto 1
    expect_missing network.ci_unmanaged.ipaddr
    expect_missing network.ci_unmanaged.dns
    expect network.ci_bv10.ports 'lan1:u* lan2:t'
    expect network.ci_management.proto static
    expect network.ci_management.ipaddr 192.0.2.1/24
    # CONFIG_ONLY: no netifd reload, IP assignment or L2 forwarding.
}

network_dhcp_leases() {
    fixture_lan
    configure_lan_dhcp
    # Synthetic locally administered MAC, not taken from any physical device.
    source_network_dhcp_leases ci_host ci-client 02:00:00:00:00:10 192.168.1.20
    source_network_dhcp_leases ci_duplicate ci-client 02:00:00:00:00:10 192.168.1.20 24h
    expect_missing dhcp.ci_duplicate
    expect dhcp.ci_host host
    expect dhcp.ci_host.name ci-client
    expect dhcp.ci_host.mac 02:00:00:00:00:10
    expect dhcp.ci_host.ip 192.168.1.20
    expect dhcp.ci_host.leasetime 24h
    expect dhcp.lan.start 100
    expect dhcp.lan.limit 50
}

# v9-R3: independent wireless / relay / firewall configuration candidates.
# Requirements: reuse the accepted isolated UCI helpers; N1 is historical reference only.
# Unknowns: target netifd, odhcpd, firewall4 and real Wi-Fi driver behavior are unverified.
# Follow-up: IPv4 relayd/WDS, regulatory/driver capabilities, full configuration API optionality.
# Risks: radio changes affect all attached interfaces; relay/rules change traffic only if applied.
# Verification boundary: synthetic sections only, no service reload, wireless or firewall activation.

# setup.sh L937-939, ax3000t/vlan.sh L415-426 and NCPD.sh L325-326.
# band/htmode follow native netifd wifi-device fields; never infer the actual PHY.
source_network_wireless_radio() {
    local radio=$1 band=$2 channel=$3 htmode=$4 country=$5 density=$6
    [[ "$radio" =~ ^[a-zA-Z0-9_]+$ && "$country" =~ ^([A-Z]{2}|00)$ ]] || return 2
    case "$band" in 2g|5g|6g) ;; *) return 2 ;; esac
    [[ "$channel" == auto ]] || _valid_uint "$channel" 1 233 || return 2
    [[ "$htmode" =~ ^(HT|VHT|HE|EHT)(20|40|80|160|320|80\+80)$ || "$htmode" == NOHT ]] || return 2
    _valid_uint "$density" 0 3 || return 2
    # Require an existing radio; no hardware discovery or invented driver/path.
    [[ $(fu get "wireless.$radio") == wifi-device ]] || return 2
    _uci_set_if_changed "wireless.$radio.band=$band" || return $?
    _uci_set_if_changed "wireless.$radio.channel=$channel" || return $?
    _uci_set_if_changed "wireless.$radio.htmode=$htmode" || return $?
    _uci_set_if_changed "wireless.$radio.country=$country" || return $?
    _uci_set_if_changed "wireless.$radio.cell_density=$density" || return $?
    _uci_commit_if_pending wireless
}

# NCPD.sh L305-327 / AP-mode.sh L93-104: station only.
# Do not disable other APs, force a channel or change DHCP/DNS/firewall here.
source_network_wireless_sta() {
    local -A PARAMS=([wifinet]='' [radio]='' [network]='' [ssid]='' [password]='' [bssid]='' [encryption]=psk2)
    _PARAMS_args "$@" || return $?
    local section=${PARAMS[wifinet]} radio=${PARAMS[radio]} network=${PARAMS[network]}
    local ssid=${PARAMS[ssid]} password=${PARAMS[password]} bssid=${PARAMS[bssid]}
    local encryption=${PARAMS[encryption]} current
    local LC_ALL=C
    [[ "$section" =~ ^[a-zA-Z0-9_]+$ && "$radio" =~ ^[a-zA-Z0-9_]+$ && "$network" =~ ^[a-zA-Z0-9_]+$ ]] || return 2
    [[ -n "$ssid" && ${#ssid} -le 32 && ${#password} -ge 8 && ${#password} -le 63 ]] || return 2
    case "$encryption" in psk2|psk2+ccmp) ;; *) return 2 ;; esac
    [[ -z "$bssid" || "$bssid" =~ ^([a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}$ ]] || return 2
    [[ $(fu get "wireless.$radio") == wifi-device && $(fu get "network.$network") == interface ]] || return 2
    current=$(_uci_read_optional "wireless.$section.mode") || return $?
    [[ -z "$current" || "$current" == sta ]] || return 2
    _uci_ensure_type "wireless.$section" wifi-iface || return $?
    _uci_set_if_changed "wireless.$section.mode=sta" || return $?
    _uci_set_if_changed "wireless.$section.device=$radio" || return $?
    _uci_replace_list_if_changed "wireless.$section.network" "$network" || return $?
    _uci_set_if_changed "wireless.$section.ssid=$ssid" || return $?
    _uci_set_if_changed "wireless.$section.encryption=$encryption" || return $?
    _uci_set_if_changed "wireless.$section.key=$password" || return $?
    if [[ -n "$bssid" ]]; then
        _uci_set_if_changed "wireless.$section.bssid=${bssid,,}" || return $?
    fi
    _uci_set_if_changed "wireless.$section.disabled=0" || return $?
    _uci_commit_if_pending wireless
}

# ax3000t/vlan.sh L507-515 / NCPD.sh L436-444: binding an existing wifi-iface.
# Keep credentials and all other wifi-iface options unchanged.
source_network_wireless_bind() {
    local section=$1 network
    shift
    [[ "$section" =~ ^[a-zA-Z0-9_]+$ && $# -gt 0 ]] || return 2
    [[ $(fu get "wireless.$section") == wifi-iface ]] || return 2
    for network in "$@"; do
        [[ "$network" =~ ^[a-zA-Z0-9_]+$ && $(fu get "network.$network") == interface ]] || return 2
    done
    _uci_replace_list_if_changed "wireless.$section.network" "$@" || return $?
    _uci_commit_if_pending wireless
}

# NCPD.sh L374-399 / AP-mode.sh L144-168: IPv6 relay, not IPv4 relayd.
# Explicit master and default relay mode follow odhcpd; optional hybrid profile preserves source service modes.
# Keep the existing IPv4 pool, DNS and logical network addresses unchanged.
source_network_dhcpv6_relay() {
    local upstream=$1 downstream=$2 profile=${3:-relay} interface section current service master found rc service_mode
    local -A sections=()
    case "$profile" in relay|hybrid) ;; *) return 2 ;; esac
    [[ "$upstream" =~ ^[a-zA-Z0-9_]+$ && "$downstream" =~ ^[a-zA-Z0-9_]+$ && "$upstream" != "$downstream" ]] || return 2
    for interface in "$upstream" "$downstream"; do
        [[ $(fu get "network.$interface") == interface ]] || return 2
        section=$interface
        if found=$(find_section_id --namespace dhcp --section dhcp --option interface --value "$interface"); then
            section=$found
        else
            rc=$?
            [[ $rc == 3 ]] || return "$rc"
        fi
        current=$(_uci_read_optional "dhcp.$section") || return $?
        [[ -z "$current" || "$current" == dhcp ]] || return 2
        current=$(_uci_read_optional "dhcp.$section.interface") || return $?
        [[ -z "$current" || "$current" == "$interface" ]] || return 2
        sections[$interface]=$section
    done
    [[ "${sections[$upstream]}" != "${sections[$downstream]}" ]] || return 2
    for interface in "$upstream" "$downstream"; do
        section=${sections[$interface]}
        master=0
        [[ "$interface" != "$upstream" ]] || master=1
        _uci_ensure_type "dhcp.$section" dhcp || return $?
        _uci_set_if_changed "dhcp.$section.interface=$interface" || return $?
        _uci_set_if_changed "dhcp.$section.master=$master" || return $?
        for service in ra dhcpv6 ndp; do
            service_mode=relay
            # NCPD/AP-mode: upstream all hybrid; downstream RA hybrid, DHCPv6/NDP relay.
            if [[ "$profile" == hybrid && ( "$master" == 1 || "$service" == ra ) ]]; then
                service_mode=hybrid
            fi
            _uci_set_if_changed "dhcp.$section.$service=$service_mode" || return $?
        done
    done
    _uci_commit_if_pending dhcp
}

# Route-1.sh L375-387: named traffic rule with MAC list and optional time window.
# Require an explicit protocol rather than broadening the old implicit default.
source_network_firewall_rule_custom() {
    local section=$1 name=$2 src=$3 dest=$4 target=$5 protocol=$6 start=$7 stop=$8 mac found rc current
    shift 8
    [[ "$section" =~ ^[a-zA-Z0-9_]+$ && "$name" =~ ^[a-zA-Z0-9_-]+$ ]] || return 2
    [[ "$src" =~ ^[a-zA-Z0-9_-]+$ && "$dest" =~ ^[a-zA-Z0-9_-]+$ ]] || return 2
    case "$target" in ACCEPT|DROP|REJECT) ;; *) return 2 ;; esac
    case "$protocol" in tcp|udp|icmp|all) ;; *) return 2 ;; esac
    [[ $# -gt 0 ]] || return 2
    for mac in "$@"; do
        [[ "$mac" =~ ^([a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}$ ]] || return 2
    done
    if [[ -n "$start" || -n "$stop" ]]; then
        [[ "$start" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$ && "$stop" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$ ]] || return 2
    fi
    find_section_id --namespace firewall --section zone --option name --value "$src" >/dev/null || return $?
    find_section_id --namespace firewall --section zone --option name --value "$dest" >/dev/null || return $?
    if found=$(find_section_id --namespace firewall --section rule --option name --value "$name"); then
        section=$found
    else
        rc=$?
        [[ $rc == 3 ]] || return "$rc"
        current=$(_uci_read_optional "firewall.$section.name") || return $?
        [[ -z "$current" || "$current" == "$name" ]] || return 2
    fi
    _uci_ensure_type "firewall.$section" rule || return $?
    _uci_set_if_changed "firewall.$section.name=$name" || return $?
    _uci_set_if_changed "firewall.$section.src=$src" || return $?
    _uci_set_if_changed "firewall.$section.dest=$dest" || return $?
    _uci_set_if_changed "firewall.$section.target=$target" || return $?
    _uci_set_if_changed "firewall.$section.proto=$protocol" || return $?
    _uci_replace_list_if_changed "firewall.$section.src_mac" "$@" || return $?
    if [[ -n "$start" ]]; then
        _uci_set_if_changed "firewall.$section.start_time=$start" || return $?
        _uci_set_if_changed "firewall.$section.stop_time=$stop" || return $?
    else
        _uci_delete_if_present "firewall.$section.start_time" || return $?
        _uci_delete_if_present "firewall.$section.stop_time" || return $?
    fi
    _uci_commit_if_pending firewall
}

network_wireless_radio() {
    fixture_wireless
    fu set wireless.radio0.type=mac80211
    source_network_wireless_radio radio0 5g 36 HE80 00 0
    expect wireless.radio0 wifi-device
    expect wireless.radio0.type mac80211
    expect wireless.radio0.band 5g
    expect wireless.radio0.channel 36
    expect wireless.radio0.htmode HE80
    expect wireless.radio0.country 00
    expect wireless.radio0.cell_density 0
    expect wireless.default_radio0.device radio0
    expect wireless.unrelated.disabled 0
}

network_wireless_sta() {
    fixture_wireless
    new_config network
    fu set network.ci_wwan=interface
    fu set network.ci_wwan.proto=dhcp
    fu commit network
    local test_psk
    printf -v test_psk '%04x' "$RANDOM" "$RANDOM" "$RANDOM" "$RANDOM" \
        "$RANDOM" "$RANDOM" "$RANDOM" "$RANDOM"
    source_network_wireless_sta --wifinet ci_sta --radio radio0 --network ci_wwan \
        --ssid ci-sta-fixture --password "$test_psk" --bssid 02:00:00:00:00:30
    expect wireless.ci_sta wifi-iface
    expect wireless.ci_sta.mode sta
    expect wireless.ci_sta.device radio0
    expect wireless.ci_sta.network ci_wwan
    expect wireless.ci_sta.ssid ci-sta-fixture
    expect wireless.ci_sta.encryption psk2
    expect wireless.ci_sta.bssid 02:00:00:00:00:30
    [[ $(fu get wireless.ci_sta.key) == "$test_psk" ]]
    expect network.ci_wwan.proto dhcp
    expect wireless.unrelated.disabled 0
}

network_wireless_bind() {
    fixture_wireless
    new_config network
    source_network_interface_static ci_lan eth0 192.0.2.1/24
    source_network_interface_static ci_guest eth1 198.51.100.1/24
    fu set wireless.default_radio0.mode=ap
    fu set wireless.default_radio0.ssid=ci-bind-fixture
    fu set wireless.default_radio0.network=ci_lan
    source_network_wireless_bind default_radio0 ci_guest
    expect wireless.default_radio0.network ci_guest
    expect wireless.default_radio0.mode ap
    expect wireless.default_radio0.ssid ci-bind-fixture
    expect wireless.default_radio0.device radio0
    expect wireless.unrelated.disabled 0
}

network_dhcpv6_relay() {
    fixture_lan
    configure_lan_dhcp
    fu set network.ci_uplink=interface
    fu set network.ci_uplink.proto=dhcpv6
    fu set network.ci_uplink.device=eth1
    fu commit network
    source_network_dhcpv6_relay ci_uplink lan
    expect dhcp.ci_uplink.interface ci_uplink
    expect dhcp.ci_uplink.master 1
    expect dhcp.lan.master 0
    local section service
    for section in ci_uplink lan; do
        for service in ra dhcpv6 ndp; do
            expect "dhcp.$section.$service" relay
        done
    done
    # Also project the modern source's mixed hybrid/relay mode; same isolated interfaces.
    source_network_dhcpv6_relay ci_uplink lan hybrid
    for service in ra dhcpv6 ndp; do expect "dhcp.ci_uplink.$service" hybrid; done
    expect dhcp.ci_uplink.master 1
    expect dhcp.lan.master 0
    expect dhcp.lan.ra hybrid
    expect dhcp.lan.dhcpv6 relay
    expect dhcp.lan.ndp relay
    expect dhcp.lan.start 100
    expect dhcp.lan.limit 50
    expect network.lan.ipaddr 192.168.1.1/24
    expect network.ci_uplink.proto dhcpv6
}

network_firewall_rule_custom() {
    new_config firewall
    fu set firewall.ci_lan=zone
    fu set firewall.ci_lan.name=ci_lan
    fu set firewall.ci_wan=zone
    fu set firewall.ci_wan.name=ci_wan
    fu set firewall.unrelated=rule
    fu set firewall.unrelated.name=ci-unrelated
    fu commit firewall
    source_network_firewall_rule_custom ci_rule ci-timed-drop ci_lan ci_wan DROP tcp 08:00:00 18:00:00 \
        02:00:00:00:00:40 02:00:00:00:00:41
    expect firewall.ci_rule rule
    expect firewall.ci_rule.name ci-timed-drop
    expect firewall.ci_rule.src ci_lan
    expect firewall.ci_rule.dest ci_wan
    expect firewall.ci_rule.target DROP
    expect firewall.ci_rule.proto tcp
    expect firewall.ci_rule.start_time 08:00:00
    expect firewall.ci_rule.stop_time 18:00:00
    expect firewall.ci_rule.src_mac '02:00:00:00:00:40 02:00:00:00:00:41'
    expect firewall.unrelated.name ci-unrelated
}

show_products() {
    local file package pending listing shown=0
    for file in "$work"/config/*; do
        [[ -f "$file" ]] || continue
        package=${file##*/}
        pending=$(fu changes "$package") || return $?
        [[ -z "$pending" ]] || { printf 'Uncommitted fixture: %s\n' "$package" >&2; return 1; }
        shown=1
        printf '\n===== uci show %s (isolated configuration) =====\n' "$package"
        # Capture a successful native read before publishing any configuration.
        listing=$(fu show "$package") || return $?
        if [[ -n "$listing" ]]; then
            printf '%s\n' "$listing" | awk -F= '
              tolower($1) ~ /\.(key|password|passwd|psk|secret|token|username|private_key|auth_key)$/ {print $1 "=<redacted>"; next}
              {print}
            ' || return $?
        else
            printf '(empty synthetic package)\n'
        fi
    done
    # Only files produced by the fixture itself; never cat a live /etc file.
    for file in root hosts daemon.json uci.conf.template led.sh wifi.sh reboot.sh ipv6.sh chrony.conf recovery-worker recovery.init recovery.hotplug; do
        [[ -f "$work/$file" ]] || continue
        shown=1
        case "$file" in
            wifi.sh|reboot.sh|ipv6.sh)
                printf '\n===== %s (definition preview; not executed) =====\n' "$file" ;;
            recovery-worker|recovery.init|recovery.hotplug)
                printf '\n===== %s (generated template; not installed or executed) =====\n' "$file" ;;
            *) printf '\n===== %s (generated fixture) =====\n' "$file" ;;
        esac
        cat -- "$work/$file" || return $?
    done
    [[ "$shown" == 1 ]] || { echo 'ERROR: no configuration product generated' >&2; return 1; }
}

main() {
    if [[ $# == 1 && $1 == --help ]]; then
        echo 'Usage: bash setup-modules.sh --container MODULE'
        return 0
    fi
    [[ $# == 2 && $1 == --container ]] || return 2
    local mode
    case "$2" in
        network_wireless_delete|etc_wireless_enable|etc_wireless_disable|system_general_timesync|network_firewall_zones|network_firewall_rule_allowlocal|network_globals_ula|network_interface_wan|network_interface_wan6|network_interface_pppoe|network_interface_dhcp|network_wireless_ap|etc_crontab|etc_led|etc_system_led|etc_squid_hosts|etc_config_docker|network_lan_dns_address|system_admin_dropbear|etc_config_nginx|etc_config_nginx_template|etc_wifi_sh|etc_reboot_sh|create_ipv6_gw_monitor|etc_chrony|install_recovery|apply|activate_ali) mode=CONFIG_ONLY ;;
        network_device_bridge|network_device_vlan|network_bridge_vlan_add|network_interface_static|network_dhcp_leases) mode=CONFIG_ONLY ;;
        network_wireless_radio|network_wireless_sta|network_wireless_bind|network_dhcpv6_relay|network_firewall_rule_custom) mode=CONFIG_ONLY ;;
        network_interface_unmanaged) mode=CONFIG_ONLY ;;
        *) echo 'Unsupported or deferred module' >&2; return 2 ;;
    esac
    require_container
    fixture
    "$2"
    show_products
    printf 'PASS_%s %s\n' "$mode" "$2"
}

if [[ ${BASH_SOURCE[0]:-} == "$0" || -z ${BASH_SOURCE[0]:-} ]]; then
    main "$@"
fi
