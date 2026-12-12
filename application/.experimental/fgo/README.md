# FGO R1/R2 experimental runtime

Status: source candidate only; Docker build, Linux native loading and USB tests pending.
This dot-prefixed experimental subtree is deliberately outside the production Catalog.
No FGO tasks or agents are launched; no image is published.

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
Never upload screenshots or the `adb-keys` volume to CI. Do not use `down -v` if
preserving authorization. The initial candidate does not implement automatic task
resumption or touch tests. Manual input testing requires the user's explicit choice
of a harmless target on the device.

## GitHub Actions

`(fgo)test.yml`: manual dispatch or scoped main push, amd64 build, ADB daemon and native MaaFramework
Resource/Tasker initialization. No USB mount or simulated phone on a hosted runner.
The probe without arguments does not discover devices or execute tasks.

R3-A/B uses the official MaaPiCli Linux x86_64 v5.14.3 package and MaaFgo
v2.0.49 requirements with maafw constrained to 5.14.3. The CLI startup test uses
the upstream EOF fixture and closed stdin, never direct task execution (-d).
The bundled C++ runtime is separate from the Python wheel. R3-C/D checks the actual tagged PI V2 and both regional resource bundles.
A separate IPC probe uses the official CLI native libraries via the Python binding
and a child process using the wheel libraries. Only an inert test Action is
registered; no controller is connected and no task is posted. Upstream Agent
platform adaptation and game execution remain outside these tests.
