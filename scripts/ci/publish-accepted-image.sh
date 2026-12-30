#!/usr/bin/env bash
# Requirements: publish the exact accepted archives with one Docker Hub index per Target.
# Unknowns/research: confirm hosted Docker Hub access and tar artifact storage on daily runs.
# Optimization: reuse the verified archives and join only split tar files.
# Risks/verification: require the same main SHA, accepted metadata and exact remote platform digests.
set -euo pipefail

artifact_dir=$1
metadata_dir="$artifact_dir/metadata"
regctl="$RUNNER_TEMP/regctl"
[[ "$GITHUB_REPOSITORY" == Grinch27/docker-builder &&
   "$GITHUB_REF" == refs/heads/main &&
   "$repo_dockerhub" =~ ^grinch27/[a-z0-9][a-z0-9_.-]*$ &&
   "$publish_tag" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$ ]] || {
  echo '::error::Publication requires the official main branch and a configured Docker Hub destination.'
  exit 1
}
target="docker.io/$repo_dockerhub:$publish_tag"
[[ -s "$metadata_dir/acceptance.json" ]] || {
  echo "::error::$app_branch:$tag_repo has no successful Container acceptance in this run."
  exit 1
}
platforms_json=$(jq -cn --arg csv "$arch_branch" '$csv | split(",")')
IFS=',' read -ra platforms <<< "$arch_branch"
version=$(jq -er --arg sha "$GITHUB_SHA" --arg app "$app_branch" --arg tag "$tag_repo" \
  --arg repo "$repo_dockerhub" --arg publish "$publish_tag" --argjson platforms "$platforms_json" '
  select(.sha == $sha and .app_branch == $app and .tag_repo == $tag and
         .repo_dockerhub == $repo and .publish_tag == $publish and .platforms == $platforms)
  | .version | strings | select(length > 0)
' "$metadata_dir/acceptance.json")
jq -e --argjson platforms "$platforms_json" '
  (.archives | map(.platform) | sort) == ($platforms | sort)
' "$metadata_dir/metadata_sum.json" >/dev/null

if [[ -z "${DOCKER_USERNAME:-}" || -z "${DOCKER_PASSWORD:-}" ]]; then
  echo '::error::Set the DOCKER_USERNAME and DOCKER_PASSWORD Actions secrets for Docker Hub.'
  exit 1
fi

umask 077
work_dir=$(mktemp -d "$RUNNER_TEMP/image-publish.XXXXXX")
trap 'rm -rf -- "$work_dir"' EXIT
export REGCTL_CONFIG="$work_dir/registry.json"
layout="ocidir://$work_dir/layout"
refs=()

for platform in "${platforms[@]}"; do
  label=${platform//\//_}
  archive_files=$(jq -er --arg platform "$platform" '
    .archives[] | select(.platform == $platform) |
    .files | select(length > 0 and all(.[];
      test("^([A-Za-z0-9_.-]+\\.tar|file-split/[A-Za-z0-9_.-]+\\.tar\\.part[0-9]{3})$")))[]
  ' "$metadata_dir/metadata_sum.json")
  mapfile -t files <<< "$archive_files"
  for index in "${!files[@]}"; do
    files[$index]="$artifact_dir/output/${files[$index]}"
  done
  archive=${files[0]}
  if (( ${#files[@]} > 1 )); then
    archive="$work_dir/import.tar"
    cat -- "${files[@]}" > "$archive"
  fi
  expected_tar=$(jq -er --arg platform "$platform" '
    .archives[] | select(.platform == $platform) | .sha256 | select(test("^[a-f0-9]{64}$"))
  ' "$metadata_dir/metadata_sum.json")
  printf '%s  %s\n' "$expected_tar" "$archive" | sha256sum --check --status
  # Docker save records the short tag as org.opencontainers.image.ref.name.
  "$regctl" image import "$layout:$label" "$archive" --name "$tag_repo"
  if [[ "$archive" == "$work_dir/import.tar" ]]; then rm -- "$archive"; fi
  refs+=(--ref "$layout:$label")
done

"$regctl" index create "$layout:accepted" "${refs[@]}" >/dev/null

index_platforms() {
  "$regctl" manifest get "$1" --format raw-body | jq -ce --argjson expected "$platforms_json" '
    [.manifests[] | {os: .platform.os, arch: .platform.architecture, variant: (.platform.variant // ""), digest}]
    | sort_by(.os, .arch, .variant)
    | . as $members
    | select(length == ($expected | length) and all($expected[];
        split("/") as $p |
        ([$members[] | select(.os == $p[0] and .arch == $p[1] and
          ($p[2] == null or .variant == $p[2]))] | length) == 1))
  '
}

verify_versions() {
  local ref=$1 platform
  for platform in "${platforms[@]}"; do
    "$regctl" image config --platform "$platform" "$ref" --format raw-body |
      jq -e --arg platform "$platform" --arg version "$version" '
        ($platform | split("/")) as $p |
        .os == $p[0] and .architecture == $p[1] and
        ($p[2] == null or .variant == $p[2]) and .config.Labels.version == $version
      ' >/dev/null || return 1
  done
}

expected_index=$(index_platforms "$layout:accepted")
expected_digest=$("$regctl" manifest head "$layout:accepted" --require-list)
verify_versions "$layout:accepted"

remote_sha=$(git ls-remote --exit-code origin refs/heads/main | cut -f1)
if [[ "$remote_sha" != "$GITHUB_SHA" ]]; then
  echo "::error::main advanced to $remote_sha. Refusing to publish $GITHUB_SHA."
  exit 1
fi

printf '%s\n' "$DOCKER_PASSWORD" |
  "$regctl" registry login docker.io --user "$DOCKER_USERNAME" --pass-stdin
unset DOCKER_USERNAME DOCKER_PASSWORD

"$regctl" image copy "$layout:accepted" "$target"
# The registry can briefly return the previous tag after a successful push.
published_ref="${target%:*}@$expected_digest"
for delay in 0 2 4 8 16; do
  sleep "$delay"
  if digest=$("$regctl" manifest head "$target" --require-list) &&
     [[ "$digest" == "$expected_digest" ]] &&
     observed_index=$(index_platforms "$published_ref") &&
     [[ "$observed_index" == "$expected_index" ]] &&
     verify_versions "$published_ref"; then
    printf 'Published %s version=%s platforms=%s %s\n' \
      "$target" "$version" "$arch_branch" "$digest" | tee -a "$GITHUB_STEP_SUMMARY"
    if [[ "$target" == docker.io/grinch27/adguardvpn-cli:release-python ]]; then
      echo "generator_digest=$digest" >> "$GITHUB_OUTPUT"
    fi
    exit 0
  fi
  printf 'Waiting for Docker Hub read-back of %s index %s (tag returned %s)\n' \
    "$target" "$expected_digest" "${digest:-no index}" >&2
done
echo '::error::Docker Hub read-back did not match the accepted platform manifests and versions.'
exit 1
