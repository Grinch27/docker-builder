#!/usr/bin/env bash
# Requirements: report the dynamically selected GitHub Runner's native time service and Chrony configuration.
# Unknowns: cloud provider, clock source, and PTP availability vary with the Runner selected at runtime.
# Optimization: inspect existing files and status only; do not install, restart, or tune any time service.
# Risks/verification: unavailable commands and services are reported without failing the VPN workflow.
set -u
export LC_ALL=C

printf '%s\n' '=== Native GitHub Runner clock configuration (read-only) ==='
printf '\n%s\n' '--- Operating system and kernel ---'
uname -a 2>&1 || true
if [[ -r /etc/os-release ]]; then
    cat /etc/os-release
fi

if command -v systemctl >/dev/null 2>&1; then
    for service in chrony.service chronyd.service systemd-timesyncd.service; do
        printf '\n--- %s ---\n' "${service}"
        systemctl show "${service}" \
            --property=LoadState,ActiveState,SubState,UnitFileState,FragmentPath 2>&1 || true
        systemctl cat "${service}" --no-pager 2>&1 || true
    done
else
    printf '\n%s\n' 'systemctl is unavailable.'
fi

for config_file in /etc/chrony/chrony.conf /etc/chrony.conf; do
    if [[ -f "${config_file}" ]]; then
        printf '\n--- %s ---\n' "${config_file}"
        sed -n '1,240p' "${config_file}" 2>&1 || true
    fi
done

for config_directory in /etc/chrony/conf.d /etc/chrony/chrony.d /etc/chrony/sources.d; do
    if [[ -d "${config_directory}" ]]; then
        while IFS= read -r config_file; do
            printf '\n--- %s ---\n' "${config_file}"
            sed -n '1,200p' "${config_file}" 2>&1 || true
        done < <(find "${config_directory}" -maxdepth 1 -type f \
            \( -name '*.conf' -o -name '*.sources' \) -print | sort)
    fi
done

if command -v chronyd >/dev/null 2>&1; then
    printf '\n%s\n' '--- Chrony binary version ---'
    chronyd -v 2>&1 || true
else
    printf '\n%s\n' 'chronyd is not installed.'
fi

if command -v chronyc >/dev/null 2>&1; then
    printf '\n%s\n' '--- chronyc tracking ---'
    sudo -n chronyc tracking 2>&1 || chronyc tracking 2>&1 || true
    printf '\n%s\n' '--- chronyc sources -v ---'
    sudo -n chronyc sources -v 2>&1 || chronyc sources -v 2>&1 || true
    printf '\n%s\n' '--- chronyc sourcestats -v ---'
    sudo -n chronyc sourcestats -v 2>&1 || chronyc sourcestats -v 2>&1 || true
else
    printf '\n%s\n' 'chronyc is not installed.'
fi

if command -v timedatectl >/dev/null 2>&1; then
    printf '\n%s\n' '--- timedatectl status ---'
    timedatectl status 2>&1 || true
    printf '\n%s\n' '--- timedatectl synchronization properties ---'
    timedatectl show \
        --property=NTPSynchronized \
        --property=NTP \
        --property=CanNTP \
        --property=TimeUSec \
        --property=Timezone 2>&1 || true
fi

printf '\n%s\n' '--- PTP devices ---'
shopt -s nullglob
ptp_devices=(/dev/ptp*)
if (( ${#ptp_devices[@]} )); then
    ls -l "${ptp_devices[@]}" 2>&1 || true
else
    printf '%s\n' 'No /dev/ptp* devices found.'
fi
for clock_name in /sys/class/ptp/ptp*/clock_name; do
    [[ -r "${clock_name}" ]] || continue
    printf '%s: ' "${clock_name}"
    cat "${clock_name}" 2>&1 || true
done

printf '\n%s\n' 'Chrony inspection complete; no clock configuration or service was changed.'
