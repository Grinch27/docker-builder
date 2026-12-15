# Requirements: upstream browser UI, single runtime, latest stable releases, offline deployment.
# Unknowns: current binary ABI, Python wheels, WebKit startup and editor remote access.
# Future: physical phone/ADB acceptance; no real devices or tasks in CI.
# Risks/verification: no sandbox bypass; separate historical volumes and image tags.
FROM ubuntu:latest AS builder
SHELL ["/bin/bash", "-euo", "pipefail", "-c"]
ENV DEBIAN_FRONTEND=noninteractive PATH=/opt/venv/bin:$PATH
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git git-lfs jq \
        unzip python3 python3-venv nodejs npm \
    && python3 -m venv /opt/venv \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
# Resolve releases in this build. Framework follows MaaFgo's own dependency declaration.
RUN <<'BASH'
cat > /tmp/release-functions.sh <<'SH'
release() {
    local repo="$1" ref="$2" headers status
    local -a auth=()
    if [[ -s /run/secrets/github_token ]]; then
        auth=(-H "Authorization: Bearer $(cat /run/secrets/github_token)")
    fi
    headers=$(mktemp)
    printf 'Resolve release: %s/%s\n' "$repo" "$ref" >&2
    if curl -fsSL --retry 3 -D "$headers" -H 'Accept: application/vnd.github+json' \
        "${auth[@]}" "https://api.github.com/repos/$repo/releases/$ref"; then
        status=0
    else
        status=$?
        grep -Ei '^(HTTP/|x-ratelimit-(limit|remaining|reset):|retry-after:)' "$headers" >&2 || true
    fi
    rm -f "$headers"
    return "$status"
}
stable_tag() {
    jq -er 'select(.draft == false and .prerelease == false) | .tag_name | select(test("^v?[0-9]+(\\.[0-9]+)+$"))' "$1"
}
asset() {
    jq -er --arg pattern "$2" '[.assets[] | select(.name | test($pattern)) | .browser_download_url] | if length == 1 then .[0] else error("Expected exactly one matching Linux archive") end' "$1"
}
extract() {
    local url="$1" destination="$2" archive="/tmp/${1##*/}"
    curl -fsSL --retry 3 "$url" -o "$archive"
    mkdir -p "$destination"
    case "$archive" in
        *.zip) unzip -q "$archive" -d "$destination" ;;
        *.tar.gz|*.tgz) tar -xzf "$archive" -C "$destination" ;;
        *) return 1 ;;
    esac
    rm "$archive"
}
SH
BASH
RUN --mount=type=secret,id=github_token <<'BASH'
source /tmp/release-functions.sh
release xlxyvergil/MaaFgo latest > /tmp/maafgo-release.json
release xlxyvergil/MXU-scan_select- latest > /tmp/mxu-release.json
maafgo_tag=$(stable_tag /tmp/maafgo-release.json)
mxu_tag=$(stable_tag /tmp/mxu-release.json)
BASH
RUN <<'BASH'
source /tmp/release-functions.sh
maafgo_tag=$(stable_tag /tmp/maafgo-release.json)
git clone --depth 1 --branch "$maafgo_tag" --recurse-submodules --shallow-submodules \
    https://github.com/xlxyvergil/MaaFgo.git /build/maafgo
cd /build/maafgo
git lfs pull
maafw_version=$(python -c 'import re; from pathlib import Path; m = re.fullmatch(r"maafw==([0-9]+\.[0-9]+\.[0-9]+)", Path("requirements-maafw.txt").read_text().strip()); assert m, "Unsupported upstream MaaFramework declaration"; print(m[1])')
printf '%s\n' "$maafw_version" > /tmp/maafw-version
BASH
RUN --mount=type=secret,id=github_token <<'BASH'
source /tmp/release-functions.sh
maafw_version=$(cat /tmp/maafw-version)
release MaaXYZ/MaaFramework "tags/v$maafw_version" > /tmp/maafw-release.json
BASH
RUN <<'BASH'
source /tmp/release-functions.sh
cd /build/maafgo
maafgo_tag=$(stable_tag /tmp/maafgo-release.json)
mxu_tag=$(stable_tag /tmp/mxu-release.json)
maafw_version=$(cat /tmp/maafw-version)
test "$(stable_tag /tmp/maafw-release.json)" = "v$maafw_version"
printf 'MaaFgo=%s MXU=%s MaaFramework=%s\n' "$maafgo_tag" "$mxu_tag" "$maafw_version"
extract "$(asset /tmp/maafw-release.json '^MAA-linux-x86_64.*\.(zip|tar\.gz|tgz)$')" /tmp/framework
extract "$(asset /tmp/mxu-release.json '^MXU-linux-x86_64.*\.(zip|tar\.gz|tgz)$')" /tmp/mxu
# MaaFgo already tracks deps/tools; merge the archive contents, not its root directory.
framework_root=/tmp/framework
if [[ ! -d "$framework_root/bin" || ! -d "$framework_root/share/MaaAgentBinary" ]]; then
    mapfile -t roots < <(find /tmp/framework -mindepth 1 -maxdepth 1 -type d)
    if [[ "${#roots[@]}" -ne 1 ]]; then
        printf 'Unexpected MaaFramework archive layout\n' >&2
        find /tmp/framework -mindepth 1 -maxdepth 2 -type d >&2
        exit 1
    fi
    framework_root=${roots[0]}
fi
for required in bin share/MaaAgentBinary; do
    if [[ ! -d "$framework_root/$required" ]]; then
        printf 'Missing MaaFramework archive directory: %s/%s\n' "$framework_root" "$required" >&2
        exit 1
    fi
done
mkdir -p deps
cp -a "$framework_root"/. deps/
test -d deps/bin
test -d deps/share/MaaAgentBinary
printf 'MaaFramework archive merged into deps\n'
python -m pip install --no-cache-dir -r requirements.txt
npm --prefix web/battle-editor ci
npm --prefix web/battle-editor run build
python tools/install-MXU.py "$maafgo_tag"
mapfile -t binaries < <(find /tmp/mxu -type f -name mxu)
test "${#binaries[@]}" -eq 1
install -m 0755 "${binaries[0]}" install-mxu/mxu
# Preserve the upstream MXU license alongside the MaaFgo distribution.
mapfile -t licenses < <(find /tmp/mxu -type f -iname 'license*')
test "${#licenses[@]}" -eq 1
install -m 0644 "${licenses[0]}" install-mxu/LICENSE-MXU
mkdir -p install-mxu/config
python - <<'PY'
import json
from pathlib import Path
root = Path("install-mxu")
name = json.loads((root / "interface.json").read_text())["name"]
assert name and not any(c in name for c in "/\\\x00:")
path = root / "config" / f"mxu-{name}.json"
# Native schema version, not a component version; empty instances prevent auto-start.
with path.open("x", encoding="utf-8") as stream:
    json.dump({"version": "1.0", "instances": [], "settings": {
        "theme": "system", "language": "system", "allowLanAccess": True
    }}, stream, indent=2)
PY
{
    printf 'maafgo=%s\nmxu=%s\nmaafw=%s\n' "$maafgo_tag" "$mxu_tag" "$maafw_version"
    printf 'maafgo_commit=%s\n' "$(git rev-parse HEAD)"
    python --version
    node --version
    npm --version
} > install-mxu/build-versions.txt
curl -fsSL --retry 3 https://dl.google.com/android/repository/platform-tools-latest-linux.zip -o /tmp/adb.zip
unzip -q /tmp/adb.zip -d /opt
BASH

FROM ubuntu:latest
SHELL ["/bin/bash", "-euo", "pipefail", "-c"]
ENV DEBIAN_FRONTEND=noninteractive \
    PATH=/opt/venv/bin:/opt/platform-tools:$PATH \
    HOME=/root PYTHONUNBUFFERED=1
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates python3 \
        libstdc++6 libgomp1 libatomic1 libgl1 libglib2.0-0t64 \
        libwebkit2gtk-4.1-0 libayatana-appindicator3-1 librsvg2-2 \
        xvfb xauth dbus-x11 fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*
COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /opt/platform-tools /opt/platform-tools
COPY --from=builder /build/maafgo/install-mxu/ /opt/maafgo/
WORKDIR /opt/maafgo
RUN ldd ./mxu | tee /tmp/mxu-ldd.txt \
    && ! grep -F 'not found' /tmp/mxu-ldd.txt \
    && rm /tmp/mxu-ldd.txt \
    && adb version \
    && python -m pip check \
    && python -c 'import maa' 
CMD ["dbus-run-session", "--", "xvfb-run", "-a", "./mxu"]
