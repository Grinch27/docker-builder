#!/usr/bin/env python3
# Requirements: one input and one Container builder, with a Docker Hub job for the accepted AdGuard release.
# Unknowns/research: GitHub-hosted execution and registry publication remain unverified locally.
# Risks/verification: exercise probe statuses, exact actual/label versions and platform/Test/diagnostic failure gates.
# Optimization: one standard-library graph/contract gate; actionlint validates YAML separately.
"""Verify failure boundaries and executable shell in the single core workflow."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import shlex
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[2]
TEXT = (ROOT / ".github/workflows/gpt_dev.yml").read_text(encoding="utf-8")
WARP_WORKFLOW_NAME = "(warp-cli&adguardvpn-cli)test.yml"
OPENWRT_WORKFLOW_NAME = "(openwrt)test.yml"
COMPILER_WORKFLOW_NAME = "(compiler)test.yml"
COMPILER_IMAGE_WORKFLOW_NAME = "(compiler-image)build.yml"
WIN7_CLI_WORKFLOW_NAME = "build-win7-cli.yml"
def job_blocks(text):
    body = text.split("\njobs:\n", 1)[1]
    matches = list(re.finditer(r"^  ([a-zA-Z0-9_-]+):\s*$", body, re.MULTILINE))
    return {m[1]: body[m.end():matches[i + 1].start() if i + 1 < len(matches) else len(body)]
            for i, m in enumerate(matches)}


def dependencies(block):
    single = re.search(r"^    needs: ([a-zA-Z0-9_-]+)$", block, re.MULTILINE)
    if single:
        return {single[1]}
    multiple = re.search(r"^    needs:\n((?:    - [a-zA-Z0-9_-]+\n)+)", block, re.MULTILINE)
    return set(re.findall(r"    - ([a-zA-Z0-9_-]+)", multiple[1])) if multiple else set()


def validate_workflow(root):
    flow = root / ".github/workflows"
    files = {p.name for p in flow.glob("*.y*ml")}
    expected = {"gpt_dev.yml", "download_artifact.yml", WARP_WORKFLOW_NAME,
                OPENWRT_WORKFLOW_NAME, COMPILER_WORKFLOW_NAME,
                COMPILER_IMAGE_WORKFLOW_NAME, WIN7_CLI_WORKFLOW_NAME, "(fgo)test.yml"}
    assert files == expected, f"Unexpected workflow set: {sorted(files)}"
    for path in flow.glob("*.y*ml"):
        for ref in re.findall(r"uses:\s+\./\.github/workflows/([a-zA-Z0-9_.-]+\.yml)", path.read_text(encoding="utf-8")):
            assert ref in expected, f"Dangling reusable workflow reference: {path.name} -> {ref}"
    assert "  pull-image:" in (flow / "download_artifact.yml").read_text(encoding="utf-8"), "Manual Docker pull route missing"
    text = (flow / "gpt_dev.yml").read_text(encoding="utf-8")
    blocks = job_blocks(text)
    required = {"runner-image", "plan", "fetch-versions", "monitor",
                "diagnostic-layers", "diagnostic-platforms", "diagnostic-collect",
                "diagnostic-validate", "container-build", "publish-image"}
    assert required == blocks.keys(), "Core Job set changed"
    planning = blocks["plan"]
    outputs = set(re.findall(r"^      ([a-zA-Z0-9_-]+): \$\{\{ steps\.plan\.outputs\.", planning, re.MULTILINE))
    references = set(re.findall(r"needs\.plan\.outputs\.([a-zA-Z0-9_-]+)", text))
    assert references <= outputs, "Missing plan outputs: " + str(references - outputs)
    gate = planning.find("python3 -m unittest discover")
    command = planning.find("python3 scripts/ci/workflow_plan.py")
    assert 0 <= gate < command, "Validation must run before planning"
    assert "continue-on-error:" not in planning, "Planning validation must fail closed"
    edges = {key: dependencies(block) for key, block in blocks.items()}
    for key, block in blocks.items():
        assert not re.search(r"^    uses:", block, re.MULTILINE), "Nested workflow remains: " + key
        assert edges[key] <= blocks.keys(), "Dangling needs for " + key
        references = set(re.findall(r"needs\.([a-zA-Z0-9_-]+)\.", block))
        assert references <= edges[key], "Undeclared needs for " + key + ": " + str(references - edges[key])
    visiting, visited = set(), set()

    def visit(key):
        assert key not in visiting, "Job dependency cycle: " + key
        if key in visited:
            return
        visiting.add(key)
        for parent in edges[key]:
            visit(parent)
        visiting.remove(key)
        visited.add(key)

    for key in blocks:
        visit(key)
    validate_warp_adguard_contract(root)
    validate_openwrt_contract(root)
    print(f"Unified Job graph: PASS ({len(blocks)} core Jobs, {len(files)} workflows total)")



def inline_run(workflow, name):
    step = workflow.split("      - name: " + name + "\n", 1)[1].split("\n      - name:", 1)[0]
    match = re.search(r"^        run: \|\n((?:          [^\n]*\n|\n)*)", step + "\n", re.MULTILINE)
    assert match, "Missing inline run block: " + name
    return textwrap.dedent(match[1])


def validate_inline_steps(workflow, names):
    for name in names:
        source = inline_run(workflow, name)
        source = re.sub(r"\$\{\{.*?\}\}", "CONTEXT", source)
        result = subprocess.run(["bash", "-n"], input=source, text=True, capture_output=True)
        assert result.returncode == 0, f"{name}: {result.stderr}"


def validate_step_chain(workflow, steps):
    blocks = dict(re.findall(
        r"^      - name: ([^\n]+)\n((?:(?!^      - name:).*\n)*)",
        workflow, re.MULTILINE))
    ids = {}
    for name, block in blocks.items():
        match = re.search(r"^        id: ([a-zA-Z0-9_-]+)$", block, re.MULTILINE)
        assert match, f"Missing Step ID: {name}"
        assert match[1] not in ids, f"Duplicate Step ID: {match[1]}"
        ids[match[1]] = block
    for step, parents in steps:
        assert step in ids, f"Missing Step: {step}"
        for parent in parents:
            assert parent in ids and list(ids).index(parent) < list(ids).index(step)
            assert f"steps.{parent}.outcome == 'success'" in ids[step]
        assert "!cancelled()" in ids[step]


def validate_warp_adguard_contract(root):
    workflow = (root / ".github/workflows" / WARP_WORKFLOW_NAME).read_text(encoding="utf-8")
    required_secrets = {
        "APP_WARP_CLI_ORGANIZATION",
        "APP_WARP_CLI_CLIENT_ID",
        "APP_WARP_CLI_CLIENT_SECRET",
        "APP_ADGUARDVPN_CLI_USERNAME",
        "APP_ADGUARDVPN_CLI_PASSWORD",
        "APP_ADGUARDVPN_CLI_TOTP",
    }
    expected_triggers = (
        "\n'on':\n"
        "  workflow_dispatch:\n"
        "  push:\n"
        "    branches:\n"
        "      - main\n"
        "    paths:\n"
        f"      - '.github/workflows/{WARP_WORKFLOW_NAME}'\n"
        "      - 'application/cloudflare-warp/latest.Dockerfile'\n"
        "      - 'application/adguardvpn-cli/release.Dockerfile'\n"
        "\n"
    )
    assert expected_triggers in workflow
    assert "permissions: write-all" in workflow
    assert set(re.findall(r"secrets\.([A-Z_]+)", workflow)) == required_secrets
    assert not re.search(r"\b(?:docker\s+(?:login|push)|gh\s+release|git\s+push)\b", workflow)
    assert "DOCKER_USERNAME" not in workflow and "DOCKER_PASSWORD" not in workflow
    assert "--privileged" not in workflow and "--network host" not in workflow
    assert "needs: runner-image" in workflow
    assert "needs.runner-image.outputs.RUNNER_IMAGE" in workflow
    assert "actions/checkout@main" in workflow
    assert "GITHUB_TOKEN:" not in workflow and "github.token" not in workflow
    assert "--secret id=github_token" not in workflow
    for binding in re.findall(r"--publish\s+(\S+)", workflow):
        assert binding == "127.0.0.1:14664:14664/tcp", "SOCKS must bind to loopback"
    for retired in ("docker compose", "test_warp_adguard.sh", "selenium", "device_code"):
        assert retired not in workflow
    names = (
        "Build AdGuard VPN CLI image", "Prepare and log in to AdGuard VPN",
        "Connect AdGuard VPN (60s)", "Build Cloudflare WARP image",
        "Test WARP standalone (60s)", "Create integration containers",
        "Test AdGuard VPN with WARP",
    )
    validate_step_chain(workflow, (
        ("adguardvpn-cli_build", ("source_checkout",)),
        ("adguardvpn-cli_config", ("adguardvpn-cli_build",)),
        ("adguardvpn-cli_test", ("adguardvpn-cli_config",)),
        ("warp-cli_build", ("source_checkout",)),
        ("warp-cli_test", ("warp-cli_build",)),
        ("warp-cli_and_adguardvpn-cli_create", ("warp-cli_test", "adguardvpn-cli_test")),
        ("warp-cli_and_adguardvpn-cli_test", ("warp-cli_and_adguardvpn-cli_create",)),
    ))
    adguard_build, login, adguard_test, warp_build, warp_test, create, combined = (
        inline_run(workflow, name) for name in names
    )
    for build in (adguard_build, warp_build):
        assert "docker buildx build" in build and "--load" in build
        assert "--platform linux/amd64" in build
        assert not re.search(r"--secret(?:\s|=)|secrets\.|github\.token", build)
    assert "raw.githubusercontent.com/AdguardTeam/AdGuardVPNCLI/master/scripts/" in adguard_build
    assert "/badge.json" in adguard_build
    assert "github_token|api\\.github\\.com|adguard-github\\.curlrc" in adguard_build
    assert "--file -" in adguard_build
    for source in (login, adguard_test, warp_test, create, combined):
        assert "docker run --detach" in source
        assert "--cap-drop ALL" in source
        assert "--security-opt no-new-privileges:true" in source
        assert "--device /dev/net/tun:/dev/net/tun" in source
        assert "--entrypoint /bin/sh" in source
    for source in (warp_test, create):
        assert "--cap-add NET_ADMIN --cap-add NET_RAW" in source
        assert "exec /bin/warp-svc" in source
    for field in ("USERNAME", "PASSWORD", "TOTP"):
        expression = "ADGUARD_" + field + ": $" + "{{ secrets.APP_ADGUARDVPN_CLI_" + field + " }}"
        assert workflow.count(expression) == 1
        assert "--env ADGUARD_" + field in login
        assert "--env ADGUARD_" + field not in combined
    for name in required_secrets:
        assert workflow.count("secrets." + name) == 1
    assert "tmux" in login and "adguardvpn-cli login" in login
    assert "adguardvpn-cli logout" in login
    assert "docker cp" in login and "docker cp" in warp_test
    assert "--network container:warp-cli" in combined
    assert "adguardvpn-cli connect" in combined and "adguardvpn-cli logout" in combined
    assert "socks5h://127.0.0.1:14664" in adguard_test and "socks5h://127.0.0.1:14664" in combined
    for source in (adguard_test, warp_test, combined):
        assert "docker logs --follow --timestamps" in source
    assert "trap cleanup EXIT" in combined
    assert "docker rm --force --volumes warp-cli" in combined
    assert "docker rm --force --volumes adguardvpn-cli" in combined
    assert "dnscrypt" not in workflow.lower() and "chrony" not in workflow.lower()
    validate_inline_steps(workflow, names)


def validate_openwrt_contract(root):
    workflow = (root / ".github/workflows" / OPENWRT_WORKFLOW_NAME).read_text(encoding="utf-8")
    assert "permissions:\n  contents: read" in workflow
    assert "workflow_dispatch:" in workflow and "schedule:" not in workflow
    assert "secrets." not in workflow
    assert "needs: runner-image" in workflow
    assert "needs.runner-image.outputs.RUNNER_IMAGE" in workflow
    assert "github.repository == 'Grinch27/docker-builder'" in workflow
    assert "github.ref == 'refs/heads/main'" in workflow
    assert "actions/checkout@main" in workflow
    assert not re.search(r"\b(?:docker\s+(?:login|push)|gh\s+release|git\s+push)\b", workflow)
    for retired in ("--privileged", "--network host", "--cap-add SYS_ADMIN", "--cap-add SYS_TIME",
                    "--publish", "/var/run/docker.sock", "test-runtime.sh", "setup-container-ci.sh",
                    "actions/upload-artifact", "Cleanup integration containers"):
        assert retired not in workflow
    names = (
        "(R0) Build OpenWrt image",
        "(R0) Test OpenWrt standalone",
        "(R0) Test dnsmasq standalone",
        "(R0) Test LuCI",
        "(R1) Create integration containers",
        "(R1) Test DHCP",
        "(R1) Test LAN DNS",
        "(R1) Test NAT",
        "(R1) Test firewall4",
        "(R1) Test WAN internet",
        "(R1) Test OpenWrt APK",
        "(R2) Check public DNS setup",
        "(R2) Test Ali DoH helper",
        "(R2) Test AliDNS proxy",
        "(R2) Test Cisco DNSCrypt",
        "(R2) Test DNS Core integration",
    )
    validate_step_chain(workflow, (
        ("openwrt_build", ("source_checkout",)),
        ("openwrt_test", ("openwrt_build",)),
        ("openwrt_dnsmasq_test", ("openwrt_test",)),
        ("openwrt_luci_test", ("openwrt_test",)),
        ("openwrt_create", ("openwrt_build",)),
        ("openwrt_dhcp_test", ("openwrt_create",)),
        ("openwrt_dns_test", ("openwrt_dhcp_test",)),
        ("openwrt_nat_test", ("openwrt_dhcp_test",)),
        ("openwrt_firewall_test", ("openwrt_nat_test",)),
        ("openwrt_wan_test", ("openwrt_firewall_test",)),
        ("openwrt_apk_test", ("openwrt_wan_test",)),
        ("openwrt_setup_check", ("openwrt_wan_test",)),
        ("openwrt_doh_test", ("openwrt_setup_check",)),
        ("openwrt_ali_test", ("openwrt_doh_test",)),
        ("openwrt_cisco_test", ("openwrt_ali_test",)),
        ("openwrt_setup_test", ("openwrt_cisco_test",)),
    ))
    build, standalone, localdns, luci, create, dhcp, dns, nat, firewall, wan, apk, preflight, doh, ali, cisco, setup = (
        inline_run(workflow, name) for name in names
    )
    assert "docker buildx build" in build and "--load" in build
    assert "--platform linux/amd64" in build and "local/openwrt:main" in workflow
    for source in (standalone, create):
        assert "docker run --detach" in source and "--cap-add NET_ADMIN" in source
        assert "--entrypoint" not in source and 'cat /proc/1/comm' in source
        assert "docker logs --follow --timestamps" in source
    assert "nslookup localhost 127.0.0.1" in localdns
    assert "X-LuCI-Login-Required:" in luci
    assert create.count("--internal --subnet 192.168.1.0/24") == 1
    assert create.count('docker run --detach --platform linux/amd64 --name "$container"') == 1
    assert "fw4 reload" in create and "nft list table inet fw4" in create
    assert "udhcpc -n" in dhcp and "nslookup -type=A wan-test.example.test" in dns
    assert 'urlopen("http://192.168.200.3:8080/"' in nat and "firewall.ci_block.target=REJECT" in firewall
    assert "network.wan.gateway=192.168.200.1" in wan and "LAN HTTPS status" in wan
    assert "for attempt in 1 2 3" in apk and "timeout 45s apk update" in apk
    assert "timeout 60s apk add tree" in apk
    for independent in ("openwrt_apk_test", "openwrt_dnsmasq_test",
                        "openwrt_luci_test", "openwrt_dns_test"):
        assert f"steps.{independent}.outcome" not in workflow
    assert "continue-on-error:" not in workflow
    assert 'docker rm --force --volumes "$container"' not in luci
    assert create.index('docker rm --force --volumes "$container"') < create.index(
        'docker network create --driver bridge --internal')
    assert create.index('docker network rm "$network"') < create.index(
        'docker network create --driver bridge --internal')
    assert 'docker cp "$RUNNER_TEMP/setup-container.sh"' in preflight
    assert "--container --check" in preflight
    for source, phase in ((doh, "bootstrap"), (ali, "ali"), (cisco, "cisco")):
        assert "--container --prepare-" + phase in source
    assert "timeout 15 nslookup -type=A example.org" in setup
    assert "if: always()" in workflow.split("      - name: Cleanup test resources\n", 1)[1]
    cleanup = inline_run(workflow, "Cleanup test resources")
    assert 'docker rm --force --volumes "$container" "$client" "$server"' in cleanup
    assert 'docker network rm "$network" "$lan" "$wan"' in cleanup
    validate_inline_steps(workflow, (*names, "Cleanup test resources",
                                     "Print OpenWrt module source"))
    display = inline_run(workflow, "Print OpenWrt module source")
    assert "cat -- '.github/workflows/(openwrt)test.yml'" in display
    # Verify shared helper preparation and original independent module dependencies.
    validate_step_chain(workflow, (
        ("openwrt_config_common_1", ("openwrt_create",)),
        ("openwrt_config_common_2", ("openwrt_config_common_1",)),
    ))
    validate_step_chain(workflow, (
        ('openwrt_wireless_delete_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_wireless_enable_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_wireless_disable_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_timesync_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_firewall_zones_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_firewall_allowlocal_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_network_globals_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_wan_dhcp_config_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_wan6_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_pppoe_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_dhcp_config_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_wireless_ap_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_dropbear_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_crontab_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_led_script_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_system_led_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_nginx_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_nginx_template_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_squid_hosts_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_chrony_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_wifi_script_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_reboot_script_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_docker_config_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_ipv6_gw_monitor_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_lan_dns_address_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_dns_recovery_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_dns_lan_apply_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_activate_ali_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_bridge_device_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_vlan_device_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_bridge_vlan_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_static_interface_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_dhcp_leases_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_wireless_radio_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_wireless_sta_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_wireless_bind_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_dhcpv6_relay_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_firewall_custom_test', ('openwrt_create', 'openwrt_config_common_2')),
        ('openwrt_unmanaged_interface_test', ('openwrt_create', 'openwrt_config_common_2')),
    ))
    module_steps = (
        'Module network_wireless_delete (CONFIG_ONLY)',
        'Module etc_wireless_enable (CONFIG_ONLY)',
        'Module etc_wireless_disable (CONFIG_ONLY)',
        'Module system_general_timesync (CONFIG_ONLY)',
        'Module network_firewall_zones (CONFIG_ONLY)',
        'Module network_firewall_rule_allowlocal (CONFIG_ONLY)',
        'Module network_globals_ula (CONFIG_ONLY)',
        'Module network_interface_wan (CONFIG_ONLY)',
        'Module network_interface_wan6 (CONFIG_ONLY)',
        'Module network_interface_pppoe (CONFIG_ONLY)',
        'Module network_interface_dhcp (CONFIG_ONLY)',
        'Module network_wireless_ap (CONFIG_ONLY)',
        'Module system_admin_dropbear (CONFIG_ONLY)',
        'Module etc_crontab (CONFIG_ONLY)',
        'Module etc_led (CONFIG_ONLY)',
        'Module etc_system_led (CONFIG_ONLY)',
        'Module etc_config_nginx (CONFIG_ONLY)',
        'Module etc_config_nginx_template (CONFIG_ONLY)',
        'Module etc_squid_hosts (CONFIG_ONLY)',
        'Module etc_chrony (CONFIG_ONLY)',
        'Module etc_wifi_sh (CONFIG_ONLY)',
        'Module etc_reboot_sh (CONFIG_ONLY)',
        'Module etc_config_docker (CONFIG_ONLY)',
        'Module create_ipv6_gw_monitor (CONFIG_ONLY)',
        'Module network_lan_dns_address (CONFIG_ONLY)',
        'Module install_recovery (CONFIG_ONLY)',
        'Module apply (CONFIG_ONLY)',
        'Module activate_ali (CONFIG_ONLY)',
        'Module network_device_bridge (CONFIG_ONLY)',
        'Module network_device_vlan (CONFIG_ONLY)',
        'Module network_bridge_vlan_add (CONFIG_ONLY)',
        'Module network_interface_static (CONFIG_ONLY)',
        'Module network_dhcp_leases (CONFIG_ONLY)',
        'Module network_wireless_radio (CONFIG_ONLY)',
        'Module network_wireless_sta (CONFIG_ONLY)',
        'Module network_wireless_bind (CONFIG_ONLY)',
        'Module network_dhcpv6_relay (CONFIG_ONLY)',
        'Module network_firewall_rule_custom (CONFIG_ONLY)',
        'Module network_interface_unmanaged (CONFIG_ONLY)',
        'Module owrt_chrony_status (DEFERRED)',
        'Module install_compat_binary (DEFERRED)',
        'Module install_quad9_init (DEFERRED)',
        'Module activate_quad9_compat (DEFERRED)',
    )
    module_names = tuple("(R3) " + name for name in module_steps)
    helper_names = tuple("(R3) Prepare shared configuration helpers " + str(i) + "/2"
                         for i in (1, 2))
    validate_inline_steps(workflow, (*helper_names, *module_names))
    common = ""
    for name, marker in zip(helper_names, ("OPENWRT_COMMON_1", "OPENWRT_COMMON_2")):
        common += inline_run(workflow, name).split("<<'" + marker + "'\n", 1)[1].split(
            "\n" + marker + "\n", 1)[0] + "\n"
    for name in module_names:
        if "(CONFIG_ONLY)" not in name:
            continue
        call = inline_run(workflow, name)
        module = name.split()[2]
        assert module + "() {" in call
        assert "--container " + module in call
        assert 'cat "$RUNNER_TEMP/openwrt-config-common.sh"' in call
        body = call.split("<<'OPENWRT_MODULE'\n", 1)[1].split("\nOPENWRT_MODULE\n", 1)[0] + "\n"
        result = subprocess.run(["bash", "-n"], input=common + body,
                                text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
    deferred_modules = (
        'Module owrt_chrony_status (DEFERRED)',
        'Module install_compat_binary (DEFERRED)',
        'Module install_quad9_init (DEFERRED)',
        'Module activate_quad9_compat (DEFERRED)',
    )
    for name in deferred_modules:
        block = workflow.split("      - name: (R3) " + name + "\n", 1)[1]
        block = block.split("\n      - name:", 1)[0]
        assert "        if: ${{ false }}" in block
    script = preflight.split("<<'OPENWRT_DNS_CORE'\n", 1)[1].split(
        "\nOPENWRT_DNS_CORE\n", 1)[0] + "\n"
    for phase in ("bootstrap", "ali", "cisco"):
        assert "--prepare-" + phase in script
    result = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr



def write_warp_test_fixtures(root):
    relative_paths = (
        ".github/workflows/" + WARP_WORKFLOW_NAME,
        ".github/workflows/" + OPENWRT_WORKFLOW_NAME,
        ".github/workflows/" + COMPILER_WORKFLOW_NAME,
        ".github/workflows/" + COMPILER_IMAGE_WORKFLOW_NAME,
        ".github/workflows/" + WIN7_CLI_WORKFLOW_NAME,
        ".github/workflows/(fgo)test.yml",
    )
    for relative in relative_paths:
        source = ROOT / relative
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")


def script_for(job, name):
    block = job_blocks(TEXT)[job]
    step = block.split("    - name: " + name + "\n", 1)[1].split("    - name:", 1)[0]
    match = re.search(r"^      run: (?:&[\w-]+ )?\|[-+]?\n((?:        [^\n]*\n|\n)*)", step, re.MULTILINE)
    if not match:
        raise ValueError("Missing literal shell for " + name)
    return textwrap.dedent(match[1])


class WorkflowContractTests(unittest.TestCase):
    def test_graph_and_planning_validation(self):
        validate_workflow(ROOT)
        for source in [TEXT.replace('python3 -m unittest discover','echo skipped tests'),
                       TEXT.replace('  plan:\n','  plan:\n    continue-on-error: true\n',1),
                       TEXT.replace('needs.plan.outputs.build','needs.plan.outputs.retired')]:
            with tempfile.TemporaryDirectory() as directory:
                root=Path(directory)
                flow=root/'.github/workflows'
                flow.mkdir(parents=True)
                (flow/'gpt_dev.yml').write_text(source)
                (flow/'download_artifact.yml').write_text('jobs:\n  pull-image:\n')
                write_warp_test_fixtures(root)
                with self.assertRaises(AssertionError):
                    validate_workflow(root)

    def test_manual_tool_reusable_references_are_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            flow=root/'.github/workflows'
            flow.mkdir(parents=True)
            (flow/'gpt_dev.yml').write_text(TEXT)
            (flow/'download_artifact.yml').write_text('jobs:\n  pull-image:\n    uses: ./.github/workflows/retired.yml\n')
            write_warp_test_fixtures(root)
            with self.assertRaisesRegex(AssertionError,'Dangling reusable'):
                validate_workflow(root)

    def test_openwrt_apk_retry_is_bounded_and_requires_complete_index(self):
        workflow = (ROOT / ".github/workflows" / OPENWRT_WORKFLOW_NAME).read_text(encoding="utf-8")
        source = inline_run(workflow, "(R1) Test OpenWrt APK")
        body = source.split("for attempt in 1 2 3;", 1)[1].split(
            "timeout 60s apk add tree", 1)[0]
        body = "for attempt in 1 2 3;" + body + "timeout 60s apk add tree\n"
        harness = """
updates=0
apk() {
    case "$1" in
        update)
            updates=$((updates + 1))
            echo "UPDATE $updates"
            test "$updates" -gt "$FAIL_UPDATES"
            ;;
        add)
            echo "INSTALL"
            ;;
        *) return 2 ;;
    esac
}
timeout() { shift; "$@"; }
sleep() { :; }
"""
        for failures, attempts, success in ((0, 1, True), (1, 2, True), (2, 3, True), (3, 3, False)):
            with self.subTest(failures=failures):
                result = subprocess.run(
                    ["sh", "-es"], input=harness + body, text=True, capture_output=True,
                    env=dict(os.environ, FAIL_UPDATES=str(failures)))
                self.assertEqual(result.returncode == 0, success, result.stderr)
                self.assertEqual(result.stdout.count("UPDATE "), attempts)
                self.assertEqual("INSTALL" in result.stdout, success)

    def test_warp_adguard_workflow_isolated_and_secret_only(self):
        validate_warp_adguard_contract(ROOT)

    def test_only_targets_is_public_and_other_builders_are_absent(self):
        inputs=TEXT.split('  workflow_dispatch:\n    inputs:\n',1)[1].split('\npermissions:',1)[0]
        self.assertEqual(set(re.findall(r'^      ([a-z_]+):',inputs,re.MULTILINE)),{'targets'})
        self.assertIn('default: vlmcsd',inputs)
        for old in ['execution_route','GPT_STAGING','custom_env','force_push','publish:','may_publish:',
                    'needs.plan.outputs.verify','env-indocker','--load','free_disk_before_compress']:
            self.assertNotIn(old,TEXT)
        for name in ['container-build','diagnostic-layers','diagnostic-platforms','diagnostic-collect','diagnostic-validate']:
            self.assertIn("needs.plan.outputs.build == 'true'",job_blocks(TEXT)[name])
        for name in ['fetch-versions','monitor']:
            self.assertIn("needs.plan.outputs.monitor == 'true'",job_blocks(TEXT)[name])

    def test_publication_is_isolated_from_builds_and_requires_acceptance(self):
        self.assertNotRegex(TEXT,r'\b(?:docker\s+(?:login|push)|gh\s+release|git\s+push)\b')
        blocks = job_blocks(TEXT)
        publisher = blocks.pop('publish-image')
        self.assertNotRegex(''.join(blocks.values()), r'--dest-creds|release-action|secrets\.')
        self.assertEqual(dependencies(publisher), {'runner-image', 'plan', 'container-build', 'diagnostic-validate'})
        for guard in ("!cancelled()", "github.ref == 'refs/heads/main'",
                      "github.repository == 'Grinch27/docker-builder'",
                      "needs.plan.outputs.build == 'true'",
                      "needs.diagnostic-validate.result == 'success'"):
            self.assertIn(guard, publisher)
        self.assertIn('pattern: container-acceptance-${{ matrix.app_branch }}-${{ matrix.tag_repo }}-a*', publisher)
        self.assertIn('scripts/ci/publish-accepted-image.sh', publisher)
        self.assertEqual(set(re.findall(r'secrets\.([A-Z_]+)', publisher)),
                         {'DOCKER_USERNAME', 'DOCKER_PASSWORD'})
        planner=(ROOT/'scripts/ci/workflow_plan.py').read_text()
        self.assertNotIn('head_commit',planner)
        self.assertNotIn('GITHUB_EVENT_PATH',planner)
        self.assertIn('127.0.0.1:5000',TEXT)
        self.assertIn("cron: '17 1 * * *'",TEXT)

    def test_daemon_is_host_socket_only_and_storage_is_observed(self):
        block=job_blocks(TEXT)['container-build']
        self.assertIn('/var/run/docker.sock:/var/run/docker.sock',block)
        self.assertIn('DOCKER_HOST: unix:///var/run/docker.sock',block)
        for old in ['dockerd --host','service docker','daemon.json','--pid=host','gcc_install']:
            self.assertNotIn(old,block)
        self.assertIn('docker-ce-cli docker-buildx-plugin',block)
        self.assertIn('.DockerRootDir',block)
        self.assertIn('src=$root,dst=/data,readonly',block)
        self.assertIn('needs.runner-image.outputs.CONTAINER_IMAGE',block)

    def test_all_inline_shell_parses(self):
        scripts=re.findall(r'^      run: (?:&[\w-]+ )?\|[-+]?\n((?:        [^\n]*\n|\n)*)',TEXT,re.MULTILINE)
        self.assertGreater(len(scripts),15)
        for index,source in enumerate(scripts):
            source=re.sub(r'\$\{\{.*?\}\}','CONTEXT',textwrap.dedent(source))
            with self.subTest(script=index):
                result=subprocess.run(['bash','-n'],input=source,text=True,capture_output=True)
                self.assertEqual(result.returncode,0,result.stderr)

    def diagnostic_result(self,mutate=None):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            files={'diagnostics-layer-summary/base_layers.json':{'alpine:latest':['sha256:a']},
                   'diagnostics-layer-summary/aggregated_layers.json':{'Layers':['sha256:a']}}
            for arch in ['amd64','arm64']:
                files[f'layers-alpine-{arch}/layers.json']=['sha256:a']
                files[f'layer-info-alpine-{arch}/image_alpine.json']=dict(image='alpine:latest',architecture=arch,raw_data={'Layers':['sha256:a']})
            needs={k:{'result':'success'} for k in ['diagnostic-layers','diagnostic-platforms','diagnostic-collect']}
            if mutate:
                mutate(files,needs)
            for name,data in files.items():
                path=root/'diagnostic-contracts'/name
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text(json.dumps(data))
            env=dict(os.environ,RUNNER_TEMP=directory,DIAGNOSTIC_IMAGES='["alpine:latest"]',JOB_RESULTS=json.dumps(needs))
            return subprocess.run(['bash','-e','-o','pipefail'],input=script_for('diagnostic-validate','Check selected diagnostic contracts'),env=env,capture_output=True,text=True)

    def test_shared_diagnostic_gate_checks_actual_contracts(self):
        result=self.diagnostic_result()
        self.assertEqual(result.returncode,0,result.stderr)
        cases=[lambda f,n:f.pop('layer-info-alpine-arm64/image_alpine.json'),
               lambda f,n:f['layer-info-alpine-arm64/image_alpine.json'].update(architecture='amd64'),
               lambda f,n:f['diagnostics-layer-summary/base_layers.json'].clear(),
               lambda f,n:f['diagnostics-layer-summary/aggregated_layers.json'].update(Layers=[])]
        for change in cases:
            self.assertNotEqual(self.diagnostic_result(change).returncode,0)
        for job in ['diagnostic-layers','diagnostic-platforms','diagnostic-collect']:
            for status in ['failure','cancelled','skipped']:
                self.assertNotEqual(self.diagnostic_result(lambda f,n:n[job].update(result=status)).returncode,0)

    def test_actual_image_platform_gate_handles_variants_and_wrong_images(self):
        source=script_for('container-build','Test, compare and export every configured platform')
        gate=source.split('  phase=platform\n',1)[1].split('  phase=test\n',1)[0]
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'image.json'
            cases=[('linux/amd64','linux','amd64','',True),('linux/arm64','linux','arm64','v8',True),
                   ('linux/386','linux','386','',True),('linux/arm/v7','linux','arm','v7',True),
                   ('linux/arm/v7','linux','arm','v6',False),('linux/arm64','linux','amd64','',False),
                   ('linux/amd64','windows','amd64','',False)]
            for platform,os_name,arch,variant,accepted in cases:
                path.write_text(json.dumps([dict(Os=os_name,Architecture=arch,Variant=variant)]))
                result=subprocess.run(['bash','-e','-u','-o','pipefail'],input=gate,text=True,capture_output=True,
                                      env=dict(os.environ,evidence=directory,platform=platform))
                self.assertEqual(result.returncode==0,accepted,result.stderr)

    def pipeline(self,root,test_exit='0',baseline='missing',platforms='linux/amd64',test_version='1.0',image_version='1.0'):
        import io
        import tarfile
        tools=root/'bin'
        tools.mkdir()
        work=root/'app/test'
        work.mkdir(parents=True)
        (work/'test.sh').write_text('echo version=1.0\n')
        for platform in platforms.split(','):
            fixture=root/(platform.replace('/','_')+'.tar')
            with tarfile.open(fixture,'w') as archive:
                for name,data in {'manifest.json':json.dumps([dict(Config='config.json',Layers=['layer.tar'])]).encode(),
                                  'config.json':json.dumps(dict(os='linux',architecture=platform.split('/')[1])).encode(),
                                  'layer.tar':b'fixture'}.items():
                    item=tarfile.TarInfo(name)
                    item.size=len(data)
                    archive.addfile(item,io.BytesIO(data))
        docker=tools/'docker'
        docker.write_text('#!'+sys.executable+'\n'+textwrap.dedent('''
            import json,os,shutil,sys
            a=sys.argv[1:]
            if a[:2]==['image','inspect']:
                assert '--platform' in a, 'Inspect must select a platform explicitly'
                platform=a[a.index('--platform')+1]
                print(json.dumps([dict(Os='linux',Architecture=platform.split('/')[1],Config={'Labels':{'version':os.environ['IMAGE_VERSION']}})]))
            elif a[:2]==['image','save']:
                platform=a[a.index('--platform')+1]
                shutil.copyfile(os.path.join(os.environ['FIXTURE_ROOT'],platform.replace('/','_')+'.tar'),a[a.index('--output')+1])
            elif a and a[0]=='exec':
                print('version='+os.environ['TEST_VERSION'])
                sys.exit(int(os.environ['TEST_EXIT']))
        '''))
        docker.chmod(0o755)
        python=tools/'python3'
        python.write_text('#!/bin/sh\ncase "$1" in *materialize_test_hooks.py) exit 0;; esac\nexec '+shlex.quote(sys.executable)+' "$@"\n')
        python.chmod(0o755)
        metadata=root/'metadata'
        metadata.mkdir()
        (metadata/'baseline.json').write_text(json.dumps({'registries':{k:{'status':baseline} for k in ['dockerhub','ghcr']}}))
        output=root/'output'
        output.mkdir()
        env=dict(os.environ,PATH=str(tools)+':'+os.environ['PATH'],PATH_app=str(work.parent),PATH_self=str(ROOT),
                 PATH_output=str(output),PATH_metadata=str(metadata),arch_branch=platforms,registry_local='127.0.0.1:5000',
                 repo_dockerhub='example/image',tag_repo='latest',app_branch='fixture',version='1.0',GITHUB_SHA='fixture-sha',
                 FIXTURE_ROOT=str(root),TEST_EXIT=test_exit,TEST_VERSION=test_version,IMAGE_VERSION=image_version)
        return subprocess.run(['bash','-e','-u','-o','pipefail'],cwd=ROOT,env=env,capture_output=True,text=True,
                              input=script_for('container-build','Test, compare and export every configured platform'))

    def test_real_container_pipeline_exports_verified_success_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            result=self.pipeline(root)
            self.assertEqual(result.returncode,0,result.stderr)
            record=json.loads((root/'metadata/linux_amd64/result.json').read_text())
            self.assertEqual((record['platform'],record['phase'],record['exit_code']),('linux/amd64','complete',0))
            exports=json.loads((root/'metadata/exports.json').read_text())['archives']
            self.assertEqual(len(exports),1)
            self.assertTrue((root/'output'/exports[0]['filename']).is_file())

    def test_three_platforms_are_inspected_tested_and_exported_independently(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            platforms='linux/amd64,linux/arm64,linux/386'
            result=self.pipeline(root,platforms=platforms)
            self.assertEqual(result.returncode,0,result.stderr)
            exports=json.loads((root/'metadata/exports.json').read_text())['archives']
            self.assertEqual({row['platform'] for row in exports},set(platforms.split(',')))
            self.assertEqual(len({row['sha256'] for row in exports}),3)

    def test_test_failure_and_unknown_comparison_fail_without_exporting(self):
        for code,status,phase in [('7','missing','test'),('0','unobservable','compare')]:
            with tempfile.TemporaryDirectory() as directory:
                root=Path(directory)
                result=self.pipeline(root,code,status)
                self.assertNotEqual(result.returncode,0)
                record=json.loads((root/'metadata/linux_amd64/result.json').read_text())
                self.assertEqual(record['phase'],phase)
                self.assertNotEqual(record['exit_code'],0)
                self.assertEqual(json.loads((root/'metadata/exports.json').read_text())['archives'],[])

    def test_actual_and_image_label_versions_must_match_build_metadata(self):
        for actual,label in [('2.0','1.0'),('1.0','2.0'),('1.0',''),('unknown','1.0')]:
            with self.subTest(actual=actual,label=label), tempfile.TemporaryDirectory() as directory:
                root=Path(directory)
                result=self.pipeline(root,test_version=actual,image_version=label)
                self.assertNotEqual(result.returncode,0)
                record=json.loads((root/'metadata/linux_amd64/result.json').read_text())
                self.assertEqual(record['phase'],'version')
                self.assertNotEqual(record['exit_code'],0)
                self.assertEqual(json.loads((root/'metadata/exports.json').read_text())['archives'],[])
                self.assertEqual(list((root/'output').iterdir()),[])

    def monitor_probe(self,root,fail_stage='',probe_output='version=1.0',probe_exit='0',missing=False,platforms='linux/amd64,linux/arm64'):
        tools=root/'bin'
        tools.mkdir()
        work=root/'application/fixture'
        (work/'meta-app').mkdir(parents=True)
        if not missing:
            (work/'meta-app/meta-app.sh').write_text('echo fixture\n')
        docker=tools/'docker'
        docker.write_text('#!'+sys.executable+'\n'+textwrap.dedent("""
            import os,sys
            stage=sys.argv[1]
            with open(os.environ['CALLS'], 'a') as log:
                log.write(stage+'\\n')
            if stage=='exec':
                sys.stdout.buffer.write(bytes.fromhex(os.environ['PROBE_HEX'])+b'\\n')
                sys.exit(int(os.environ['PROBE_EXIT']))
            if stage==os.environ['FAIL_STAGE']:
                print('fixture '+stage+' failed',file=sys.stderr)
                sys.exit(7)
        """))
        docker.chmod(0o755)
        python=tools/'python3'
        python.write_text('#!/bin/sh\nexit "$MATERIALIZE_EXIT"\n')
        python.chmod(0o755)
        env=dict(os.environ,PATH=str(tools)+':'+os.environ['PATH'],CALLS=str(root/'calls'),
                 GITHUB_WORKSPACE=str(ROOT),GITHUB_OUTPUT=str(root/'output'),RUNNER_TEMP=str(root),
                 app_branch='fixture',tag_repo='latest',repo_dockerhub='example/image',platform_prefer='linux/amd64',
                 container_name='version-meta-app',arch_branch=platforms,base_image='fixture:base',
                 FAIL_STAGE=fail_stage,PROBE_HEX=probe_output.encode().hex(),PROBE_EXIT=probe_exit,
                 MATERIALIZE_EXIT='7' if fail_stage=='materialize' else '0')
        result=subprocess.run(['bash','-e','-o','pipefail'],input=script_for('fetch-versions','Collect version from meta-app scripts'),
                              env=env,cwd=work,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        return json.loads((root/'app-version/version-fixture.json').read_text())

    def test_monitor_success_preserves_version_and_platform_selection(self):
        for platforms,expected in [('linux/amd64,linux/arm64','linux/amd64'),('linux/arm64','linux/arm64')]:
            with self.subTest(platforms=platforms), tempfile.TemporaryDirectory() as directory:
                root=Path(directory)
                record=self.monitor_probe(root,probe_output='version=old\nversion=1.0=build',platforms=platforms)
                self.assertEqual((record['status'],record['version'],record['platform_used']),('success','1.0=build',expected))
                self.assertIn('rm',(root/'calls').read_text().splitlines())
                self.assertIn('version=1.0=build',(root/'app-version/probe-fixture.log').read_text())

    def test_monitor_failures_keep_status_and_do_not_trust_partial_versions(self):
        cases=[('materialize','0','materialize_failed'),('pull','0','pull_failed'),
               ('run','0','run_failed'),('cp','0','copy_failed'),('','7','probe_failed')]
        for stage,code,expected in cases:
            with self.subTest(stage=stage,code=code), tempfile.TemporaryDirectory() as directory:
                root=Path(directory)
                record=self.monitor_probe(root,fail_stage=stage,probe_output='version=9.9',probe_exit=code)
                self.assertEqual((record['status'],record['version']),(expected,'unknown'))
                self.assertIn('rm',(root/'calls').read_text().splitlines())

    def test_monitor_missing_and_invalid_versions_are_explicit(self):
        cases=[(True,'version=1.0','meta_app_missing'),(False,'','version_invalid'),
               (False,'version= UNKNOWN ','version_invalid'),(False,'version=null','version_invalid'),
               (False,'version=1.0\r','version_invalid'),(False,'version=1.0\0suffix','version_invalid')]
        for missing,output,status in cases:
            with self.subTest(missing=missing,output=output), tempfile.TemporaryDirectory() as directory:
                record=self.monitor_probe(Path(directory),missing=missing,probe_output=output)
                self.assertEqual((record['status'],record['version']),(status,'unknown'))

    def test_meta_probe_failure_cannot_emit_valid_platform_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'app/meta-app').mkdir(parents=True)
            (root/'app/meta-app/meta-app.sh').write_text('echo version=1.0\n')
            (root/'bin').mkdir()
            docker=root/'bin/docker'
            docker.write_text('#!/bin/sh\nif [ "$1" = exec ]; then echo version=1.0; exit 7; fi\nexit 0\n')
            docker.chmod(0o755)
            python=root/'bin/python3'
            python.write_text('#!/bin/sh\nexit 0\n')
            python.chmod(0o755)
            (root/'metadata').mkdir()
            env=dict(os.environ,PATH=str(root/'bin')+':'+os.environ['PATH'],PATH_app=str(root/'app'),
                     PATH_metadata=str(root/'metadata'),app_branch='fixture',tag_repo='latest',arch_branch='linux/amd64',
                     base_image='fixture:base',build_arg='')
            result=subprocess.run(['bash'],input=script_for('container-build','Probe Meta-app on every configured platform'),
                                  env=env,cwd=ROOT,capture_output=True,text=True)
            self.assertEqual(result.returncode,7,result.stderr)
            self.assertEqual(json.loads((root/'metadata/meta-app.json').read_text())['platforms'],[])

    def test_final_gate_rejects_missing_failed_or_skipped_stages(self):
        stages=['meta-app','buildx','registry','build','test-export','free-storage','compress','split','verify-outputs','report']
        steps={k:{'conclusion':'success'} for k in stages}
        script=script_for('container-build','Enforce complete Container acceptance')
        expected = dict(app_branch='novnc_alpine', tag_repo='latest',
                        repo_dockerhub='grinch27/novnc', publish_tag='alpine', version='1.6.0-r1')
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / 'acceptance.json'
            env = dict(os.environ, **expected, GITHUB_SHA='fixture-sha',
                       PATH_metadata=directory, arch_branch='linux/amd64,linux/arm64')

            def check(data):
                return subprocess.run(['bash'], input=script,
                                      env=dict(env, STEP_RESULTS=json.dumps(data)),
                                      capture_output=True, text=True)

            for key in stages:
                for status in ['failure','skipped','cancelled']:
                    self.assertNotEqual(check(dict(steps, **{key: {'conclusion': status}})).returncode, 0)
                    self.assertFalse(marker.exists())
            result = check(steps)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(marker.read_text()), dict(expected, sha='fixture-sha',
                             platforms=['linux/amd64', 'linux/arm64']))

    def test_manual_artifact_tool_remains_nonpublishing(self):
        manual=(ROOT/'.github/workflows/download_artifact.yml').read_text()
        self.assertIn('  download:',manual)
        self.assertIn('  pull-image:',manual)
        self.assertIn('verify_image_archive.py',manual)
        self.assertNotIn('docker push ',manual)
        self.assertNotIn('gh release ',manual)


if __name__ == '__main__':
    unittest.main()
