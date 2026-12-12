# Requirements: load tagged MaaFgo bundles and exercise isolated native Agent IPC.
# Unknowns: PI/Pipeline version compatibility and native IPC behavior on Linux.
# Future: physical device acceptance and remaining task compatibility.
# Risks/verification: no controller, no game task, bounded child-process lifecycle.
"""R3 resource and cross-runtime IPC probes."""

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys


ROOT = Path("/opt/maafgo")


def load_resources():
    from maa.resource import Resource
    from maa.toolkit import Toolkit

    Toolkit.init_option(ROOT)
    root = ROOT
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


def prepare_linux(version):
    # Reuse platform-neutral helpers from the tagged upstream preparation tool.
    assets = ROOT / "assets"
    sys.path.insert(0, str(ROOT / "tools"))
    from prepare_android import (
        NATIVE_NEXT, adapt_scan_select, load_interface, option_refs,
        read_json, write_json,
    )

    data = load_interface(assets)
    removed = {
        "启动bbc",
        "关闭bbc",
        "BBC 配置转 Chaldea 本地队伍",
        "打开编队与战斗编辑器",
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

        for field in option.get("inputs", []):
            if field.get("input_type") == "file":
                field.pop("input_type")
                field.pop("file_dialog_dir", None)
                field.pop("file_dialog_filters", None)
                field.setdefault("pipeline_type", "string")

    data["agent"] = {"child_exec": "python3",
                     "child_args": ["-u", "./agent/main.py"]}
    data["version"] = version.removeprefix("v")
    write_json(assets / "interface.json", data)

    # Use the upstream native default, including tasks without battle_mode.
    daily = assets / "resource/base/pipeline/日常战斗.json"
    pipeline = read_json(daily)
    pipeline["通用战斗调度"]["next"] = NATIVE_NEXT
    pipeline["执行bbc战斗"] = {"enabled": False}
    pipeline["执行战斗结束"] = {"enabled": False}
    write_json(daily, pipeline)

    for region in ("cn", "jp"):
        path = assets / "resource" / region / "pipeline/关闭游戏.json"
        pipeline = read_json(path)
        pipeline.pop("关闭bbc", None)
        pipeline["关闭游戏"].pop("next", None)
        write_json(path, pipeline)

    print("Linux PI tasks:", len(data["task"]), "options:", len(data["option"]))
    print("Excluded desktop tasks:", sorted(removed))
    print("Native dispatch and CN/JP close-game pipelines adapted")


def run_interface():
    subprocess.run([str(ROOT / "MaaPiCli")], cwd=ROOT,
                   stdin=subprocess.DEVNULL, timeout=30, check=True)


def test_config(write=False):
    # Synthetic device identifiers only; never connect or select Run tasks.
    path = ROOT / "config/maa_pi_config.json"
    marker = "r3-config-persisted"
    if write:
        data = json.loads((ROOT / "interface.json").read_text(encoding="utf-8"))
        seed = {
            "controller": {"name": data["controller"][0]["name"]},
            "adb": {"name": "r3-config-before", "adb_path": "/usr/bin/adb",
                    "address": "r3-config-before"},
            "resource": data["resource"][0]["name"],
            "resource_option": [{"name": "资源包类型-cn", "value": "cn"}],
            "task": [],
        }
        path.write_text(json.dumps(seed, ensure_ascii=False), encoding="utf-8")
        # Native menu: Switch controller -> Manual input -> path -> serial.
        # EOF at the next menu, never select Run tasks.
        inputs = "1\n2\n/usr/bin/adb\n" + marker + "\n"
        subprocess.run([str(ROOT / "MaaPiCli")], cwd=ROOT, input=inputs,
                       text=True, timeout=30, check=True)

    saved = json.loads(path.read_text(encoding="utf-8"))
    if saved["adb"]["address"] != marker or saved["task"]:
        raise RuntimeError("Persisted CLI configuration differs")
    result = subprocess.run([str(ROOT / "MaaPiCli")], cwd=ROOT,
                            stdin=subprocess.DEVNULL, text=True,
                            stdout=subprocess.PIPE, timeout=30, check=True)
    print(result.stdout)
    if "### Current configuration ###" not in result.stdout or marker not in result.stdout:
        raise RuntimeError("MaaPiCli did not load the saved configuration")
    print("CLI configuration saved" if write else "CLI configuration restored")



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

    Toolkit.init_option(ROOT)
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
        interface = json.loads((ROOT / "interface.json").read_text(encoding="utf-8"))
        agent = interface["agent"]
        command = [agent["child_exec"], *agent["child_args"], client.identifier]
        print("Agent command:", command[:-1], "cwd:", ROOT)

    terminated = False
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        cwd=ROOT,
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
    parser.add_argument("mode", choices=("resources", "ipc", "server", "interface", "upstream-ipc",
                                         "prepare", "config-write", "config-read"))
    parser.add_argument("identifier", nargs="?")
    args = parser.parse_args()
    if args.mode == "resources":
        load_resources()
    elif args.mode == "prepare":
        if not args.identifier:
            parser.error("prepare mode requires the upstream tag")
        prepare_linux(args.identifier)
    elif args.mode == "interface":
        run_interface()
    elif args.mode in ("config-write", "config-read"):
        test_config(write=args.mode == "config-write")
    elif args.mode in ("ipc", "upstream-ipc"):
        probe_ipc(upstream=args.mode == "upstream-ipc")
    else:
        if not args.identifier:
            parser.error("server mode requires an identifier")
        run_server(args.identifier)


if __name__ == "__main__":
    main()
