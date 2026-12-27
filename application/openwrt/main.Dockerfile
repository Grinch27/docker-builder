# syntax=docker/dockerfile:1.17
# Requirements: boot a selected published OpenWrt x86/64 rootfs in Docker.
# Unknowns: actual BuildKit remote unpack/checksum support and export cost.
# Optimization: native remote ADD eliminates the Ubuntu downloader and APT.
# Risks/verification: keep default standalone/Meta-app baseline; CI passes both resolved args.
FROM scratch
ARG ROOTFS_URL=https://github.com/Grinch27/openwrt-compiler/releases/download/main%2B6.18.64%2Bx86_64/openwrt-x86-64-generic-rootfs.tar.gz
ARG ROOTFS_DIGEST=sha256:1d5cdc62509c08e4352919bf9d64d3d0721a76183e5a58383084245df9cf0557
ADD --unpack=true --checksum=${ROOTFS_DIGEST} ${ROOTFS_URL} /
RUN --network=none apk --no-network del procd-ujail
CMD ["/sbin/init"]
