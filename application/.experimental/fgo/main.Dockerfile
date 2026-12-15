# Requirements: Linux headless ADB and MaaFramework, no game startup.
# Unknowns: physical USB permissions and Linux task execution compatibility.
# Future: physical device acceptance, offline replay and clean-volume Web UI onboarding.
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
# Install the original CLI and Agent into one root; keep wheel libraries separate.
COPY probe.py r3_probe.py /app/
RUN mkdir -p /tmp/maapicli \
    && curl -fsSL "https://github.com/MaaXYZ/MaaPiCli/releases/download/v${MAAFW_VERSION}/MAA-MaaPiCli-linux-x86_64-v${MAAFW_VERSION}.zip" -o /tmp/maapicli.zip \
    && unzip -q /tmp/maapicli.zip -d /tmp/maapicli \
    && git clone --depth 1 --branch "${MAAFGO_VERSION}" --filter=blob:none --sparse \
        https://github.com/xlxyvergil/MaaFgo.git /opt/maafgo \
    && git -C /opt/maafgo sparse-checkout set assets agent tools \
    && git -C /opt/maafgo rev-parse HEAD \
    && python /app/r3_probe.py prepare "${MAAFGO_VERSION}" \
    && find /opt/maafgo/assets -mindepth 1 -maxdepth 1 -exec mv -t /opt/maafgo {} + \
    && rmdir /opt/maafgo/assets \
    && find /tmp/maapicli/bin -mindepth 1 -maxdepth 1 ! -name interface.json \
        -exec mv -t /opt/maafgo {} + \
    && mv /tmp/maapicli/maafw-version.txt /opt/maafgo/ \
    && chmod +x /opt/maafgo/MaaPiCli \
    && mkdir -p /opt/maafgo/config \
    && rm -rf /tmp/maapicli /tmp/maapicli.zip /opt/maafgo/.git /opt/maafgo/tools

COPY panel-web/server.py panel-web/features.py panel-web/app.js panel-web/index.html \
    panel-web/style.css panel-web/icon.svg panel-web/verify.py /panel/
WORKDIR /opt/maafgo
CMD ["adb", "server", "nodaemon"]
