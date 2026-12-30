"""Exercise the RSI workflow's real shell with disposable files and no registry credentials.

The catalog remains authoritative. These fixtures check selection, Mesh version failures
and the release boundary. Live acceptance requires a main push or manual run.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import textwrap
import unittest

import catalog

ROOT = Path(__file__).resolve().parents[2]
FLOW = (ROOT / ".github/workflows/(rsi-application)build.yml").read_text()


def step(title):
    block = FLOW.split("    - name: " + title + "\n", 1)[1].split("\n    - ", 1)[0]
    body = block.split("      run: |\n", 1)[1]
    return textwrap.dedent(re.split(r"\n(?= {0,7}\S)", body, maxsplit=1)[0])


def shell(script, **env):
    return subprocess.run(["bash", "-euo", "pipefail"], cwd=ROOT, input=script,
                          env={**os.environ, **env}, text=True, capture_output=True)


class ApplicationTests(unittest.TestCase):
    def test_selection(self):
        script = step("Plan the full platform list for each target")
        default = re.search(r"default: &initial_targets '([^']+)'", FLOW)[1]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "out"
            for request, count, platforms in [(default, 2, 4), ("cloudflare-warp", 1, 2),
                                              ("samba:alpine,curl", 2, 4), ("daily", 24, 42),
                                              ("adguardvpn-cli:release-python", 1, 2), ("all", 31, 54)]:
                path.write_text("")
                result = shell(script, TARGETS=request, GITHUB_EVENT_NAME="workflow_dispatch",
                               GITHUB_OUTPUT=str(path))
                self.assertEqual(result.returncode, 0, result.stderr)
                outputs = dict(line.split("=", 1) for line in path.read_text().splitlines())
                rows = json.loads(outputs["build_targets"])["include"]
                self.assertEqual(len(rows), count)
                self.assertEqual(sum(len(r["arch_branch"].split(",")) for r in rows), platforms)
                if request == default:
                    self.assertEqual([(r["repo_dockerhub"], r["publish_tag"]) for r in rows],
                                     [("grinch27/adguardvpn-cli", "release"),
                                      ("grinch27/cloudflare-warp", "latest")])
                    self.assertEqual(rows[0]["build_arg"], "update_channel=release")
                    for row in rows:
                        self.assertEqual(row["arch_branch"], "linux/amd64,linux/arm64")
            for bad in [" ", "adguardvpn-cli", "cloudflare-warp:mesh", "curl,curl:latest"]:
                result = shell(script, TARGETS=bad, GITHUB_EVENT_NAME="workflow_dispatch",
                               GITHUB_OUTPUT=str(path))
                self.assertNotEqual(result.returncode, 0)

    def test_push_builds_initial_pair_and_setup_when_needed_without_publish(self):
        trigger = FLOW.split("'on':", 1)[1].split("  workflow_dispatch:", 1)[0]
        self.assertIn("  push:\n    branches: [main]", trigger)
        self.assertIn("'.github/workflows/(rsi-application)build.yml'", trigger)
        self.assertIn("github.event_name == 'push'", FLOW.split("  plan:\n", 1)[0])
        self.assertIn("PUSH_TARGETS: *initial_targets", FLOW)
        self.assertIn("inputs.publish && github.event_name == 'workflow_dispatch'",
                      FLOW.split("\n  publish-image:\n", 1)[1])
        default = re.search(r"default: &initial_targets '([^']+)'", FLOW)[1]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "out"
            self.assertIn("'application/adguardvpn-cli/release-python.Dockerfile'", trigger)
            self.assertIn("'deploy/warp-adguardvpn/compose.yml'", trigger)
            initial = [("adguardvpn-cli", "release"), ("cloudflare-warp", "latest")]
            for changed in ("", "deploy/warp-adguardvpn/compose.yml",
                            "application/adguardvpn-cli/release-python.Dockerfile", "unknown"):
                output.write_text("")
                # Exercise the actual planner without depending on the checkout's commit history.
                fixture = Path(directory) / "git"
                fixture.write_text("""#!/bin/sh
case "$1" in
  cat-file) test "$CHANGED" != unknown ;;
  diff) for path do if [ "$path" = "$CHANGED" ]; then echo "$path"; fi; done ;;
  *) exit 1 ;;
esac
""")
                fixture.chmod(0o700)
                result = shell(step("Plan the full platform list for each target"),
                               GITHUB_EVENT_NAME="push", GITHUB_OUTPUT=str(output),
                               PUSH_BASE="before", PUSH_TARGETS=default, TARGETS="all",
                               CHANGED=changed, PATH=directory + os.pathsep + os.environ["PATH"])
                self.assertEqual(result.returncode, 0, result.stderr)
                values = dict(line.split("=", 1) for line in output.read_text().splitlines())
                rows = json.loads(values["build_targets"])["include"]
                expected = initial + ([("adguardvpn-cli", "release-python")] if changed else [])
                self.assertEqual([(r["app_branch"], r["build_tag"]) for r in rows], expected)
                self.assertTrue(all(r["arch_branch"] == "linux/amd64,linux/arm64" for r in rows))

    def test_mesh_probe_checks_both_platforms(self):
        probe = catalog.embedded_meta_from_text((ROOT / "README.md").read_text())["cloudflare-warp"]
        script = step("Probe Meta-app on every configured platform")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "meta-app").mkdir()
            (root / "meta-app/meta-app.sh").write_text(probe)
            # Supply the real README probe in a temporary checkout. No network or Docker.
            mock = """
python3() {
  if [[ "$1" != scripts/ci/materialize_test_hooks.py ]]; then command python3 "$@"; fi
}
docker() {
  case "$1" in
    cp) grep -Fq 'apt-cache policy cloudflare-mesh ' "$2" ;;
    exec)
      echo "version=${EXPECTED}"
      if [[ "$platform" == linux/arm64 ]]; then
        echo "version=${ARM_VERSION}"
        return "$ARM_STATUS"
      fi
      ;;
  esac
}
"""
            output = root / "env"
            for version, status, ok in [("1.2", "0", True), ("1.3", "0", False),
                                        ("1.2", "7", False), ("unknown", "0", False)]:
                output.write_text("")
                result = shell(mock + script, RUNNER_TEMP=directory, PATH_app=directory,
                               PATH_metadata=directory, GITHUB_ENV=str(output), EXPECTED="1.2",
                               ARM_VERSION=version, ARM_STATUS=status, app_branch="cloudflare-warp",
                               tag_repo="latest", build_arg="", base_image="ubuntu:devel",
                               arch_branch="linux/amd64,linux/arm64")
                self.assertEqual(result.returncode == 0, ok, result.stderr)
                self.assertEqual(output.read_text(), "version=1.2\n" if ok else "")

    def test_only_complete_targets_can_be_accepted(self):
        script = step("Enforce complete Container acceptance")
        ids = ["baseline", "meta-app", "buildx", "registry", "build", "test-export",
               "free-storage", "split", "verify-outputs", "report"]
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "acceptance.json"
            for failed in [*ids, None]:
                steps = {key: {"conclusion": "failure" if key == failed else "success"} for key in ids}
                result = shell(script, STEP_RESULTS=json.dumps(steps), PATH_metadata=directory,
                               GITHUB_SHA="fixture", app_branch="cloudflare-warp", tag_repo="latest",
                               repo_dockerhub="grinch27/cloudflare-warp", publish_tag="latest",
                               version="1.2", arch_branch="linux/amd64,linux/arm64")
                self.assertEqual(result.returncode == 0, failed is None, result.stderr)
                self.assertEqual(marker.exists(), failed is None)
            self.assertEqual(json.loads(marker.read_text())["platforms"], ["linux/amd64", "linux/arm64"])

    def test_publish_requires_accepted_archive_before_login(self):
        first, publish = FLOW.split("\n  publish-image:\n")
        self.assertNotIn("secrets.", first)
        self.assertIn("inputs.publish", publish)
        self.assertIn("needs.diagnostic-validate.result == 'success'", publish)
        self.assertIn("github.ref == 'refs/heads/main'", publish)
        self.assertIn("default: false", first)
        self.assertNotIn("  schedule:", first)
        self.assertIn("github.event_name == 'workflow_dispatch'", publish)
        name = "name: container-acceptance-${{ matrix.app_branch }}-${{ matrix.tag_repo }}-a${{ github.run_attempt }}"
        self.assertIn(name, first)
        self.assertIn(name, publish)
        with tempfile.TemporaryDirectory() as directory:
            result = shell('bash scripts/ci/publish-accepted-image.sh "$RUNNER_TEMP/missing"',
                           RUNNER_TEMP=directory, GITHUB_REF="refs/heads/main",
                           GITHUB_REPOSITORY="Grinch27/docker-builder", app_branch="adguardvpn-cli",
                           tag_repo="release", repo_dockerhub="grinch27/adguardvpn-cli",
                           publish_tag="release", DOCKER_USERNAME="", DOCKER_PASSWORD="")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("no successful Container acceptance", result.stdout + result.stderr)

    def test_publish_imports_only_intact_tar_bytes(self):
        from test_verify_image_archive import ImageArchiveTests
        from verify_image_archive import verify_outputs

        for split in (False, True):
            with self.subTest(split=split), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                output, manifest = ImageArchiveTests().exported(directory, split)
                data = verify_outputs(output, manifest, "linux/amd64")
                metadata = root / "metadata"
                metadata.mkdir()
                target = dict(app_branch="adguardvpn-cli", tag_repo="release",
                              repo_dockerhub="grinch27/adguardvpn-cli", publish_tag="release")
                accepted = dict(target, sha="fixture", platforms=["linux/amd64"], version="1.0")
                (metadata / "acceptance.json").write_text(json.dumps(accepted))
                (metadata / "metadata_sum.json").write_text(json.dumps(data))
                # Stop at import. No registry access or real credentials.
                stub = root / "regctl"
                stub.write_text("""#!/bin/bash
set -eu
echo called >> "$RUNNER_TEMP/calls"
[[ $1 == image && $2 == import ]]
cmp "$4" "$RUNNER_TEMP/image.tar"
exit 42
""")
                stub.chmod(0o700)
                env = dict(target, RUNNER_TEMP=directory, GITHUB_REF="refs/heads/main",
                           GITHUB_REPOSITORY="Grinch27/docker-builder", GITHUB_SHA="fixture",
                           arch_branch="linux/amd64", DOCKER_USERNAME="dummy", DOCKER_PASSWORD="dummy")
                command = 'bash scripts/ci/publish-accepted-image.sh "$RUNNER_TEMP"'
                result = shell(command, **env)
                self.assertEqual(result.returncode, 42, result.stderr)
                (output / data["files"][-1]["filename"]).write_bytes(b"corrupt")
                self.assertNotEqual(shell(command, **env).returncode, 0)
                self.assertEqual((root / "calls").read_text().splitlines(), ["called"])

    def test_legacy_warp_version_and_unavailable_registry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "test").mkdir()
            script = catalog.embedded_tests_from_text((ROOT / "README.md").read_text())["cloudflare-warp"]
            (root / "test/test.sh").write_text(script)
            docker = root / "docker"
            docker.write_text("""#!/bin/bash
if [[ $1 == run ]]; then
  echo dir_current=/tmp
  echo version=2026.9.1
  exit "$PROBE_STATUS"
fi
if [[ $4 == ghcr.io/* ]]; then
  echo 'denied: not found' >&2
  exit 1
fi
if [[ $5 == --raw ]]; then
  printf '{"manifests":[{"platform":{"os":"linux","architecture":"amd64"},"digest":"sha256:%064d"}]}' 1
else
  echo '{"os":"linux","architecture":"amd64","config":{}}'
fi
""")
            docker.chmod(0o755)
            # Keep generated hooks out of the checked-out build context during tests.
            script = """python3() {
  if [[ "$1" != scripts/ci/materialize_test_hooks.py ]]; then command python3 "$@"; fi
}
source scripts/rsi/inspect-baseline.sh
"""
            for status in ["0", "7"]:
                result = shell(script, PATH=f"{root}:{os.environ['PATH']}", PATH_app=directory,
                               PATH_metadata=directory, GITHUB_REPOSITORY_OWNER="Grinch27",
                               app_branch="cloudflare-warp", repo_dockerhub="grinch27/cloudflare-warp",
                               publish_tag="latest", arch_branch="linux/amd64", tag_repo="latest",
                               PROBE_STATUS=status)
                self.assertEqual(result.returncode == 0, status == "0", result.stderr)
                if status == "0":
                    regs = json.loads((root / "baseline.json").read_text())["registries"]
                    row = regs["dockerhub"]["source"]["platforms"]["linux/amd64"]
                    self.assertEqual(row["observed_version"], "2026.9.1")
                    self.assertEqual(regs["ghcr"]["status"], "unobservable")
