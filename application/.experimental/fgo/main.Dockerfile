# Requirements: Linux headless ADB and MaaFramework, no game startup.
# Unknowns: actual USB permissions and Linux native-library compatibility.
# Future: MaaFgo Agent portability, offline replay, scrcpy and Web UI.
# Risks/verification: persistent ADB keys; verify native imports and real USB separately.
ARG base_image=ubuntu:devel
FROM ${base_image}
ARG MAAFW_VERSION=5.14.3
ENV DEBIAN_FRONTEND=noninteractive \
    PATH=/opt/venv/bin:$PATH \
    HOME=/root \
    PYTHONUNBUFFERED=1
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        adb ca-certificates usbutils python3 python3-venv \
        libstdc++6 libgomp1 libatomic1 libgl1 libglib2.0-0t64 \
    && python3 -m venv /opt/venv \
    && pip install --no-cache-dir "maafw==${MAAFW_VERSION}" \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY probe.py /app/probe.py
CMD ["adb", "server", "nodaemon"]
