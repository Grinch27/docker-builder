# Sourced by the DNSCrypt and VPN workflows. Preserve dig's no-reply status (9)
# for the existing Quad9 retry policy. A bad response is final, including TC=1.
checked_dig() {
  local transport="$1" status="$2" rr="$3" protocol reply rc=0
  shift 3
  local -a cmd=(dig -r)
  if [[ -n "${probe_pid:-}" ]]; then
    cmd=(sudo nsenter -t "$probe_pid" -n -- dig -r)
  fi
  case "$transport" in
    +notcp) protocol=UDP; set -- "$@" +ignore ;;
    +tcp) protocol=TCP ;;
    *) echo 'Invalid DNS transport' >&2; return 1 ;;
  esac
  reply="$("${cmd[@]}" "$@" "$transport" "+time=${DNS_DIG_TIME:-3}" +tries=1 \
    +noall +comments +answer +authority +stats 2>&1)" || rc=$?
  printf '%s\n' "$reply"
  (( rc == 0 )) || return "$rc"
  awk -v status="$status" -v rr="$rr" -v protocol="($protocol)" '
    /^;; ->>HEADER<<-/ {headers++; if (!index($0,"status: " status ",")) bad=1}
    /^;; flags:/ {flags++; if ($0 ~ /[[:space:]]tc[;[:space:]]/) bad=1}
    /^;; SERVER:/ {servers++; if ($NF != protocol) bad=1}
    $3 == "IN" && $4 == rr && NF >= 5 {found=1}
    END {exit !(headers==1 && flags==1 && servers==1 && !bad && found)}' <<< "$reply"
}

query_dns() {
  local type="$1" transport="$2"
  shift 2
  printf 'dig %s %s %s\n' "$DNS_TEST_DOMAIN" "$type" "$transport"
  checked_dig "$transport" NOERROR "$type" "$@" "$DNS_TEST_DOMAIN" "$type"
}

# Gate each stage on every declared IPv4 and IPv6 socket. verify_instance
# retains the workflow-specific log format and Quad9 full-set retry policy.
verify_dns_service() {
  local instance="$1" name="$2" entries address port
  entries="$(python3 "$GITHUB_WORKSPACE/.github/scripts/dns_endpoints.py" "$config_dir" "$instance")" || return 1
  while read -r address port; do
    verify_instance "$instance" "$port" "$name" "$address" || return "$?"
  done <<< "$entries"
}
