#!/usr/bin/env bash
# Compare anonymous Docker Hub and GHCR metadata before building a target.
# Preserve the existing legacy-version probes. Query failures must not look like missing images.
# Reuse observations by digest. Registry access and platform coverage require live CI.
set -euo pipefail
: "${PATH_metadata:?}" "${PATH_app:?}" "${app_branch:?}" "${tag_repo:?}"
: "${arch_branch:?}" "${repo_dockerhub:?}" "${publish_tag:?}"
work_dir="$PATH_metadata/inspect-work"
mkdir -p "$work_dir"
fatal_count=0
classify_error() {
  local log="$1"
  if grep -Eiq 'unauthorized|denied|forbidden|authentication required|insufficient_scope|anonymous token.*403|403 forbidden' "${log}"; then
    printf 'unobservable'
  elif grep -Eiq 'manifest unknown|name unknown|not found|does not exist' "${log}"; then
    printf 'missing'
  else
    printf 'inspect_failed'
  fi
}

write_registry_status() {
  local out="$1"
  local ref="$2"
  local status="$3"
  local error_file="$4"
  jq -cn \
    --arg reference "${ref}" \
    --arg status "${status}" \
    --rawfile error "${error_file}" '
      {
        reference: $reference,
        status: $status,
        error: ($error | sub("[\\r\\n]+$"; "")),
        source: {raw: null, parsed: null, platforms: {}}
      }' > "${out}"
}

inspect_registry() {
  local ref="$1"
  local arch_branch="$2"
  local out="$3"
  local status platform platform_file platform_error
  local -a platforms
  local dir="${work_dir}/registry-${RANDOM}-${RANDOM}"
  local raw_file="${dir}/raw.json"
  local parsed_file="${dir}/parsed.json"
  local error_file="${dir}/error.log"
  local platforms_file="${dir}/platforms.jsonl"
  mkdir -p "${dir}"
  : > "${error_file}"
  : > "${platforms_file}"

  if ! docker buildx imagetools inspect "${ref}" --raw > "${raw_file}" 2> "${error_file}"; then
    status=$(classify_error "${error_file}")
    write_registry_status "${out}" "${ref}" "${status}" "${error_file}"
    if [[ "${status}" == inspect_failed ]]; then
      fatal_count=$((fatal_count + 1))
    fi
    rm -rf "${dir}"
    return 0
  fi

  if ! jq -e . "${raw_file}" >/dev/null 2>&1; then
    printf 'imagetools --raw returned invalid JSON\n' > "${error_file}"
    write_registry_status "${out}" "${ref}" inspect_failed "${error_file}"
    fatal_count=$((fatal_count + 1))
    rm -rf "${dir}"
    return 0
  fi

  if ! docker buildx imagetools inspect "${ref}" --format '{{json .}}' > "${parsed_file}" 2> "${error_file}" ||
     ! jq -e . "${parsed_file}" >/dev/null 2>&1; then
    [[ -s "${error_file}" ]] || printf 'imagetools parsed metadata returned invalid JSON\n' > "${error_file}"
    write_registry_status "${out}" "${ref}" inspect_failed "${error_file}"
    fatal_count=$((fatal_count + 1))
    rm -rf "${dir}"
    return 0
  fi

  IFS=',' read -r -a platforms <<< "${arch_branch}"
  for platform in "${platforms[@]}"; do
    platform="${platform//[[:space:]]/}"
    [[ -n "${platform}" ]] || continue
    platform_file="${dir}/platform.json"
    platform_error="${dir}/platform-error.log"
    : > "${platform_error}"

    if docker buildx imagetools inspect "${ref}" \
         --format "{{json (index .Image \"${platform}\")}}" \
         > "${platform_file}" 2> "${platform_error}" &&
       jq -e 'type == "object" and . != {}' "${platform_file}" >/dev/null 2>&1; then
      jq -cn \
        --arg platform "${platform}" \
        --arg status present \
        --argjson image "$(cat "${platform_file}")" \
        '{platform: $platform, status: $status, image: $image, error: ""}' \
        >> "${platforms_file}"
      continue
    fi

    if docker buildx imagetools inspect "${ref}" \
         --format '{{json .Image}}' \
         > "${platform_file}" 2> "${platform_error}" &&
       jq -e --arg platform "${platform}" '
         type == "object" and
         ((.architecture // .Architecture // "") != "") and
         ((.os // .Os // "") != "") and
         (($platform | split("/")[0]) == (.os // .Os)) and
         (($platform | split("/")[1]) == (.architecture // .Architecture))
       ' "${platform_file}" >/dev/null 2>&1; then
      jq -cn \
        --arg platform "${platform}" \
        --arg status present \
        --argjson image "$(cat "${platform_file}")" \
        '{platform: $platform, status: $status, image: $image, error: ""}' \
        >> "${platforms_file}"
    else
      jq -cn \
        --arg platform "${platform}" \
        --rawfile error "${platform_error}" '
        {
          platform: $platform,
          status: "missing",
          image: null,
          error: ($error | sub("[\\r\\n]+$"; ""))
        }' >> "${platforms_file}"
    fi
  done

  python3 - "${ref}" "${raw_file}" "${parsed_file}" "${platforms_file}" "${out}" <<'PY'
import json
import sys
from pathlib import Path

ref, raw_path, parsed_path, platforms_path, out_path = sys.argv[1:]
raw = json.loads(Path(raw_path).read_text(encoding="utf-8"))
parsed = json.loads(Path(parsed_path).read_text(encoding="utf-8"))
platforms = {}
for line in Path(platforms_path).read_text(encoding="utf-8").splitlines():
    if not line.strip():
        continue
    row = json.loads(line)
    platforms[row["platform"]] = {
        "status": row["status"],
        "image": row["image"],
        "error": row["error"],
    }
result = {
    "reference": ref,
    "status": "present",
    "error": "",
    "source": {
        "raw": raw,
        "parsed": parsed,
        "platforms": platforms,
    },
}
Path(out_path).write_text(
    json.dumps(result, ensure_ascii=False, separators=(",", ":")),
    encoding="utf-8",
)
PY
  rm -rf "${dir}"
}

declare -A observed_versions=()
measure_legacy_versions() {
  local ref=$1 evidence=$2 platform digest banner observed
  local version_pattern='^version=([0-9]+(\.[0-9]+)+)$'
  local -a platforms probe_options=()
  case "$app_branch:$tag_repo" in
    adguardvpn-cli:release|cloudflare-warp:latest) ;;
    curl:latest) version_pattern='^version=([0-9]+(\.[0-9]+)+([-+][A-Za-z0-9.+_-]+)?)$' ;;
    novnc_alpine:latest) version_pattern='^version=([0-9][A-Za-z0-9._+-]*)$' ;;
    openwrt:main) version_pattern='^version=([A-Za-z0-9._+-]+-r[0-9]+-[0-9a-f]+)$' ;;
    runner:actions|runner:actions-slim)
      # Old images could lack ICU or a writable diagnostics directory; only read their version.
      probe_options=(--env DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1
        --tmpfs "/actions-runner/_diag:rw,noexec,nosuid,nodev,mode=1777,size=16m")
      ;;
    runner:dev|runner:slim) version_pattern='^version=([a-z0-9]+-[a-z0-9]+-gcc-[0-9A-Za-z.+:~_-]+)$' ;;
    steamcmd:dev)
      version_pattern='^version=([0-9]+)$'
      probe_options=(--env STEAMCMD_LEGACY_VERSION=1)
      ;;
    *) return 0 ;;
  esac
  python3 scripts/ci/materialize_test_hooks.py --app "$app_branch" --kind test
  IFS=',' read -ra platforms <<< "$arch_branch"
  for platform in "${platforms[@]}"; do
    if ! jq -e --arg platform "$platform" '
      .source as $source |
      $source.platforms[$platform] | select(.status == "present") |
      ((.image.config // .image.Config) | .Labels // .labels // {}) as $labels |
      [$labels."org.opencontainers.image.version", $labels.version,
       $source.parsed.manifest.annotations."org.opencontainers.image.version"] |
      all(. == null or (tostring | test("^\\s*$")))
    ' "$evidence" >/dev/null; then
      continue
    fi
    if ! digest=$(jq -er --arg platform "$platform" '
      ($platform | split("/")) as $parts | .source |
      if (.raw.manifests | type) == "array" then
        [.raw.manifests[] | select(.platform.os == $parts[0] and
          .platform.architecture == $parts[1] and
          ($parts[2] == null or .platform.variant == $parts[2]))] |
        select(length == 1) | .[0].digest
      else
        .parsed.manifest.digest
      end | select(type == "string" and test("^sha256:[0-9a-f]{64}$"))
    ' "$evidence"); then
      printf '::error::Could not determine a published manifest digest for %s (%s)\n' "$ref" "$platform"
      return 1
    fi
    if [[ ! -v 'observed_versions[$digest]' ]]; then
      if ! banner=$(docker run --rm --interactive --platform "$platform" --network none --cap-drop ALL \
        --security-opt no-new-privileges "${probe_options[@]}" --entrypoint /bin/sh "${ref%:*}@$digest" \
        -s < "$PATH_app/test/test.sh"); then
        printf '::error::Published image probe failed for %s (%s)\n' "$ref" "$platform"
        return 1
      fi
      # The WARP test also prints its working directory. Require one version line.
      if [[ "$app_branch" == cloudflare-warp ]]; then
        banner=$(awk '/^version=/{print}' <<< "$banner")
      fi
      if [[ ! "$banner" =~ $version_pattern ]]; then
        printf '::error::Could not read the published image version for %s (%s)\n' "$ref" "$platform"
        return 1
      fi
      observed_versions[$digest]=${BASH_REMATCH[1]}
    fi
    observed=${observed_versions[$digest]}
    printf 'Published baseline %s %s version=%s\n' "$ref" "$platform" "$observed"
    jq --arg platform "$platform" --arg observed "$observed" \
      '.source.platforms[$platform].observed_version = $observed' "$evidence" > "$evidence.tmp"
    mv "$evidence.tmp" "$evidence"
  done
}

repo_name="${repo_dockerhub##*/}"
owner_lower=$(printf '%s' "$GITHUB_REPOSITORY_OWNER" | tr '[:upper:]' '[:lower:]')
inspect_registry "${repo_dockerhub}:${publish_tag}" "$arch_branch" "$work_dir/dockerhub.json"
inspect_registry "ghcr.io/${owner_lower}/${repo_name}:${publish_tag}" "$arch_branch" "$work_dir/ghcr.json"
measure_legacy_versions "${repo_dockerhub}:${publish_tag}" "$work_dir/dockerhub.json"
measure_legacy_versions "ghcr.io/${owner_lower}/${repo_name}:${publish_tag}" "$work_dir/ghcr.json"
jq -n --slurpfile dockerhub "$work_dir/dockerhub.json" --slurpfile ghcr "$work_dir/ghcr.json" '{schema_version:1,registries:{dockerhub:$dockerhub[0],ghcr:$ghcr[0]}}' > "$PATH_metadata/baseline.json"
[[ "$fatal_count" == 0 ]] || { echo '::error::Published-image inspection failed'; exit 1; }
