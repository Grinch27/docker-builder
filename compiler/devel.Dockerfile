# syntax=docker/dockerfile:1
# Requirements: reusable amd64 compiler image derived from sealed R12-C.
# Unknowns: rolling Ubuntu dependency compatibility inside BuildKit.
# Follow-up: integrate with the existing catalog after nonpublishing acceptance.
# Optimization: bind the installer without adding it to the final image layer.
# Risks/verification: no VPN credentials, host mounts or daemon startup.
ARG base_image=ubuntu:devel
FROM ${base_image}
RUN --mount=type=bind,source=install-compiler.sh,target=/tmp/install-compiler.sh,readonly \
    /bin/bash /tmp/install-compiler.sh
