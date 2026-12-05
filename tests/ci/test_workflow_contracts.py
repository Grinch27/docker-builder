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
    expected = {"gpt_dev.yml", "download_artifact.yml", WARP_WORKFLOW_NAME, OPENWRT_WORKFLOW_NAME}
    assert files == expected, f"Expected exactly four workflows, got {sorted(files)}"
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
    print(f"Unified Job graph: PASS ({len(blocks)} core Jobs, 4 workflows total)")



def validate_warp_adguard_contract(root):
    flow = root / ".github/workflows" / WARP_WORKFLOW_NAME
    workflow = flow.read_text(encoding="utf-8")
    required_secrets = {
        "APP_WARP_CLI_ORGANIZATION",
        "APP_WARP_CLI_CLIENT_ID",
        "APP_WARP_CLI_CLIENT_SECRET",
        "APP_ADGUARDVPN_CLI_USERNAME",
        "APP_ADGUARDVPN_CLI_PASSWORD",
    }
    expected_triggers = (
        "\n'on':\n"
        "  workflow_dispatch:\n"
        "  push:\n"
        "    branches:\n"
        "      - main\n"
        "    paths:\n"
        f"      - '.github/workflows/{WARP_WORKFLOW_NAME}'\n"
        "      - 'scripts/ci/setup_dnscrypt_runner.sh'\n"
        "      - 'scripts/ci/inspect_chrony_runner.sh'\n"
        "      - 'scripts/ci/verify_dnscrypt_runner.sh'\n"
        "      - 'scripts/ci/test_warp_adguard_simple.sh'\n"
        "      - 'tests/integration/warp-adguard/**'\n\n"
    )
    assert expected_triggers in workflow, "WARP/AdGuard triggers must include the workflow and its direct test dependencies"
    assert "permissions: write-all" in workflow
    assert set(re.findall(r"\$\{\{\s*secrets\.([A-Za-z0-9_]+)\s*\}\}", workflow)) == required_secrets
    for name in required_secrets:
        assert workflow.count("${{ secrets." + name + " }}") == 1, f"Secret should be scoped only to integration test: {name}"
    for removed_step in ("Check runner capabilities", "Prepare runtime secret files", "Remove runtime secrets"):
        assert removed_step not in workflow, f"Obsolete workflow step remains: {removed_step}"
    assert "Cleanup integration containers" in workflow
    assert "        if: always()" in workflow
    assert "actions/checkout@main" in workflow
    assert not re.search(r"\b(?:docker\s+(?:login|push)|gh\s+release|git\s+push)\b", workflow)
    assert "DOCKER_USERNAME" not in workflow and "DOCKER_PASSWORD" not in workflow
    assert "env: &vpn_secrets" in workflow and workflow.count("env: *vpn_secrets") == 2
    assert "needs: runner-image" in workflow
    assert "needs.runner-image.outputs.RUNNER_IMAGE" in workflow
    assert "steps.checkout.outcome == 'success'" in workflow
    assert workflow.count("continue-on-error: true") == 2
    assert workflow.count("steps.setup_dnscrypt.outcome == 'success'") == 1
    assert workflow.count("steps.inspect_chrony.outcome == 'success'") == 1
    assert "steps.verify_dnscrypt.outcome" not in workflow
    assert workflow.count("if: ${{ !cancelled() && steps.checkout.outcome == 'success' }}") == 3
    assert "if: ${{ !cancelled() && steps.build_warp.outcome == 'success' }}" in workflow
    assert "if: ${{ !cancelled() && steps.build_adguard.outcome == 'success' }}" in workflow
    assert "steps.build_warp.outcome == 'success'" in workflow
    assert "steps.build_adguard.outcome == 'success'" in workflow
    setup_offset = workflow.index("bash scripts/ci/setup_dnscrypt_runner.sh")
    chrony_offset = workflow.index("bash scripts/ci/inspect_chrony_runner.sh")
    warp_build_offset = workflow.index("Build Cloudflare WARP image")
    adguard_build_offset = workflow.index("Build AdGuard VPN CLI image")
    verify_offset = workflow.index("bash scripts/ci/verify_dnscrypt_runner.sh")
    first_test_offset = workflow.index("bash scripts/ci/test_warp_adguard_simple.sh warp-standalone")
    assert setup_offset < chrony_offset < warp_build_offset < adguard_build_offset < verify_offset < first_test_offset
    assert "steps.adguard_standalone.outcome == 'success'" in workflow
    assert "steps.warp_standalone.outcome == 'success' && steps.adguard_without_warp.outcome == 'success'" in workflow
    assert "test_warp_adguard.sh" not in workflow
    steps = ("warp-standalone", "adguard-standalone", "without-warp", "with-warp", "cleanup")
    offsets = [workflow.index("bash scripts/ci/test_warp_adguard_simple.sh " + step) for step in steps]
    assert offsets == sorted(offsets)

    folder = root / "tests/integration/warp-adguard"
    compose = (folder / "simple-compose.yml").read_text(encoding="utf-8")
    services = compose.split("services:\n", 1)[1].split("\nsecrets:\n", 1)[0]
    assert re.findall(r"^  ([a-z0-9_-]+):\s*$", services, re.MULTILINE) == ["warp", "adguard"]
    assert 'network_mode: "${ADGUARD_NETWORK_MODE:-bridge}"' in compose
    assert "/dev/net/tun:/dev/net/tun" in compose
    assert "NET_ADMIN" in compose and "NET_RAW" in compose
    assert "3proxy" not in compose and "grinch27/curl" not in compose
    assert not re.search(r"^\s*(?:dns|ports|privileged):", compose, re.MULTILINE)
    warp_secrets = {"APP_WARP_CLI_ORGANIZATION", "APP_WARP_CLI_CLIENT_ID", "APP_WARP_CLI_CLIENT_SECRET"}
    assert "file:" not in compose and compose.count("mode: 0o400") == 3
    assert set(re.findall(r"^    environment: (APP_[A-Z_]+)$", compose, re.MULTILINE)) == warp_secrets
    assert "APP_ADGUARDVPN_CLI_" not in compose
    assert "adguard-data:/root/.local/share/adguardvpn-cli" in compose
    assert "volumes:\n  adguard-data: {}" in compose

    entrypoint = (folder / "simple-entrypoint.sh").read_text(encoding="utf-8")
    test_script = (root / "scripts/ci/test_warp_adguard_simple.sh").read_text(encoding="utf-8")
    assert 'adguardvpn-cli login > "$login_log" 2>&1 &' in entrypoint
    assert "authentication_available" in entrypoint
    assert "AdGuard CLI browser login started." in entrypoint
    assert "AdGuard CLI session reused." in entrypoint
    assert "adguardvpn-cli login --username" not in entrypoint
    assert "adguardvpn-cli logout" not in entrypoint
    assert "set-protocol quic" in entrypoint
    assert "set-debug-logging off" in entrypoint
    assert "set-bound-if-override CloudflareWARP" in entrypoint
    assert "<key>auto_connect</key><integer>1</integer>" in entrypoint
    assert "login_random" not in entrypoint and "set-dns " not in entrypoint
    assert 'ADGUARD_NETWORK_MODE=bridge WARP_ENABLED=0' in test_script
    assert 'ADGUARD_NETWORK_MODE="container:$WARP" WARP_ENABLED=1' in test_script
    assert "adguard_device_auth.py" in test_script and "authenticate_adguard" in test_script
    auth_script = (folder / "adguard_device_auth.py").read_text(encoding="utf-8")
    compile(auth_script, str(folder / "adguard_device_auth.py"), "exec")
    assert "APP_ADGUARDVPN_CLI_USERNAME" in auth_script
    assert "APP_ADGUARDVPN_CLI_PASSWORD" in auth_script
    assert "print(device_url" not in auth_script
    assert "otp_selectors" in auth_script and "use password|password" in auth_script
    assert "Prepare AdGuard device-code browser authentication" in workflow
    assert "selenium>=4.29,<5" in workflow
    assert "steps.adguard_auth_runtime.outcome == 'success'" in workflow
    assert test_script.count("wait_container_alive") == 5
    assert "sleep 180" not in test_script
    assert "State.ExitCode" in test_script and "State.Running" in test_script
    assert "timeout 15s getent ahostsv4" in test_script
    assert "Runner DNS lookup failed" in test_script
    assert "socks5h://127.0.0.1:14664" in test_script
    assert "nsenter" in test_script and "warp=(on|plus)" in test_script
    assert "docker compose logs" not in test_script

    dnscrypt_setup = (root / "scripts/ci/setup_dnscrypt_runner.sh").read_text(encoding="utf-8")
    chrony_inspect = (root / "scripts/ci/inspect_chrony_runner.sh").read_text(encoding="utf-8")
    dnscrypt_verify = (root / "scripts/ci/verify_dnscrypt_runner.sh").read_text(encoding="utf-8")
    assert 'DNSCRYPT_VERSION="2.1.21"' in dnscrypt_setup
    assert 'dnscrypt-proxy-linux_x86_64-${DNSCRYPT_VERSION}.tar.gz' in dnscrypt_setup
    assert 'DNSCRYPT_BINARY_PATH="/usr/sbin/dnscrypt-proxy"' in dnscrypt_setup
    assert 'server_names = ["google", "google-alt"]' in dnscrypt_setup
    assert "doh_servers = true" in dnscrypt_setup
    assert "dnscrypt_servers = false" in dnscrypt_setup
    assert "ignore_system_dns = true" in dnscrypt_setup
    assert "DNS=127.0.0.1" in dnscrypt_setup
    assert "FallbackDNS=" in dnscrypt_setup
    assert "Domains=~." in dnscrypt_setup
    assert "systemctl restart systemd-resolved.service" in dnscrypt_setup
    assert 'config["dns"] = [gateway]' in dnscrypt_setup
    assert "systemctl restart docker.service" in dnscrypt_setup
    assert "Google-reported ECS prefix" in dnscrypt_setup
    assert not re.search(r"^\s*edns_client_subnet\s*=", dnscrypt_setup, re.MULTILINE)
    assert "chronyc tracking" in chrony_inspect
    assert "chronyc sources -v" in chrony_inspect
    assert "chronyc sourcestats -v" in chrony_inspect
    assert "systemctl restart" not in chrony_inspect
    assert "apt-get install" not in chrony_inspect
    assert "docker run --rm --network bridge" in dnscrypt_verify
    assert 'nameserver ${bridge_gateway}' in dnscrypt_verify
    assert "getent hosts example.com" in dnscrypt_verify
    for source in (dnscrypt_setup, chrony_inspect, dnscrypt_verify):
        assert "APP_" not in source

    for source, shell in (
        (entrypoint, "sh"),
        (test_script, "bash"),
        (dnscrypt_setup, "bash"),
        (chrony_inspect, "bash"),
        (dnscrypt_verify, "bash"),
    ):
        result = subprocess.run([shell, "-n"], input=source, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr


def validate_openwrt_contract(root):
    workflow = (root / ".github/workflows" / OPENWRT_WORKFLOW_NAME).read_text(encoding="utf-8")
    assert "permissions:\n  contents: read" in workflow
    assert "workflow_dispatch:" in workflow
    assert "schedule:" not in workflow
    assert "secrets." not in workflow
    assert "--load" in workflow and "local/openwrt:test" in workflow
    assert "bash application/openwrt/test-runtime.sh" in workflow
    assert "needs: runner-image" in workflow
    assert "needs.runner-image.outputs.RUNNER_IMAGE" in workflow
    assert "github.repository == 'Grinch27/docker-builder'" in workflow
    assert "github.ref == 'refs/heads/main'" in workflow
    assert "actions/upload-artifact@main" in workflow
    assert "Cleanup integration containers" in workflow
    assert "        if: always()" in workflow
    script = (root / "application/openwrt/test-runtime.sh").read_text(encoding="utf-8")
    assert "docker run" in script and "docker exec" in script
    for source in (workflow, script):
        assert not re.search(r"\b(?:docker\s+(?:login|push)|gh\s+release|git\s+push)\b", source)
        assert "--privileged" not in source and "--network host" not in source
    result = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


def write_warp_test_fixtures(root):
    relative_paths = (
        ".github/workflows/" + WARP_WORKFLOW_NAME,
        ".github/workflows/" + OPENWRT_WORKFLOW_NAME,
        "application/openwrt/test-runtime.sh",
        "tests/integration/warp-adguard/simple-compose.yml",
        "tests/integration/warp-adguard/simple-entrypoint.sh",
        "tests/integration/warp-adguard/adguard_device_auth.py",
        "scripts/ci/test_warp_adguard_simple.sh",
        "scripts/ci/setup_dnscrypt_runner.sh",
        "scripts/ci/inspect_chrony_runner.sh",
        "scripts/ci/verify_dnscrypt_runner.sh",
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

    def test_adguard_login_diagnostic_categories(self):
        entrypoint = (ROOT / "tests/integration/warp-adguard/entrypoint.sh").read_text(encoding="utf-8")
        classifier = entrypoint.split("login_failure_category() {", 1)[1].split("\n}\n", 1)[0]
        source = "login_failure_category() {" + classifier + "\n}\n"
        cases = {
            "unknown option": "cli-arguments",
            "too many requests": "rate-limited",
            "certificate verify failed": "tls",
            "connection timed out": "network",
            "invalid credentials": "account-rejected",
            "captcha required": "interaction-required",
            "license agreement": "agreement-required",
            "synthetic unclassified diagnostic": "unknown",
        }
        for message, expected in cases.items():
            with self.subTest(message=message):
                result = subprocess.run(
                    ["sh", "-c", source + 'login_failure_category "$1"', "fixture", message],
                    text=True, capture_output=True, check=True,
                )
                self.assertEqual(result.stdout.strip(), expected)
                self.assertEqual(result.stderr, "")


    def test_adguard_device_auth_rejects_invalid_url_and_missing_credentials(self):
        auth_script = ROOT / "tests/integration/warp-adguard/adguard_device_auth.py"
        environment = os.environ.copy()
        environment.pop("APP_ADGUARDVPN_CLI_USERNAME", None)
        environment.pop("APP_ADGUARDVPN_CLI_PASSWORD", None)

        invalid = subprocess.run(
            [sys.executable, str(auth_script)],
            input="https://example.com/\n",
            text=True,
            capture_output=True,
            env=environment,
        )
        self.assertEqual(invalid.returncode, 2)
        self.assertIn("invalid-device-url", invalid.stderr)
        self.assertNotIn("example.com", invalid.stderr)

        missing = subprocess.run(
            [sys.executable, str(auth_script)],
            input="https://auth.adguard.io/device_code?user_code=ABCD-1234\n",
            text=True,
            capture_output=True,
            env=environment,
        )
        self.assertEqual(missing.returncode, 2)
        self.assertIn("missing-credentials", missing.stderr)
        self.assertNotIn("ABCD-1234", missing.stderr)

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
) == 4
    assert "sleep 180" not in test_script
    assert "docker inspect --format '{{.State.Running}} {{.State.ExitCode}}'" in test_script
    assert "socks5h://127.0.0.1:14664" in test_script
    assert "nsenter" in test_script and "warp=(on|plus)" in test_script
    assert "docker compose logs" not in test_script

    dnscrypt_setup = (root / "scripts/ci/setup_dnscrypt_runner.sh").read_text(encoding="utf-8")
    chrony_inspect = (root / "scripts/ci/inspect_chrony_runner.sh").read_text(encoding="utf-8")
    dnscrypt_verify = (root / "scripts/ci/verify_dnscrypt_runner.sh").read_text(encoding="utf-8")
    assert 'DNSCRYPT_VERSION="2.1.21"' in dnscrypt_setup
    assert 'dnscrypt-proxy-linux_x86_64-${DNSCRYPT_VERSION}.tar.gz' in dnscrypt_setup
    assert 'DNSCRYPT_BINARY_PATH="/usr/sbin/dnscrypt-proxy"' in dnscrypt_setup
    assert 'server_names = ["google", "google-alt"]' in dnscrypt_setup
    assert "doh_servers = true" in dnscrypt_setup
    assert "dnscrypt_servers = false" in dnscrypt_setup
    assert "ignore_system_dns = true" in dnscrypt_setup
    assert "DNS=127.0.0.1" in dnscrypt_setup
    assert "FallbackDNS=" in dnscrypt_setup
    assert "Domains=~." in dnscrypt_setup
    assert "systemctl restart systemd-resolved.service" in dnscrypt_setup
    assert 'config["dns"] = [gateway]' in dnscrypt_setup
    assert "systemctl restart docker.service" in dnscrypt_setup
    assert "Google-reported ECS prefix" in dnscrypt_setup
    assert not re.search(r"^\s*edns_client_subnet\s*=", dnscrypt_setup, re.MULTILINE)
    assert "chronyc tracking" in chrony_inspect
    assert "chronyc sources -v" in chrony_inspect
    assert "chronyc sourcestats -v" in chrony_inspect
    assert "systemctl restart" not in chrony_inspect
    assert "apt-get install" not in chrony_inspect
    assert "docker run --rm --network bridge" in dnscrypt_verify
    assert 'nameserver ${bridge_gateway}' in dnscrypt_verify
    assert "getent hosts example.com" in dnscrypt_verify
    for source in (dnscrypt_setup, chrony_inspect, dnscrypt_verify):
        assert "APP_" not in source

    for source, shell in (
        (entrypoint, "sh"),
        (test_script, "bash"),
        (dnscrypt_setup, "bash"),
        (chrony_inspect, "bash"),
        (dnscrypt_verify, "bash"),
    ):
        result = subprocess.run([shell, "-n"], input=source, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr


def validate_openwrt_contract(root):
    workflow = (root / ".github/workflows" / OPENWRT_WORKFLOW_NAME).read_text(encoding="utf-8")
    assert "permissions:\n  contents: read" in workflow
    assert "workflow_dispatch:" in workflow
    assert "schedule:" not in workflow
    assert "secrets." not in workflow
    assert "--load" in workflow and "local/openwrt:test" in workflow
    assert "bash application/openwrt/test-runtime.sh" in workflow
    assert "needs: runner-image" in workflow
    assert "needs.runner-image.outputs.RUNNER_IMAGE" in workflow
    assert "github.repository == 'Grinch27/docker-builder'" in workflow
    assert "github.ref == 'refs/heads/main'" in workflow
    assert "actions/upload-artifact@main" in workflow
    assert "Cleanup integration containers" in workflow
    assert "        if: always()" in workflow
    script = (root / "application/openwrt/test-runtime.sh").read_text(encoding="utf-8")
    assert "docker run" in script and "docker exec" in script
    for source in (workflow, script):
        assert not re.search(r"\b(?:docker\s+(?:login|push)|gh\s+release|git\s+push)\b", source)
        assert "--privileged" not in source and "--network host" not in source
    result = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


def write_warp_test_fixtures(root):
    relative_paths = (
        ".github/workflows/" + WARP_WORKFLOW_NAME,
        ".github/workflows/" + OPENWRT_WORKFLOW_NAME,
        "application/openwrt/test-runtime.sh",
        "tests/integration/warp-adguard/simple-compose.yml",
        "tests/integration/warp-adguard/simple-entrypoint.sh",
        "tests/integration/warp-adguard/adguard_device_auth.py",
        "scripts/ci/test_warp_adguard_simple.sh",
        "scripts/ci/setup_dnscrypt_runner.sh",
        "scripts/ci/inspect_chrony_runner.sh",
        "scripts/ci/verify_dnscrypt_runner.sh",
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

    def test_adguard_login_diagnostic_categories(self):
        entrypoint = (ROOT / "tests/integration/warp-adguard/entrypoint.sh").read_text(encoding="utf-8")
        classifier = entrypoint.split("login_failure_category() {", 1)[1].split("\n}\n", 1)[0]
        source = "login_failure_category() {" + classifier + "\n}\n"
        cases = {
            "unknown option": "cli-arguments",
            "too many requests": "rate-limited",
            "certificate verify failed": "tls",
            "connection timed out": "network",
            "invalid credentials": "account-rejected",
            "captcha required": "interaction-required",
            "license agreement": "agreement-required",
            "synthetic unclassified diagnostic": "unknown",
        }
        for message, expected in cases.items():
            with self.subTest(message=message):
                result = subprocess.run(
                    ["sh", "-c", source + 'login_failure_category "$1"', "fixture", message],
                    text=True, capture_output=True, check=True,
                )
                self.assertEqual(result.stdout.strip(), expected)
                self.assertEqual(result.stderr, "")


    def test_adguard_device_auth_rejects_invalid_url_and_missing_credentials(self):
        auth_script = ROOT / "tests/integration/warp-adguard/adguard_device_auth.py"
        environment = os.environ.copy()
        environment.pop("APP_ADGUARDVPN_CLI_USERNAME", None)
        environment.pop("APP_ADGUARDVPN_CLI_PASSWORD", None)

        invalid = subprocess.run(
            [sys.executable, str(auth_script)],
            input="https://example.com/\n",
            text=True,
            capture_output=True,
            env=environment,
        )
        self.assertEqual(invalid.returncode, 2)
        self.assertIn("invalid-device-url", invalid.stderr)
        self.assertNotIn("example.com", invalid.stderr)

        missing = subprocess.run(
            [sys.executable, str(auth_script)],
            input="https://auth.adguard.io/device_code?user_code=ABCD-1234\n",
            text=True,
            capture_output=True,
            env=environment,
        )
        self.assertEqual(missing.returncode, 2)
        self.assertIn("missing-credentials", missing.stderr)
        self.assertNotIn("ABCD-1234", missing.stderr)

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
