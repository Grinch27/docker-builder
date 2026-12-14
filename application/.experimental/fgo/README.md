# FGO experimental Linux runtime

R1/R2 and R3-A/F headless tests passed; R3-F integrates the unified runtime.
R3-G passed all 11 upstream offline tests (Run 49062926152, 69.325 seconds).
Physical USB and actual task execution remain unverified. This dot-prefixed
experimental subtree is deliberately outside the production Catalog.
No game tasks are executed in CI and no image is published.

Research and implementation use ChatGPT Chat and the GitHub plugin; only public
repositories may run GitHub Actions. Private cross-repository execution requires
explicit user approval and an independently configured PAT if needed.

## Linux host

Use native Linux Docker Engine with Compose and a USB-data cable. Enable USB debugging
and authorize the new ADB public key on the phone. Do not run a competing host ADB
server. Host USB node permissions/udev and SELinux/AppArmor restrictions still apply.
The USB cgroup rule permits all major-189 nodes; use an isolated host where appropriate.

```sh
cd application/.experimental/fgo
docker compose up -d --build
docker compose exec fgo adb devices -l
```

Select the exact USB serial manually (not the first device). Replace SERIAL below.

```sh
docker compose exec fgo adb -s SERIAL get-state
docker compose exec fgo adb -s SERIAL shell wm size
docker compose exec -T fgo adb -s SERIAL exec-out screencap -p > screenshot.png
docker compose exec fgo python /app/probe.py --serial SERIAL
```

Unplug/replug the phone and rerun `adb devices -l`. Recreate the container with
`docker compose up -d --force-recreate` and confirm authorization persists.
Never upload screenshots, `adb-keys` or `fgo-config` to CI. Do not use `down -v`
if preserving authorization and settings. The runtime does not automatically start
or resume tasks. Manual input testing requires the user's explicit choice of a
harmless target on the device.

## Runtime and configuration

MaaPiCli, the generated Linux PI V2, resources and the unchanged upstream Agent
share `/opt/maafgo`. The CLI uses the bundled native libraries; the Agent uses
the wheel in `/opt/venv`. `fgo-config` persists `config/maa_pi_config.json`,
local Chaldea teams and other config files. The image contains the program and
resources; do not mount over the whole runtime.

```sh
docker compose exec fgo /opt/maafgo/MaaPiCli
```

After physical USB acceptance, use Manual input and the exact authorized USB
serial with `/usr/bin/adb`. Do not select Run tasks during device-only testing.
The Linux PI omits BBC process tasks, BBC conversion UI, MXU process control
and the editor entry until their Linux interfaces are ready. The native Chaldea
and offline BBC conversion modules and editor sources remain intact. The default
battle route is native, and regional close-game pipelines no longer call BBC.
The editor frontend is not built or served. Gameplay remains unverified.

## GitHub Actions

`(fgo)test.yml`: manual dispatch or scoped main push (excluding README-only
changes), one amd64 build, and native Compose configuration parsing. No USB mount
or simulated phone on a hosted runner. Select `mode` as `headless` (default),
`offline`, or `both` (one shared build). Ordinary pushes remain headless; the
head commit markers `[fgo-offline]` and `[fgo-both]` select the corresponding mode,
with both taking precedence. The probe without arguments does not discover
devices or execute tasks.

R3-F uses MaaPiCli Linux x86_64 v5.14.3 and MaaFgo v2.0.49 with maafw
constrained to 5.14.3. CI loads the generated PI with EOF, loads both regional
resource bundles and starts the unchanged Agent using the PI command and unified
root. The IPC test reads registrations, disconnects and reaps the child; it never
posts a task or binds a controller. Two disposable containers share a separate
named volume for native CLI configuration save and reload with a synthetic serial.
`r3_probe.py config-write --disposable-config` requires an empty target file path
and must never be used against the production `fgo-config` volume. It refuses
to overwrite an existing configuration. No USB device or game is required.

Offline mode reuses the pinned upstream public fixtures and the 11 R3-G tests
without adding them to the runtime image. R3-H adds a recognition-only probe
using the production native Framework/AgentClient libraries and the original
wheel-based MaaFgo Agent. It checks real reverse IPC OCR, badge exclusion and
repeat, and a blank-image miss, without executing the original Click action.
Both offline probes run without network or device mounts. These checks do not
establish MaaPiCli task execution, USB access, RSA persistence or hotplug; R4
remains a separate physical-device acceptance stage. R3-H requires runtime
acceptance before it can be considered verified.
