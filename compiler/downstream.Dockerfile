# syntax=docker/dockerfile:1
# Requirements: prove the local compiler image is usable as a Dockerfile FROM.
# Unknowns: native static zlib/glibc link under the actual rolling toolchain.
# Follow-up: qualify production downstream images separately.
# Optimization: build a tiny standalone runtime without any package download.
# Risks/verification: run the resulting binary; do not publish this image.
ARG compiler_image=local/compiler:devel
FROM ${compiler_image} AS builder
WORKDIR /build
COPY probe.c .
RUN cc -O2 -static -Wall -Wextra -Werror probe.c -lz -o probe

FROM scratch
COPY --from=builder /build/probe /probe
ENTRYPOINT ["/probe"]
