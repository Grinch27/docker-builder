# 仅限用户确认后的 USB 预览。禁止写图、输入和通用命令。日志只留事件及允许字段。
# 风险：同机访问、断连和大图；验证令牌过期、USB 路径、像素上限、单帧超时。
# 后续：其他 MaaPiCli 输入提示格式需按版本核对，不向浏览器回传用户自由文本。
import collections
import datetime as dt
import io
import json
import re
import secrets
import socket
import threading
import time
from pathlib import Path

from PIL import Image

events = collections.deque(maxlen=180)
event_lock = threading.Lock()


def event(msg, level="INFO", source="管理页"):
    with event_lock:
        events.append(
            dict(
                time=dt.datetime.now(dt.timezone.utc).isoformat(
                    timespec="milliseconds"
                ),
                level=level,
                source=source,
                message=msg,
            )
        )


def records(path):
    with event_lock:
        data = list(events)
    names = {
        "Logger": "框架日志",
        "MaaFramework.cpp": "框架初始化",
        "OptionMgr.cpp": "选项管理",
        "Parser.cpp": "资源解析",
        "Configurator.cpp": "原生配置",
        "GlobalOptionConfig.cpp": "全局设置",
        "interactor.cpp": "菜单交互",
    }
    if path.is_file() and not path.is_symlink():
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 196608))
            lines = stream.read(196608).decode(errors="replace").splitlines()
        for line in lines[-500:]:
            m = re.match(
                r"^\[([\d:. -]{23})\]\[(DBG|INF|WRN|ERR|TRC|FTL)\]\[Px\d+\]\[Tx\d+\]\[([\w.]+)\](?:\[L(\d+)\])?",
                line,
            )
            if not m or m[3] not in names:
                continue
            level = {"ERR": "ERROR", "FTL": "ERROR", "WRN": "WARN", "INF": "INFO"}.get(
                m[2], "DEBUG"
            )
            if level == "DEBUG" and m[3] not in (
                "Configurator.cpp",
                "interactor.cpp",
                "Logger",
                "Parser.cpp",
            ):
                continue
            label = names[m[3]]
            if m[3] == "Logger":
                if "MAA Process Start" in line:
                    label = "MaaPiCli 进程启动"
                elif "MAA Process Exit" in line:
                    label = "MaaPiCli 进程退出"
                else:
                    continue
            data.append(
                dict(
                    time=m[1].replace(" ", "T") + "+00:00",
                    level=level,
                    source="MaaFramework",
                    message=label + (" · " + m[3] + ":" + m[4] if m[4] else ""),
                )
            )
    return sorted(data, key=lambda d: d["time"], reverse=True)[:400]


def service(conn, stream, name):
    b = name.encode()
    conn.sendall(f"{len(b):04x}".encode() + b)
    if stream.read(4) != b"OKAY":
        raise ValueError("USB 设备未就绪或授权已失效")


def capture(serial):
    if not re.fullmatch("[A-Za-z0-9_.-]{1,128}", serial):
        raise ValueError("只允许本次 USB 设备")
    with socket.create_connection(
        ("127.0.0.1", 5037), timeout=5
    ) as conn, conn.makefile("rb") as stream:
        service(conn, stream, "host-serial:" + serial + ":get-devpath")
        if not re.fullmatch(
            rb"usb:[0-9.\-]+", stream.read(int(stream.read(4), 16)).strip()
        ):
            raise ValueError("只能预览 USB 设备")
    with socket.create_connection(
        ("127.0.0.1", 5037), timeout=7
    ) as conn, conn.makefile("rb") as stream:
        service(conn, stream, "host:transport:" + serial)
        service(conn, stream, "exec:screencap -p")
        raw = stream.read(32 * 1024 * 1024 + 1)
    if len(raw) > 32 * 1024 * 1024 or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("无有效截图，已暂停")
    with Image.open(io.BytesIO(raw), formats=["PNG"]) as im:
        if im.width * im.height > 18000000:
            raise ValueError("画面过大")
        im.thumbnail((1280, 900), Image.Resampling.BILINEAR)
        out = io.BytesIO()
        im.convert("RGB").save(out, format="JPEG", quality=82)
        return out.getvalue()


class Preview:
    def __init__(self):
        self.guard = threading.Lock()
        self.capturing = threading.Lock()
        self.key = ""
        self.owner = ""
        self.deadline = self.last = 0

    def action(self, cmd, req, live):
        now = time.monotonic()
        owner = req.get("owner")
        if not isinstance(owner, str) or not re.fullmatch("[0-9a-f]{32}", owner):
            raise ValueError("会话无效")
        with self.guard:
            if cmd == "/begin":
                if req.get("confirm") is not True:
                    raise ValueError("请先确认屏幕内容")
                if (
                    self.key
                    and self.owner != owner
                    and self.deadline > now
                    and now - self.last < 15
                ):
                    raise ValueError("另一个页面正在预览")
                serial = json.loads(live.read_bytes())["adb"]["address"]
                self.key = secrets.token_hex(24)
                self.owner = owner
                self.deadline = now + 120
                self.last = now - 1
                self.serial = serial
                event("已开启限时预览", "INFO", "USB")
                return {"key": self.key}
            if self.owner != owner or not self.key or req.get("key") != self.key:
                raise ValueError("预览会话无效")
            if cmd == "/end":
                self.key = ""
                event("预览已停止", "INFO", "USB")
                return {"closed": True}
            if now >= self.deadline or now - self.last > 15:
                self.key = ""
                raise ValueError("预览已到期")
            if now - self.last < 0.75 or not self.capturing.acquire(blocking=False):
                raise ValueError("预览请求过快")
            self.last = now
            serial = self.serial
        try:
            if json.loads(live.read_bytes())["adb"]["address"] != serial:
                raise ValueError("目标设备已变化")
            image = capture(serial)
            with self.guard:
                if self.key != req["key"] or time.monotonic() >= self.deadline:
                    raise ValueError("预览已结束")
            return image
        except (OSError, ValueError, KeyError):
            with self.guard:
                if self.key == req["key"]:
                    self.key = ""
            event("截图失败或预览已结束", "WARN", "USB")
            raise ValueError("预览已暂停，请检查 USB 与授权状态") from None
        finally:
            self.capturing.release()


preview = Preview()


def identify_field(pi, page, prior):
    # 只接受 interface.json 已声明且与当前提示匹配的字段，不转发任意 stdin。
    matches = list(
        re.finditer(r'^## Input option "([^"\n]+)" for "[^\n]+" ##', page, re.M)
    )
    heading = matches[-1][1] if matches else (prior or {}).get("heading")
    match = re.search(r"(?:^|\n)([^\n]{1,140}?) \[([^\n]*)\]:\s*$", page)
    if not heading or not match:
        return None
    name = match[1].strip()
    variants = []
    for key, option in pi["option"].items():
        if option.get("type") != "input" or heading not in (key, option.get("label")):
            continue
        for field in option["inputs"]:
            if name not in (field["name"], field.get("label")):
                continue
            typ = (
                "number"
                if field.get("pipeline_type") == "int"
                else (
                    "json" if field["name"] == "native_strategy_overrides" else "text"
                )
            )
            variants.append(
                dict(
                    heading=heading,
                    label=name,
                    kind=typ,
                    default=str(field.get("default", "")),
                    pattern=field.get("verify", ""),
                    help=field.get("description", ""),
                )
            )
    if not variants or any(v != variants[0] for v in variants):
        return None
    return variants[0]


def validate(field, value):
    if (
        not isinstance(value, str)
        or len(value.encode()) > 3072
        or re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", value)
    ):
        raise ValueError("请使用单行文本，最多 3072 字节")
    value = value.strip() or field["default"]
    if field["kind"] == "number" and not re.fullmatch(r"[0-9]{1,10}", value):
        raise ValueError("请输入有效的非负整数")
    if field["pattern"] and not re.fullmatch(field["pattern"], value):
        raise ValueError("输入不符合该选项的范围或格式")
    if field["kind"] == "json":
        try:
            obj = json.loads(value, parse_constant=lambda _: None)
            if not isinstance(obj, dict):
                raise ValueError()
            value = json.dumps(
                obj, ensure_ascii=True, separators=(",", ":"), allow_nan=False
            )
        except (ValueError, RecursionError):
            raise ValueError("需输入有效的 JSON 对象") from None
    if len(value.encode()) > 3072:
        raise ValueError("内容过长")
    return value
