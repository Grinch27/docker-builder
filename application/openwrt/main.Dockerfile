# Requirements: boot the selected OpenWrt x86/64 rootfs directly in Docker.
# Unknowns: host kernel support for routing and firewall features.
# Optimization: use Ubuntu only to download and extract the rootfs.
# Risks/verification: omit nested service jail; Docker security remains enabled.
ARG base_image=ubuntu:devel
FROM ${base_image} AS downloader
RUN set -eux; \
    export DEBIAN_FRONTEND=noninteractive; \
    apt-get -qq -o APT::Update::Error-Mode=any update; \
    apt-get -qq -y install --no-install-recommends ca-certificates curl; \
    mkdir -p /rootfs; \
    curl -fsSL --retry 3 --connect-timeout 15 \
      'https://github.com/Grinch27/openwrt-compiler/releases/download/main%2B6.18.64%2Bx86_64/openwrt-x86-64-generic-rootfs.tar.gz' \
      -o /tmp/rootfs.tar.gz; \
    tar -xzf /tmp/rootfs.tar.gz -C /rootfs

FROM scratch
COPY --from=downloader /rootfs /
RUN --network=none apk del procd-ujail
CMD ["/sbin/init"]
