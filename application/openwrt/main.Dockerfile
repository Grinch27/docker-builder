# syntax=docker/dockerfile:1.17
# Use published official main x86/64 releases. CI already resolves both arguments.
# Keep BuildKit's verified ADD for CI and keep download tools out of the final image.
# Public API rate limits or incomplete release metadata must fail the build.
ARG ROOTFS_URL
ARG ROOTFS_DIGEST
ARG FROM_URL=${ROOTFS_URL:+resolved}
ARG FROM_DIGEST=${ROOTFS_DIGEST:+resolved}

# Supplying only one argument must fail rather than select another release.
FROM scratch AS resolved
ARG ROOTFS_URL
ARG ROOTFS_DIGEST
ADD --unpack=true --checksum=${ROOTFS_DIGEST:-missing} ${ROOTFS_URL:-missing} /

FROM alpine:latest AS fetch
RUN apk add --no-cache ca-certificates curl jq tar
# Refresh the first release page as a remote cache input on standalone builds.
WORKDIR /resolve
ADD https://api.github.com/repos/Grinch27/openwrt-compiler/releases?per_page=20&page=1 /resolve/releases.json
RUN <<'SH'
set -eu
repo=Grinch27/openwrt-compiler
api="https://api.github.com/repos/$repo/releases"
rootfs=openwrt-x86-64-generic-rootfs.tar.gz
# The first REST entry may be ARM or stable. Never interpret the tag as a version.
filter='
  def field($heading):
    (. // "" | split("\n") | map(sub("\r$"; ""))) as $lines |
    [range(0; $lines | length) as $i |
      select($lines[$i] == ("### " + $heading)) |
      ($lines[$i + 1] // "") |
      if startswith("- [x] ") then ltrimstr("- [x] ") | if length > 0 then . else null end else null end] |
    if length == 1 then .[0] else null end;
  def source:
    (field("Repository")) as $repo | (field("Repository Branch")) as $branch |
    if $repo == null or $branch == null then "unknown"
    elif ($repo == "https://github.com/openwrt/openwrt.git" or
          $repo == "https://git.openwrt.org/openwrt/openwrt.git" or
          $repo == "git://git.openwrt.org/openwrt/openwrt.git") and $branch == "main"
    then "main" else "other" end;
  def candidate:
    select(.draft == false and .prerelease == false) |
    [.assets[] | select(.name == $name) | {id, digest, state, size, browser_download_url}] as $files |
    (.body | field("Target")) as $target |
    select(($files | length) > 0 or $target == "x86 - x86_64 - x86_64") |
    (.body | source) as $source | select($source != "other") |
    {id, published_at, tag_name, source: $source, target: $target, files: $files};
'
: > candidates.jsonl
page=1
while :; do
  count=$(jq -er 'if type == "array" and length <= 20 then length else error("Invalid release list") end' releases.json)
  jq -c --arg name "$rootfs" "$filter"'.[] | candidate' releases.json >> candidates.jsonl
  [ "$count" -eq 20 ] || break
  page=$((page + 1))
  curl --compressed -fsSL --retry 2 --connect-timeout 15 --max-time 90 \
    "$api?per_page=20&page=$page" -o releases.json
done
selected=$(jq -ces '
  if length == 0 or any(.[]; (.published_at | fromdateiso8601) <= 0) then
    error("Missing OpenWrt releases or publication dates")
  else
    max_by(.published_at).published_at as $latest |
    map(select(.published_at == $latest)) |
    if length != 1 or .[0].source != "main" or (.[0].files | length) != 1 or
       (.[0].target != null and .[0].target != "x86 - x86_64 - x86_64")
    then error("Ambiguous or incomplete latest main x86/64 release")
    else .[0] end
  end' candidates.jsonl)
id=$(printf '%s\n' "$selected" | jq -er '.id | numbers | select(. > 0 and floor == .)')
curl -fsSL --retry 2 --connect-timeout 15 --max-time 60 "$api/$id" -o release.json
jq -e --arg name "$rootfs" --argjson expected "$selected" \
  --arg prefix "https://github.com/$repo/releases/download/" "$filter"'
  def valid:
    .state == "uploaded" and (.size | type == "number" and . > 0) and
    (.digest | test("^sha256:[0-9a-f]{64}$")) and
    (.browser_download_url | startswith($prefix) and endswith("/" + $name) and
     (test("[\\s?#]") | not));
  candidate | . == $expected and (.files[0] | valid)
' release.json >/dev/null
printf 'OpenWrt main x86/64 Release ID %s\n' "$id" >&2
url=$(printf '%s\n' "$selected" | jq -er '.files[0].browser_download_url')
digest=$(printf '%s\n' "$selected" | jq -er '.files[0].digest')
curl -fsSL --retry 2 --connect-timeout 15 --max-time 600 "$url" -o rootfs.tar.gz
printf '%s  rootfs.tar.gz\n' "${digest#sha256:}" | sha256sum -c -
mkdir /rootfs
tar --numeric-owner -xzf rootfs.tar.gz -C /rootfs
SH

FROM scratch AS automatic
COPY --from=fetch /rootfs/ /

FROM ${FROM_URL:-${FROM_DIGEST:-automatic}} AS openwrt
RUN --network=none apk --no-network del procd-ujail
CMD ["/sbin/init"]
