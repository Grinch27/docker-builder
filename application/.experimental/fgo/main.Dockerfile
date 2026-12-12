# Requirements: Linux headless ADB and MaaFramework, no game startup.
# Unknowns: actual USB permissions and Linux native-library compatibility.
# Future: MaaFgo Agent portability, offline replay, scrcpy and Web UI.
# Risks/verification: persistent ADB keys; verify native imports and real USB separately.
ARG base_image=ubuntu:devel
FROM ${base_image}
ARG MAAFW_VERSION=5.14.3
ARG MAAFGO_VERSION=v2.0.49
ENV DEBIAN_FRONTEND=noninteractive \
    PATH=/opt/venv/bin:$PATH \
    HOME=/root \
    PYTHONUNBUFFERED=1
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        adb ca-certificates curl git unzip usbutils python3 python3-venv \
        libstdc++6 libgomp1 libatomic1 libgl1 libglib2.0-0t64 \
    && python3 -m venv /opt/venv \
    && pip install --no-cache-dir "maafw==${MAAFW_VERSION}" \
        -r "https://raw.githubusercontent.com/xlxyvergil/MaaFgo/${MAAFGO_VERSION}/requirements.txt" \
    && rm -rf /var/lib/apt/lists/*
# Keep the CLI's bundled runtime separate from the Python wheel's libraries.
RUN mkdir -p /opt/maapicli \
    && curl -fsSL "https://github.com/MaaXYZ/MaaPiCli/releases/download/v${MAAFW_VERSION}/MAA-MaaPiCli-linux-x86_64-v${MAAFW_VERSION}.zip" -o /tmp/maapicli.zip \
    && unzip -q /tmp/maapicli.zip -d /opt/maapicli \
    && rm /tmp/maapicli.zip \
    && chmod +x /opt/maapicli/bin/MaaPiCli \
    && curl -fsSL "https://raw.githubusercontent.com/MaaXYZ/MaaPiCli/v${MAAFW_VERSION}/test/cli/fixtures/eof/interface.json" -o /opt/maapicli/bin/interface.json

# Retain the tagged upstream assets and Agent without launching game tasks.
RUN git clone --depth 1 --branch "${MAAFGO_VERSION}" --filter=blob:none --sparse \
        https://github.com/xlxyvergil/MaaFgo.git /opt/maafgo \
    && git -C /opt/maafgo sparse-checkout set assets agent tools \
    && git -C /opt/maafgo rev-parse HEAD \
    && find /opt/maapicli/bin -mindepth 1 -maxdepth 1 ! -name interface.json \
        -exec cp -a -t /opt/maafgo/assets {} +

WORKDIR /app
COPY probe.py r3_probe.py /app/
CMD ["adb", "server", "nodaemon"]
