#!/usr/bin/env bash
# Requirements: verify Docker bridge containers resolve through the runner-local DNSCrypt listener.
# Unknowns: one or both VPN images may be unavailable if an independent image build failed.
# Optimization: reuse an already-built test image; do not pull a separate diagnostic image.
# Risks/verification: require the container resolver to equal the private bridge gateway and resolve a public name.
set -euo pipefail
export LC_ALL=C

bridge_gateway="$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}')"
[[ -n "${bridge_gateway}" ]] || {
    printf 'Docker bridge gateway was not found.\n' >&2
    exit 1
}

tested_images=0
for image in local/cloudflare-warp:test local/adguardvpn-cli:test; do
    if ! docker image inspect "${image}" >/dev/null 2>&1; then
        continue
    fi

    printf '\n--- Docker DNS verification: %s ---\n' "${image}"
    resolver_file="$(docker run --rm --network bridge --entrypoint /bin/sh "${image}" -c 'cat /etc/resolv.conf')"
    printf '%s\n' "${resolver_file}"
    if ! grep -Fqx "nameserver ${bridge_gateway}" <<<"${resolver_file}"; then
        printf 'Container %s does not use the DNSCrypt bridge gateway %s.\n' \
            "${image}" "${bridge_gateway}" >&2
        exit 1
    fi

    docker run --rm --network bridge --entrypoint /bin/sh "${image}" -c '
        set -eu
        if command -v getent >/dev/null 2>&1; then
            getent hosts example.com >/dev/null
        elif command -v nslookup >/dev/null 2>&1; then
            nslookup example.com >/dev/null
        else
            printf "No DNS lookup utility is available in the test image.\n" >&2
            exit 1
        fi
    '
    printf 'DNSCrypt resolution passed in %s.\n' "${image}"
    tested_images=$((tested_images + 1))
done

if ((tested_images == 0)); then
    printf 'No successfully built VPN image was available for the Docker DNS check.\n' >&2
    exit 1
fi

printf 'Docker bridge DNSCrypt verification passed for %s image(s); gateway=%s.\n' \
    "${tested_images}" "${bridge_gateway}"
