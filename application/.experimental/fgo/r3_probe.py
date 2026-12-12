# Requirements: load tagged MaaFgo bundles and exercise isolated native Agent IPC.
# Unknowns: PI/Pipeline version compatibility and native IPC behavior on Linux.
# Future: upstream Agent platform adaptation and actual device acceptance.
# Risks/verification: no controller, no game task, bounded child-process lifecycle.
"""R3 resource and cross-runtime IPC probes."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys


def load_resources():
    from maa.resource import Resource
    from maa.toolkit import Toolkit

    Toolkit.init_option("/app")
    root = Path("/opt/maafgo/assets")
    interface = json.loads((root / "interface.json").read_text(encoding="utf-8"))
    print("PI version:", interface["interface_version"], "project:", interface["name"])
    for definition in interface["resource"]:
        resource = Resource()
        print("Resource:", definition["name"])
        for relative in definition["path"]:
            job = resource.post_bundle(root / relative).wait()
            print(relative, job.status)
            if not job.succeeded:
                raise RuntimeError(f"Bundle load failed: {relative}")


def run_server(identifier):
    from maa.agent.agent_server import AgentServer
    from maa.custom_action import CustomAction

    @AgentServer.custom_action("DockerIpcProbe")
    class DockerIpcProbe(CustomAction):
        def run(self, context, argv):
            return True

    if not AgentServer.start_up(identifier):
        raise RuntimeError("AgentServer.start_up failed")
    print("AgentServer started", flush=True)
    try:
        sys.stdin.read()
    finally:
        AgentServer.shut_down()
        print("AgentServer shut down", flush=True)


def probe_ipc():
    from maa.agent_client import AgentClient
    from maa.resource import Resource
    from maa.toolkit import Toolkit
    from maa.library import Library

    Toolkit.init_option("/app")
    resource = Resource()
    client = AgentClient()
    print("Client library:", Library.agent_client_libpath)
    if not client.identifier or not client.bind(resource):
        raise RuntimeError("Agent client initialization failed")
    client.set_timeout(10000)
    environment = os.environ.copy()
    environment.pop("MAAFW_BINARY_PATH", None)
    with subprocess.Popen(
        [sys.executable, __file__, "server", client.identifier],
        stdin=subprocess.PIPE,
        env=environment,
    ) as child:
        try:
            if not client.connect():
                raise RuntimeError("Agent IPC connection failed")
            print("Agent connected:", client.connected)
            actions = client.custom_action_list
            print("Agent custom actions:", actions)
            if not client.connected or "DockerIpcProbe" not in actions:
                raise RuntimeError("Agent registration was not received")
        finally:
            if client.connected:
                print("Agent disconnected:", client.disconnect())
            child.stdin.close()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                raise
        if child.returncode != 0:
            raise RuntimeError(f"Agent process exit: {child.returncode}")
    print("Cross-runtime IPC probe completed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("resources", "ipc", "server"))
    parser.add_argument("identifier", nargs="?")
    args = parser.parse_args()
    if args.mode == "resources":
        load_resources()
    elif args.mode == "ipc":
        probe_ipc()
    else:
        if not args.identifier:
            parser.error("server mode requires an identifier")
        run_server(args.identifier)


if __name__ == "__main__":
    main()
