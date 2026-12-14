# Requirements: load tagged MaaFgo bundles and exercise native Agent IPC and offline OCR.
# Unknowns: production native libraries and reverse IPC OCR compatibility on Linux.
# Future: physical device acceptance and remaining task compatibility.
# Risks/verification: no device or game task; reject input, protect config, bound Agent lifecycle.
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
        # Never overwrite a real config or follow a pre-existing symlink.
        with path.open("x", encoding="utf-8") as stream:
            json.dump(seed, stream, ensure_ascii=False)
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


def test_native_recognition(resource, fixture):
    """Run the upstream badge recognition over real IPC without executing an action."""
    import cv2
    import numpy as np
    from maa.controller import CustomController
    from maa.pipeline import JCustomRecognition, JRecognitionType
    from maa.tasker import Tasker

    badge = cv2.imdecode(np.fromfile(fixture, dtype=np.uint8), cv2.IMREAD_COLOR)
    if badge is None or badge.shape[:2] != (51, 51):
        raise RuntimeError("Invalid upstream badge fixture")
    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    height, width = badge.shape[:2]
    image[200:200+height, 800:800+width] = badge
    image[340:340+height, 910:910+width] = badge

    class RecognitionController(CustomController):
        def __init__(self):
            self.input_attempts = 0
            super().__init__()

        def connect(self):
            return True

        def request_uuid(self):
            return "fgo-native-recognition-memory-only"

        def get_features(self):
            return 0

        def screencap(self):
            return image.copy()

        def reject(self, *args):
            self.input_attempts += 1
            return False

        start_app = stop_app = click = swipe = reject
        touch_down = touch_move = touch_up = reject
        click_key = input_text = key_down = key_up = reject
        scroll = relative_move = reject

        def shell(self, cmd, timeout):
            self.input_attempts += 1
            return None

    node = resource.get_node_data("Free-地图数字")
    if not node or node["recognition"]["type"] != "Custom":
        raise RuntimeError("Original badge recognition node is missing")
    params = node["recognition"]["param"]
    if params["custom_recognition"] != "free_quest_badge":
        raise RuntimeError("Unexpected badge recognition implementation")
    controller = RecognitionController()
    if not controller.post_connection().wait().succeeded:
        raise RuntimeError("Memory-only controller connection failed")
    tasker = Tasker()
    if not tasker.bind(resource, controller) or not tasker.inited:
        raise RuntimeError("Native recognition Tasker initialization failed")

    def recognize(frame, excluded=None):
        recognition_params = dict(params)
        if excluded is not None:
            recognition_params["custom_recognition_param"] = {
                **params["custom_recognition_param"], "excluded_clicks": excluded,
            }
        job = tasker.post_recognition(JRecognitionType.Custom,
                                      JCustomRecognition(**recognition_params), frame).wait()
        detail = job.get()
        if not job.succeeded or detail is None or len(detail.nodes) != 1:
            raise RuntimeError("No valid native recognition task detail")
        node_detail = detail.nodes[0]
        if node_detail is None or node_detail.recognition is None or node_detail.action is not None:
            raise RuntimeError("Expected recognition detail without an action")
        return node_detail.recognition

    def badge_result(result):
        if not result.hit or result.box is None:
            raise RuntimeError("Remote badge recognition did not hit")
        digit = result.raw_detail["best"]["detail"]["digit"]["best"]
        if digit["text"] != "1" or not digit["score"] > .99:
            raise RuntimeError(f"Unexpected remote OCR result: {digit}")
        box = list(result.box)
        if box[2:] != [1, 1]:
            raise RuntimeError(f"Unexpected badge result box: {box}")
        print("Remote badge:", box, "digit:", digit["text"], "score:", digit["score"])
        return box

    try:
        first = badge_result(recognize(image))
        print("R3-H1 PASS: original Agent reverse IPC OCR")
        second = badge_result(recognize(image, [first[:2]]))
        restored = badge_result(recognize(image))
        if (second[0]-first[0], second[1]-first[1]) != (110, 140) or restored != first:
            raise RuntimeError("Remote badge exclusion or repeat differs")
        print("R3-H2 PASS: exclusion and repeat")
        miss = recognize(np.zeros_like(image))
        if miss.hit or miss.box is not None:
            raise RuntimeError("Blank image unexpectedly matched")
        if controller.input_attempts:
            raise RuntimeError("Unexpected input or shell callback")
        print("R3-H3 PASS: blank image, no action or input")
    finally:
        tasker.post_stop().wait()


def probe_ipc(fixture=None):
    from maa.agent_client import AgentClient
    from maa.resource import Resource
    from maa.toolkit import Toolkit
    from maa.library import Library

    Toolkit.init_option(ROOT)
    resource = Resource()
    if fixture is not None:
        if (Library.framework_libpath != ROOT / "libMaaFramework.so" or
                Library.agent_client_libpath != ROOT / "libMaaAgentClient.so"):
            raise RuntimeError("Expected production native libraries for R3-H")
        print("Framework library:", Library.framework_libpath)
        if not resource.use_cpu():
            raise RuntimeError("Unable to select CPU recognition")
        for region in ("base", "jp"):
            if not resource.post_bundle(ROOT / "resource" / region).wait().succeeded:
                raise RuntimeError(f"Bundle load failed: {region}")

    client = AgentClient()
    print("Client library:", Library.agent_client_libpath)
    if not client.identifier or not client.bind(resource):
        raise RuntimeError("Agent client initialization failed")
    if not client.set_timeout(30000):
        raise RuntimeError("Agent timeout setup failed")
    environment = os.environ.copy()
    environment.pop("MAAFW_BINARY_PATH", None)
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
            recognitions = client.custom_recognition_list
            print("Agent custom recognitions:", recognitions)
            print("Agent registration counts:", len(actions), len(recognitions))
            required = {"auto_battle", "auto_battle_repeat"}
            if not required.issubset(actions):
                raise RuntimeError("Native battle actions are missing")
            if "formation_restriction_enabled" not in recognitions:
                raise RuntimeError("Native recognition is missing")
            if fixture is not None:
                if "free_quest_badge" not in recognitions:
                    raise RuntimeError("Original Agent badge recognition is missing")
                test_native_recognition(resource, fixture)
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
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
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
    print("Original MaaFgo Agent IPC completed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("resources", "interface", "upstream-ipc",
                                         "prepare", "config-write", "config-read",
                                         "native-recognition"))
    parser.add_argument("identifier", nargs="?")
    parser.add_argument("--disposable-config", action="store_true",
                        help="Confirm config-write targets an empty, disposable test volume")
    args = parser.parse_args()
    if args.mode == "config-write" and not args.disposable_config:
        parser.error("config-write requires --disposable-config")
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
    elif args.mode == "upstream-ipc":
        probe_ipc()
    elif args.mode == "native-recognition":
        if not args.identifier:
            parser.error("native-recognition requires the upstream badge fixture")
        probe_ipc(Path(args.identifier))


if __name__ == "__main__":
    main()
