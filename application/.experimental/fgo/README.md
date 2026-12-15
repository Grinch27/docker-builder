# FGO experimental Linux runtime

R1/R2 and R3-A/F headless tests passed; R3-F integrates the unified runtime.
R3-G passed all 11 upstream offline tests (Run 49062926152, 69.325 seconds).
R4 physical USB, screenshot, hotplug and persistence passed on the original Run #11 image.
This Web UI integration is a new candidate; its image and real device path are not yet verified.
Actual task execution remains unverified. This dot-prefixed
experimental subtree is deliberately outside the production Catalog.
No game tasks are executed in CI and no image is published.

Research and implementation use ChatGPT Chat and the GitHub plugin; only public
repositories may run GitHub Actions. Private cross-repository execution requires
explicit user approval and an independently configured PAT if needed.

## Browser-first deployment

The default Compose is runtime-only (no build section, pull_policy: never) and uses one image in two roles: the existing USB/ADB service
and the bundled management panel. No host Python, desktop, Webtop, MXU or
frontend source bind mount is needed. The panel only manages configuration and
consented previews; it never runs tasks or sends input.

Extract the new tested-image Artifact into an empty directory. Import its image
with `docker load -i fgo-linux-amd64.tar.zst` (or concatenate ordered `.partNNN`
files through `zstd -dc | docker load`). Verify the existing `local/fgo:main`
label does not conflict before loading. From the extracted directory:

```sh
docker compose -p fgo-r4 up -d --no-build --pull never
docker compose -p fgo-r4 exec -T panel cat /tmp/panel-pairing-code
```

Visit http://127.0.0.1:18766/ and enter the local pairing code. The code is
created in a private tmpfs at panel startup; do not share it. Restart the panel
to invalidate all paired browser sessions. Only the browser tab keeps a session
token and role. For read-only status, tasks and sanitized logs, use the separate
code at `/tmp/panel-view-code`. The server rejects edits and screenshot access
for viewer sessions. This is local capability-based access, not named-account
authentication, a multi-user tenancy model or a remote-access system. Logout
clears the browser token; panel restart revokes both server capabilities.
Do not bind the port to external interfaces or expose ADB port 5037. Every API
except the minimal health endpoint/static assets requires pairing and request
origin validation; sensitive writes and previews additionally require consent.

On an empty configuration volume, connect and authorize exactly the intended USB
phone, refresh, select the device explicitly, and complete the native menu for
resource and initial task. Save only after reviewing the draft. No task starts.
Health reports unconfigured separately from configuration/runtime errors. Existing
configuration is not rewritten on startup. CN/JP changes that leave incompatible
resource options are refused; cross-region migration is not yet validated.

For an existing R4 deployment, use the original Compose project name and volumes.
Do not load a different image ID over an existing tag or recreate an in-use
service without approval. Keep the old override file as a local reference, but
use `-f compose.yml` explicitly so it is not applied to the bundled panel. Never
mount `panel-web` over `/panel` in the delivered image. Do not run a second
configuration writer (including native CLI) while a web draft is open. The native
config lock and byte comparison reject concurrent changes at save time.

## Linux host

Use native Linux Docker Engine with Compose and a USB-data cable. Enable USB debugging
and authorize the new ADB public key on the phone. Do not run a competing host ADB
server. Host USB node permissions/udev and SELinux/AppArmor restrictions still apply.
The USB cgroup rule permits all major-189 nodes; use an isolated host where appropriate.

```sh
cd application/.experimental/fgo
docker compose build fgo
docker compose up -d --no-build --pull never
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

## Web UI acceptance

CI runs `/panel/verify.py` in a no-network, no-USB, read-only disposable container
with independent tmpfs paths for `/live`, `/opt/maafgo/config`, debug and `/tmp`.
It uses synthetic USB discovery for onboarding, but the original MaaPiCli generates
the draft and the real HTTP server and publication code are exercised. Existing
headless/offline/both tests remain unchanged. Export is allowed only when both
old tests, the new panel test and the bundled Compose startup test succeed. The latter copies only the runtime Compose into a disposable directory, substitutes an empty USB directory, removes USB cgroup permissions, and starts both roles without build or pull. It checks the published loopback HTTP endpoint, unconfigured state, bundled assets and actual shared ADB connection with no devices. It does not test physical USB or browser rendering. Real browser/USB validation of the new
image is a separate acceptance step; do not run verify.py against production volumes.

MXU v2.13.0 with Xvfb and D-Bus remains an independent research candidate. It is
not part of this default image, and its task/click routes must not be exposed to
real devices before explicit approval and access-control validation.
