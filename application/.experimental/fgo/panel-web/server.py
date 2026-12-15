#!/usr/bin/env python3
# R4 本地管理，仅通过 MaaPiCli 在临时目录生成配置。实际保存必须由用户确认。
# 待验：真实镜像首启、其他菜单版本及跨地区迁移。风险：共享原配置，禁止并发编辑。
# 验证：拒绝执行、临时卷隔离、过期修订、资源一致性及本机访问。后续按版本适配。
from features import event, records, preview, identify_field, validate
import fcntl
import hmac
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import select
import signal
import stat
import socket
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parent
PORT = 18766
ORIGIN = f"http://127.0.0.1:{PORT}"
TOKEN = secrets.token_hex(24)  # Origin/CSRF token, not an identity credential.
PAIR_CODE = secrets.token_hex(16)
VIEW_CODE = secrets.token_hex(16)
SESSION = secrets.token_hex(32)
VIEW_SESSION = secrets.token_hex(32)
DEVICE_KEY = secrets.token_bytes(32)
PAIR_PATH = Path("/tmp/panel-pairing-code")
VIEW_PATH = Path("/tmp/panel-view-code")
LOCK = threading.Lock()
APP = Path("/opt/maafgo")
LIVE = Path("/live/maa_pi_config.json")
DRAFT = APP / "config" / LIVE.name
PI = json.loads((APP / "interface.json").read_text())
LANG = json.loads((APP / "i18n/zh_cn.json").read_text())
FW = (APP / "maafw-version.txt").read_text().strip()
HOME = [
    "Switch controller",
    "Switch resource",
    "Add task",
    "Move task",
    "Delete task",
    "Run tasks",
    "Apply preset",
    "Exit",
]
LABELS = [
    "切换控制器",
    "切换资源区",
    "添加任务",
    "调整顺序",
    "移除任务",
    "运行任务",
    "应用预设",
    "退出菜单",
]
TITLES = {
    "Select resource": "切换资源区",
    "Add task": "选择任务",
    "Move task": "调整顺序",
    "Delete task": "移除任务",
    "Apply preset": "选择预设",
}
PROMPT = re.compile(
    r"(Please input multiple|Please input|From|To) \[(\d+)-(\d+)\]:\s*$"
)
ROWS = re.compile(r"^\t(\d+)\. ([^\n]+)", re.M)


def local_peers():
    allowed = {"127.0.0.1"}
    for line in Path("/proc/net/route").read_text().splitlines()[1:]:
        row = line.split()
        if row[1] == "00000000":
            allowed.add(socket.inet_ntoa(bytes.fromhex(row[2])[::-1]))
    return allowed


def tasks(config):
    result = []
    for t in PI["task"]:
        if t.get("resource") and config["resource"] not in t["resource"]:
            continue
        if t.get("controller") and config["controller"]["name"] not in t["controller"]:
            continue
        desc = re.split(r"<img|\[启动编队|\[打开已启动", t.get("description", ""))[
            0
        ].strip()
        label = re.sub(r"^[^a-zA-Z0-9\u4e00-\u9fff]+", "", t.get("label", t["name"]))
        result.append(
            dict(
                name=t["name"],
                label=label,
                group=(t.get("group") or ["其他"])[0],
                desc=desc,
                options=t.get("option", []),
            )
        )
    return result


def public_options(task):
    labels = []
    for choice in task.get("option", []):
        key = choice.get("name")
        desc = PI["option"].get(key)
        if not desc:
            continue
        names = {v["name"] for v in desc.get("cases", [])}
        values = choice.get("values") or [choice.get("value")]
        selected = [v for v in values if isinstance(v, str) and v in names]
        for field in desc.get("inputs", []):
            if field.get("pipeline_type") == "int":
                n = str(choice.get("inputs", {}).get(field["name"], ""))
                if re.fullmatch(r"[0-9]{1,10}", n):
                    selected.append(n)
        labels.append(key + " · " + ("、".join(selected) if selected else "已配置"))
    return labels


def summary(c):
    r = next((r for r in PI["resource"] if r["name"] == c["resource"]), None)
    if not r:
        raise ValueError("资源定义不存在")
    region = r["path"][-1].split("/")[-1]
    valid = any(
        o.get("value") == region and o.get("name") in r["option"]
        for o in c["resource_option"]
    )
    items = [t["name"] for t in c["task"]]
    compatible = set(items).issubset({t["name"] for t in tasks(c)})
    warn = (
        ""
        if valid and compatible
        else "资源包选项或任务与当前地区不匹配，不能保存。请恢复匹配的资源或退出草稿。"
    )
    return dict(
        region=region.upper(),
        resource=c["resource"],
        queue=items,
        parameters=[public_options(t) for t in c["task"]],
        warning=warn,
    )


def empty_summary():
    return dict(region="未配置", resource="未配置", queue=[], parameters=[], warning="")


def adb_query(command):
    # Only use the existing ADB server; never start another daemon.
    with socket.create_connection(("127.0.0.1", 5037), timeout=3) as conn:
        message = command.encode()
        conn.sendall(f"{len(message):04x}".encode() + message)
        with conn.makefile("rb") as stream:
            if stream.read(4) != b"OKAY":
                raise ValueError("ADB 查询失败")
            return stream.read(int(stream.read(4), 16)).decode(errors="replace")


def device_rows():
    result = []
    for line in adb_query("host:devices-l").splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", parts[0]):
            if "no permissions" in line:
                result.append(dict(serial="", state="no permissions", usb=""))
            continue
        serial, state = parts[:2]
        if state == "no" and len(parts) > 2 and parts[2] == "permissions":
            state = "no permissions"
        usb = ""
        if state == "device":
            try:
                path = adb_query("host-serial:" + serial + ":get-devpath").strip()
                if re.fullmatch(r"usb:[0-9.\-]+", path):
                    usb = path
            except (OSError, ValueError):
                pass
        result.append(dict(serial=serial, state=state, usb=usb))
    return result


def device_key(serial):
    return hmac.new(DEVICE_KEY, serial.encode(), hashlib.sha256).hexdigest()


def selected_device(key):
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
        raise ValueError("请选择已授权的 USB 设备")
    for row in device_rows():
        if hmac.compare_digest(device_key(row["serial"]), key) and row["state"] == "device" and row["usb"]:
            return row["serial"]
    raise ValueError("设备已断开、未授权或非 USB，请刷新")


def status():
    if LIVE.is_symlink():
        raise ValueError("配置路径异常")
    try:
        rows = device_rows()
        available = True
    except (OSError, ValueError):
        rows, available = [], False
    devices = [dict(id=device_key(row["serial"]), label="设备 …" + row["serial"][-4:] if row["serial"] else "设备权限不足",
                    state=row["state"], usb=row["usb"], selectable=row["state"] == "device" and bool(row["usb"]))
               for row in rows]
    if not LIVE.exists():
        return dict(**empty_summary(), initialized=False, devices=devices,
                    version=PI["version"], fw=FW, state="unconfigured" if available else "unavailable",
                    usb="", size="", controller="尚未选择设备", adb="/usr/bin/adb", tasks=[])
    if not LIVE.is_file():
        raise ValueError("配置文件类型异常")
    c = json.loads(LIVE.read_bytes())
    serial = c["adb"]["address"]
    row = next((r for r in rows if r["serial"] == serial), {})
    state = row.get("state", "disconnected") if available else "unavailable"
    usb, size = row.get("usb", ""), ""
    if state == "device" and usb:
        try:
            with socket.create_connection(("127.0.0.1", 5037), timeout=3) as conn, conn.makefile("rb") as stream:
                for cmd in ("host:transport:" + serial, "shell:wm size"):
                    msg = cmd.encode()
                    conn.sendall(f"{len(msg):04x}".encode() + msg)
                    if stream.read(4) != b"OKAY":
                        break
                else:
                    dims = re.findall(r"\d+x\d+", stream.read(1024).decode(errors="ignore"))
                    size = dims[-1] if dims else ""
        except (OSError, ValueError):
            state, usb = "unavailable", ""
    return dict(**summary(c), initialized=True, devices=devices, version=PI["version"],
                fw=FW, state=state, usb=usb, size=size, controller=c["controller"]["name"],
                adb=c["adb"]["adb_path"], tasks=tasks(c))


def health():
    if not (APP / "MaaPiCli").is_file() or any(
        not (APP / path).is_dir() for resource in PI["resource"] for path in resource["path"]
    ):
        raise ValueError("运行资源缺失")
    if LIVE.is_symlink():
        raise ValueError("配置路径异常")
    if not LIVE.exists():
        return {"state": "unconfigured"}
    if not LIVE.is_file():
        raise ValueError("配置文件类型异常")
    config = json.loads(LIVE.read_bytes())
    if summary(config)["warning"] or not config["adb"]["address"]:
        raise ValueError("配置未就绪")
    return {"state": "configured"}


def publish(before, after):
    if LIVE.is_symlink() or DRAFT.is_symlink():
        raise ValueError("配置路径异常")
    new = json.loads(after)
    if summary(new)["warning"]:
        raise ValueError("资源配置不一致")
    if before is not None:
        old = json.loads(before)
        allowed = {"task", "resource", "resource_option", "pretask", "global_option",
                   "last_welcome", "last_resolved_welcome"}
        if any(old.get(k) != new.get(k) for k in (old.keys() | new.keys()) - allowed):
            raise ValueError("检测到控制器或其他非预期字段发生变化，未保存")
    lock_fd = os.open(LIVE.parent / ".maa_pi_config.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, "rb+") as lock:
        if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
            raise ValueError("配置锁文件类型异常")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("原生配置正在使用，请稍后重试") from None
        def unchanged():
            return not LIVE.is_symlink() and (not LIVE.exists() if before is None else LIVE.is_file() and LIVE.read_bytes() == before)
        if not unchanged():
            raise ValueError("正式配置已更新，请关闭草稿后重新打开")
        with tempfile.NamedTemporaryFile(dir=LIVE.parent, delete=False) as file:
            try:
                file.write(after)
                file.flush()
                os.fsync(file.fileno())
                if not unchanged():
                    raise ValueError("配置已变化，未覆盖")
                if before is None:
                    # Atomic no-clobber for first use, even if another writer ignores the lock.
                    os.link(file.name, LIVE)
                else:
                    os.replace(file.name, LIVE)
            finally:
                Path(file.name).unlink(missing_ok=True)


class Native:
    proc = None
    revision = ""
    owner = ""
    timer = None
    before = None
    screen = None
    completed = None
    target = None
    selected_task = False
    initial_setup = False

    def close(self):
        if self.timer:
            self.timer.cancel()
        proc, self.proc = self.proc, None
        self.revision = self.owner = ""
        self.before = self.screen = self.completed = None
        self.target = None
        self.selected_task = self.initial_setup = False
        if proc:
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            finally:
                proc.stdout.close()
        DRAFT.unlink(missing_ok=True)

    def expire(self, revision):
        with LOCK:
            if revision == self.revision:
                self.close()

    def interact(self, cmd, req):
        owner = req.get("owner", "")
        if not isinstance(owner, str) or not re.fullmatch("[a-f0-9]{32}", owner):
            raise ValueError("请刷新页面")
        if self.proc and self.proc.poll() is not None:
            self.close()
        if self.proc and owner != self.owner:
            raise ValueError("其他页面正在编辑，空闲 10 分钟后自动释放")
        if cmd == "close":
            self.close()
            return {"closed": True}
        if cmd == "back":
            if (
                not self.proc
                or req.get("revision") != self.revision
                or self.screen["home"]
            ):
                raise ValueError("菜单已过期")
            if self.completed is None:
                raise ValueError("首次配置尚未完成，请关闭后重试")
            before, previous, target, initial_setup, selected_task = (
                self.before, self.completed, self.target, self.initial_setup, self.selected_task)
            self.close()
            self.before, self.target = before, target
            self.initial_setup, self.selected_task = initial_setup, selected_task
            DRAFT.write_bytes(previous)
        if cmd in ("open", "back", "initialize"):
            if self.proc:
                return self.screen
            if LIVE.is_symlink() or DRAFT.is_symlink():
                raise ValueError("原生配置路径异常")
            if cmd == "open":
                if not LIVE.is_file():
                    raise ValueError("请先完成首次配置")
                self.before = LIVE.read_bytes()
                DRAFT.write_bytes(self.before)
            elif cmd == "initialize":
                if LIVE.exists():
                    raise ValueError("已有配置，请刷新后编辑")
                if len(PI["controller"]) != 1 or PI["controller"][0].get("type") != "Adb":
                    raise ValueError("控制器定义变化，禁止自动初始化")
                self.target = selected_device(req.get("device"))
                self.initial_setup = True
                self.selected_task = False
                DRAFT.unlink(missing_ok=True)
            self.owner = owner
            self.proc = subprocess.Popen(
                [str(APP / "MaaPiCli")],
                cwd=APP,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
            )
        else:
            if not self.proc or req.get("revision") != self.revision:
                raise ValueError("菜单已过期，请关闭并重新打开")
            if cmd == "save":
                if (
                    not self.screen["home"]
                    or req.get("confirm") is not True
                    or not self.screen["dirty"]
                ):
                    raise ValueError("仅能确认完整的配置草稿")
                if self.completed != DRAFT.read_bytes():
                    raise ValueError("草稿已发生变化，请重新打开")
                if self.initial_setup:
                    config = json.loads(self.completed)
                    if (not self.selected_task or not config["task"]
                            or config["adb"]["address"] != self.target
                            or config["adb"]["adb_path"] != "/usr/bin/adb"
                            or config["controller"]["name"] != PI["controller"][0]["name"]
                            or selected_device(device_key(self.target)) != self.target):
                        raise ValueError("首次配置不完整或 USB 已变化")
                publish(self.before, self.completed)
                self.close()
                return {"closed": True, "saved": True}
            value = req.get("value")
            if self.screen.get("switch") and not self.screen["home"]:
                if value not in ("Y", "N"):
                    raise ValueError("请选择开关")
            elif self.screen.get("field") and not self.screen["home"]:
                value = validate(self.screen["field"], value)
            else:
                if not isinstance(value, str) or not re.fullmatch(
                    r"[1-9][0-9]{0,3}(?: [1-9][0-9]{0,3}){0,39}", value
                ):
                    raise ValueError("请从当前菜单选择")
                ids = value.split()
                allowed = {
                    str(row["id"])
                    for row in self.screen["choices"]
                    if not row.get("disabled")
                }
                if (
                    (len(ids) > 1 and not self.screen["multiple"])
                    or not set(ids) <= allowed
                    or len(set(ids)) != len(ids)
                ):
                    raise ValueError("此选项不可用")
                if self.screen["home"] and value not in ("2", "3", "4", "5", "7", "8"):
                    raise ValueError("不允许更改设备或执行任务")
            if self.screen.get("task_selection"):
                self.selected_task = True
            self.proc.stdin.write((value + "\n").encode("utf-8"))
        try:
            if cmd == "initialize":
                self.bootstrap_usb()
            return self.read_screen(cmd in ("open", "back"))
        except Exception:
            self.close()
            raise

    def read_prompt(self):
        raw = bytearray()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline and len(raw) < 400000:
            if not select.select([self.proc.stdout], [], [], 0.2)[0]:
                continue
            part = os.read(self.proc.stdout.fileno(), 32768)
            if not part:
                self.close()
                return None
            raw.extend(part)
            if re.search(
                rb"(?:Please input|From|To|Input Y/N)[^\n]{0,180}:\s*$|\]:\s*$",
                raw[-320:],
            ):
                break
        else:
            raise ValueError("未识别当前提示，已关闭草稿。复杂输入请使用本地 CLI")
        page = re.sub(
            r"\x1b\[[0-9;]*[a-zA-Z]", "", raw.decode(errors="replace")
        ).replace("\r", "")
        return page

    def bootstrap_usb(self):
        # Fixed native prompts verified against MaaPiCli v5.14.3. No auto detect,
        # no raw user input, no device operation. Fail closed on menu drift.
        page = self.read_prompt()
        if (not page or "### Select ADB ###" not in page or ROWS.findall(page)[-2:] !=
                [("1", "Auto detect"), ("2", "Manual input")] or not PROMPT.search(page)):
            raise ValueError("首次 ADB 菜单变化，已停止")
        self.proc.stdin.write(b"2\n")
        if not (self.read_prompt() or "").rstrip().endswith("Please input ADB path:"):
            raise ValueError("ADB 路径提示变化")
        self.proc.stdin.write(b"/usr/bin/adb\n")
        if not (self.read_prompt() or "").rstrip().endswith("Please input ADB address:"):
            raise ValueError("ADB 地址提示变化")
        self.proc.stdin.write((self.target + "\n").encode())

    def read_screen(self, initial):
        page = self.read_prompt()
        if page is None:
            return {"closed": True}
        home = "### Select action ###" in page
        if initial and not home:
            raise ValueError("无法读取配置，请检查当前 MaaPiCli 版本")
        choices = []
        task_selection = False
        match = PROMPT.search(page)
        multiple = False
        field = None
        switch = False
        if home:
            page = page[page.rindex("### Select action ###") :]
            if (
                ROWS.findall(page) != [(str(i), v) for i, v in enumerate(HOME, 1)]
                or not match
            ):
                raise ValueError("主菜单版本变化，已停止")
            choices = [
                dict(id=i, label=name, disabled=i in (1, 6))
                for i, name in enumerate(LABELS, 1)
            ]
            title = "原生配置"
        elif "## Switch option " in page and re.search(
            r"Input Y/N \(default [YN]\):\s*$", page
        ):
            options = re.findall(r"^\t([YN])\. ([^\n]+)", page, re.M)
            matches = re.findall(r'^## Switch option "([^"\n]+)" for ', page, re.M)
            if [k for k, v in options] != ["Y", "N"] or not matches:
                raise ValueError("开关选项无效")
            title = matches[-1]
            switch = True
            choices = [
                dict(
                    id=k,
                    label=v + ("（默认）" if "(default " + k + ")" in page else ""),
                )
                for k, v in options
            ]
        elif match and "Run tasks" not in page and "Current configuration" not in page:
            multiple = match[1] == "Please input multiple"
            headings = re.findall(r"^##+ (.*?) ##+", page, re.M)
            heading = headings[-1] if headings else ""
            task_selection = heading == "Add task"
            if heading in ("Select ADB", "Select controller", "Select Device"):
                raise ValueError("不允许通过任务菜单改变设备")
            title = TITLES.get(
                heading,
                heading.replace("Select option ", "选择 ").replace(" for ", " · ")
                or "选择选项",
            )
            if match[1] == "To":
                title = "移到第几项"
            if match[1] == "From":
                title = "选择要移动的任务"
            for idx, label in ROWS.findall(page):
                name = label.strip()
                choices.append(
                    dict(
                        id=int(idx),
                        label=LANG.get(name, name).replace("(default)", "（默认）"),
                    )
                )
            if [row["id"] for row in choices] != list(
                range(int(match[2]), int(match[3]) + 1)
            ):
                if match[1] == "To" and int(match[3]) <= 1000:
                    choices = [
                        dict(id=i, label=f"第 {i} 项")
                        for i in range(int(match[2]), int(match[3]) + 1)
                    ]
                else:
                    choices = []
        else:
            field = identify_field(PI, page, (self.screen or {}).get("field"))
            title = field["heading"] if field else "该步骤需要本地 CLI 输入"
        if home:
            self.completed = DRAFT.read_bytes()
            if self.initial_setup and not self.selected_task:
                raise ValueError("未明确选择初始任务，已停止")
        draft = self.completed
        self.revision = secrets.token_hex(12)
        self.screen = dict(
            home=home,
            title=title,
            choices=choices,
            multiple=multiple,
            field=field,
            switch=switch,
            revision=self.revision,
            dirty=draft is not None and draft != self.before,
            task_selection=task_selection,
            can_back=draft is not None,
            base=summary(json.loads(self.before)) if self.before is not None else empty_summary(),
            draft=summary(json.loads(draft)) if draft is not None else empty_summary(),
        )
        if self.timer:
            self.timer.cancel()
        self.timer = threading.Timer(600, self.expire, args=(self.revision,))
        self.timer.daemon = True
        self.timer.start()
        return self.screen


native = Native()


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    def log_message(self, *args):
        pass

    def reply(self, code, data, mime="application/json; charset=utf-8"):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'none'",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if (
            self.client_address[0] not in local_peers()
            or self.headers.get("Host") != ORIGIN[7:]
        ):
            return self.reply(403, {})
        if self.path == "/health":
            try:
                return self.reply(200, health())
            except (OSError, ValueError, KeyError, TypeError):
                return self.reply(503, {"state": "configuration_error"})
        files = {
            "/icon.svg": ("icon.svg", "image/svg+xml"),
            "/": ("index.html", "text/html"),
            "/app.js": ("app.js", "text/javascript"),
            "/style.css": ("style.css", "text/css"),
        }
        if self.path not in files:
            return self.reply(404, {})
        name, mime = files[self.path]
        self.reply(
            200,
            (ROOT / name).read_bytes().replace(b"__TOKEN__", TOKEN.encode()),
            mime + "; charset=utf-8",
        )

    def do_POST(self):
        if (
            self.client_address[0] not in local_peers()
            or self.headers.get("Host") != ORIGIN[7:]
            or self.headers.get("Origin") != ORIGIN
            or self.headers.get("X-Panel") != TOKEN
            or self.headers.get("Content-Type") != "application/json"
        ):
            return self.reply(403, {})
        if self.path not in (
            "/pair",
            "/status",
            "/initialize",
            "/open",
            "/next",
            "/close",
            "/save",
            "/back",
            "/begin",
            "/frame",
            "/end",
            "/logs",
        ):
            return self.reply(404, {})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 1 <= n <= 16000:
                return self.reply(400, {})
            req = json.loads(self.rfile.read(n))
            if not isinstance(req, dict):
                return self.reply(400, {})
            if self.path == "/pair":
                code = req.get("code")
                if isinstance(code, str) and re.fullmatch(r"[0-9a-f]{32}", code):
                    if hmac.compare_digest(code, PAIR_CODE):
                        return self.reply(200, {"session": SESSION, "role": "operator"})
                    if hmac.compare_digest(code, VIEW_CODE):
                        return self.reply(200, {"session": VIEW_SESSION, "role": "viewer"})
                return self.reply(401, {"error": "配对码无效"})
            supplied = self.headers.get("X-Session", "").encode()
            if not hmac.compare_digest(supplied, SESSION.encode()):
                if not hmac.compare_digest(supplied, VIEW_SESSION.encode()):
                    return self.reply(401, {"error": "请先完成本机配对"})
                if self.path not in ("/status", "/logs"):
                    return self.reply(403, {"error": "只读会话不允许编辑或截图"})
            if self.path in ("/begin", "/end", "/frame"):
                if self.path == "/begin":
                    if LIVE.is_symlink() or not LIVE.is_file():
                        raise ValueError("请先完成首次配置")
                    serial = json.loads(LIVE.read_bytes())["adb"]["address"]
                    if selected_device(device_key(serial)) != serial:
                        raise ValueError("USB 设备不可用")
                data = preview.action(self.path, req, LIVE)
                if self.path == "/frame":
                    return self.reply(200, data, "image/jpeg")
            elif self.path == "/logs":
                data = {"records": records(APP / "debug/maafw.log")}
            elif self.path == "/status":
                data = status()
                event(
                    "已读取 USB 和配置状态" if data["usb"] else "未发现已授权 USB 设备",
                    "INFO" if data["usb"] else "WARN",
                    "USB",
                )
            else:
                with LOCK:
                    data = native.interact(self.path[1:], req)
                    event(
                        {
                            "/initialize": "打开首次配置草稿",
                            "/open": "打开配置草稿",
                            "/close": "关闭草稿",
                            "/save": "配置已确认保存",
                            "/back": "返回原生菜单",
                            "/next": "原生选项已处理",
                        }[self.path]
                    )
        except (
            subprocess.SubprocessError,
            OSError,
            KeyError,
            IndexError,
            TypeError,
            json.JSONDecodeError,
        ):
            event("无法读取原生服务或配置", "ERROR")
            return self.reply(
                503, {"error": "容器或原生服务不可用，请检查运行状态后刷新"}
            )
        except ValueError as exc:
            event("请求未通过校验", "WARN")
            return self.reply(409, {"error": str(exc)[:120]})
        except (UnicodeError, RecursionError):
            return self.reply(400, {"error": "输入格式错误"})
        self.reply(200, data)


if __name__ == "__main__":
    os.umask(0o077)
    event("本机管理页已启动")
    if (
        DRAFT.parent.samefile(LIVE.parent)
        or not any(
            line.split()[1:3] == [str(DRAFT.parent), "tmpfs"]
            for line in Path("/proc/mounts").read_text().splitlines()
        )
        or not any(
            line.split()[1] == str(LIVE.parent)
            for line in Path("/proc/mounts").read_text().splitlines()
        )
    ):
        raise SystemExit("需要独立的草稿挂载与配置卷")
    # Secret is generated at runtime; only local container operators can read it.
    # No code, session or serial is written to stdout or browser URLs.
    DRAFT.unlink(missing_ok=True)
    for path, code in ((PAIR_PATH, PAIR_CODE), (VIEW_PATH, VIEW_CODE)):
        path.unlink(missing_ok=True)
        with path.open("x", encoding="ascii") as file:
            file.write(code + "\n")
    signal.signal(signal.SIGTERM, lambda *_: exit(0))
    with ThreadingHTTPServer(("0.0.0.0", PORT), Handler) as server:
        try:
            server.serve_forever()
        finally:
            native.close()
