# Requirements: load tagged MaaFgo bundles and exercise isolated native Agent IPC.
# Unknowns: PI/Pipeline version compatibility and native IPC behavior on Linux.
# Future: upstream Agent platform adaptation and actual device acceptance.
# Risks/verification: no controller, no game task, bounded child-process lifecycle.
"""R3 resource and cross-runtime IPC probes."""

import argparse
import json
import os
from pathlib import Path
import signal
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


def preview_interface():
    # Reuse only platform-neutral helpers from upstream's preparation tool.
    # This is a CLI parser experiment, not a runnable Linux task profile.
    root = Path("/opt/maafgo")
    assets = root / "assets"
    sys.path.insert(0, str(root / "tools"))
    from prepare_android import adapt_scan_select, load_interface, option_refs

    data = load_interface(assets)
    removed = {
        "启动bbc",
        "关闭bbc",
        "BBC 配置转 Chaldea 本地队伍",
        "__MXU_KILLPROC__",
    }
    data["task"] = [task for task in data["task"] if task["name"] not in removed]
    for preset in data.get("preset", []):
        preset["task"] = [
            task for task in preset["task"] if task["name"] not in removed
        ]

    options = data["option"]
    for option in options.values():
        cases = option.get("cases", [])
        if {"bbc", "native"} <= {case["name"] for case in cases}:
            option["cases"] = [case for case in cases if case["name"] == "native"]
            option.pop("default", None)
            option["default_case"] = "native"

    pending = list(option_refs({key: value for key, value in data.items()
                                if key != "option"}))
    pending.extend(data.get("global_option", []))
    used = set()
    while pending:
        name = pending.pop()
        if name not in used:
            used.add(name)
            pending.extend(option_refs(options[name]))

    data["option"] = {name: option for name, option in options.items()
                      if name in used}
    for name, option in data["option"].items():
        if option.get("type") == "scan_select":
            adapt_scan_select(name, option, assets)
            print("Converted scan_select:", name)
        if option.get("type", "select") in ("select", "switch", "checkbox"):
            if "default" in option:
                option.setdefault("default_case", option.pop("default"))

    print("PI preview tasks:", len(data["task"]),
          "options:", len(data["option"]))
    print("Excluded BBC/MXU tasks:", sorted(removed))
    interface = assets / "interface.json"
    original = interface.read_bytes()
    try:
        interface.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        subprocess.run([str(assets / "MaaPiCli")], stdin=subprocess.DEVNULL,
                       timeout=30, check=True)
    finally:
        interface.write_bytes(original)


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


def probe_ipc(upstream=False):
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
    client.set_timeout(30000 if upstream else 10000)
    environment = os.environ.copy()
    environment.pop("MAAFW_BINARY_PATH", None)
    command = [sys.executable, __file__, "server", client.identifier]
    if upstream:
        command = [
            sys.executable, "-u", "/opt/maafgo/agent/main.py",
            client.identifier,
        ]
        print("Agent entry:", command[2])

    terminated = False
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        env=environment,
    ) as child:
        try:
            if not client.connect():
                raise RuntimeError("Agent IPC connection failed")
            print("Agent connected:", client.connected)
            actions = client.custom_action_list
            print("Agent custom actions:", actions)
            if upstream:
                recognitions = client.custom_recognition_list
                print("Agent custom recognitions:", recognitions)
                print("Agent registration counts:", len(actions), len(recognitions))
                required = {"auto_battle", "auto_battle_repeat"}
                if not required.issubset(actions):
                    raise RuntimeError("Native battle actions are missing")
                if "formation_restriction_enabled" not in recognitions:
                    raise RuntimeError("Native recognition is missing")
            elif "DockerIpcProbe" not in actions:
                raise RuntimeError("Agent registration was not received")
            if not client.connected:
                raise RuntimeError("Agent connection was lost")
        finally:
            disconnected = None
            try:
                if client.connected:
                    disconnected = client.disconnect()
                    print("Agent disconnected:", disconnected)
            finally:
                child.stdin.close()
                try:
                    child.wait(timeout=5 if upstream else 10)
                except subprocess.TimeoutExpired:
                    if not upstream:
                        child.kill()
                        child.wait()
                        raise
                    # The original CLI also terminates its Agent child on cleanup.
                    print("Agent still waiting; sending SIGTERM")
                    child.terminate()
                    terminated = True
                    try:
                        child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
                        raise
            print("Agent process exit:", child.returncode)
            if disconnected is False:
                raise RuntimeError("Agent disconnect failed")
        if child.returncode != 0 and not (
            terminated and child.returncode == -signal.SIGTERM
        ):
            raise RuntimeError(f"Agent process exit: {child.returncode}")
    print("Original MaaFgo Agent IPC completed" if upstream
          else "Cross-runtime IPC probe completed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("resources", "ipc", "server", "interface", "upstream-ipc"))
    parser.add_argument("identifier", nargs="?")
    args = parser.parse_args()
    if args.mode == "resources":
        load_resources()
    elif args.mode == "interface":
        preview_interface()
    elif args.mode in ("ipc", "upstream-ipc"):
        probe_ipc(upstream=args.mode == "upstream-ipc")
    else:
        if not args.identifier:
            parser.error("server mode requires an identifier")
        run_server(args.identifier)


if __name__ == "__main__":
    main()
