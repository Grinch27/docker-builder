# Experimental FGO native MXU runtime

Independent R10-B candidate. Historical `application/.experimental/fgo` and its
workflow are unchanged. The image uses official stable releases resolved at
build time, upstream MaaFgo requirements, and the original install-MXU.py.
The only user-facing UI is MXU's embedded browser UI. Xvfb/WebKitGTK are internal
runtime dependencies. No desktop session, VNC, MaaPiCli or custom panel is bundled.

## Offline deployment candidate

Use native Linux Docker Engine with Compose and an explicitly authorized phone.
Import the tested image archive after CI succeeds:

```sh
docker load -i fgo-mxu-linux-amd64.tar.zst
docker compose up -d --no-build --pull never
```

For split archives use `cat fgo-mxu-linux-amd64.tar.zst.part* | zstd -dc | docker load`.
Visit http://127.0.0.1:12701/ . Do not publish ADB (5037) or the native Web API
externally. Loopback publication is not authentication; use only on a trusted
local host. Other containers on the same network may access the native API.
Do not reuse production configuration or ADB key volumes automatically. The new
project and tag are distinct; never run both ADB servers against the same USB phone.
Stop the previous deployment with approval before local device testing.

The fresh configuration uses the upstream config schema and enables LAN binding
inside the container without overriding the native port. No task instances are
seeded. ADB authorizations, configuration and debug logs use separate named
volumes. Do not use `down -v` if preserving them. Browser closure is intended
not to stop MXU or its tasks; stopping the service does stop its execution engine.

## CI and remaining acceptance

CI uses one amd64 build, a disposable USB-free Compose, original MXU HTTP API
and a network-isolated startup test, then exports one zstd image archive (split
if needed) and Compose, with a three-day Artifact retention period. It does not
connect real phones, post task requests, publish an image or use production data.

Real browser rendering, USB and wireless pairing, screenshot and task operation,
configuration persistence, and remote access to the native Battle Editor require
local acceptance. The editor's upstream loopback and token restrictions are
unchanged; the native launch path may require an additional local access method.
