# 仅在隔离的临时挂载测试。拒绝真实卷和 USB，模拟配置由 CLI 自行生成。
# 验证图形向导、保存、资源区和冲突。未验证其他版本与手机输入。
import json
from pathlib import Path
import server as s


def check(x):
    if not x:
        raise RuntimeError("test failed")


for p in ["/live", "/opt/maafgo/config"]:
    check(
        any(
            row.split()[1:3] == [p, "tmpfs"]
            for row in Path("/proc/mounts").read_text().splitlines()
        )
    )
check(not Path("/dev/bus/usb").exists() and not s.LIVE.exists())
# Exercise the HTTP transport and the native first-use menu with synthetic device
# discovery only. The MaaPiCli executable, draft generation and file publication
# are real. No ADB server, USB transport or real configuration is attached.
from http.client import HTTPConnection
from threading import Thread
from unittest.mock import patch
from http.server import ThreadingHTTPServer

n = s.native
owner = "a" * 32
rows = [dict(serial="TEST-SERIAL", state="device", usb="usb:1-1"),
        dict(serial="TEST-UNAUTHORIZED", state="unauthorized", usb=""),
        dict(serial="TEST-NONUSB", state="device", usb="")]


def http_checks():
    with ThreadingHTTPServer(("127.0.0.1", 0), s.Handler) as http:
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()
        def request(path, payload=None, session="", origin=s.ORIGIN, expected=200):
            headers = {"Host": s.ORIGIN[7:], "Origin": origin, "X-Panel": s.TOKEN,
                       "X-Session": session, "Content-Type": "application/json"}
            with_connection = HTTPConnection("127.0.0.1", http.server_port, timeout=40)
            try:
                with_connection.request("GET" if payload is None else "POST", path,
                                        None if payload is None else json.dumps(payload), headers)
                response = with_connection.getresponse()
                content = response.read()
                if response.status != expected:
                    raise RuntimeError(f"{path}: HTTP {response.status}, expected {expected}")
                return json.loads(content) if response.getheader("Content-Type", "").startswith("application/json") else content
            finally:
                with_connection.close()
        try:
            check(request("/health")["state"] == "unconfigured")
            check(b"__TOKEN__" not in request("/"))
            request("/status", {"owner": owner}, expected=401)
            request("/pair", {"code": "0" * 32}, expected=401)
            paired = request("/pair", {"code": s.PAIR_CODE})
            check(paired["role"] == "operator")
            session = paired["session"]
            view = request("/pair", {"code": s.VIEW_CODE})
            check(view["role"] == "viewer")
            request("/status", {"owner": owner}, view["session"])
            for path in ("/initialize", "/open", "/save", "/begin", "/frame"):
                request(path, {"owner": owner}, view["session"], expected=403)
            request("/status", {"owner": owner}, session, "http://invalid.example", expected=403)
            request("/status", {"owner": owner}, "stale", expected=401)
            with patch.object(s, "device_rows", return_value=[]):
                check(not request("/status", {"owner": owner}, session)["devices"])
            with patch.object(s, "device_rows", return_value=rows):
                state = request("/status", {"owner": owner}, session)
                check(not state["initialized"] and len(state["devices"]) == 3)
                check("TEST-SERIAL" not in str(state) and sum(d["selectable"] for d in state["devices"]) == 1)
                request("/initialize", {"owner": owner, "device": s.device_key("TEST-UNAUTHORIZED")}, session, expected=409)
                request("/begin", {"owner": owner, "confirm": True}, session, expected=409)
                # Both resource choices must be explicit. Discard JP, save CN.
                for region_index, expected_region, save in [("2", "JP", False), ("1", "CN", True)]:
                    screen = request("/initialize", {"owner": owner, "device": s.device_key("TEST-SERIAL")}, session)
                    check(screen["title"] == "切换资源区" and not s.LIVE.exists())
                    def next_choice(value):
                        nonlocal screen
                        screen = request("/next", {"owner": owner, "revision": screen["revision"], "value": value}, session)
                    next_choice(region_index)
                    next_choice("1")  # explicit native regional package option
                    check(screen["task_selection"])
                    screenshot = next(row for row in screen["choices"] if row["label"].endswith("截图"))
                    next_choice(str(screenshot["id"]))
                    check(screen["home"] and screen["draft"]["region"] == expected_region)
                    check(screen["draft"]["queue"] == ["截图"] and not s.LIVE.exists())
                    request("/next", {"owner": owner, "revision": screen["revision"], "value": "6"}, session, expected=409)
                    if save:
                        request("/save", {"owner": owner, "revision": screen["revision"]}, session, expected=409)
                        check(request("/save", {"owner": owner, "revision": screen["revision"], "confirm": True}, session)["saved"])
                    else:
                        request("/close", {"owner": owner}, session)
                        check(not s.LIVE.exists())
            check(request("/health")["state"] == "configured")
            # First-use compare-and-create must not overwrite an existing file.
            original = s.LIVE.read_bytes()
            try:
                s.publish(None, original)
            except ValueError:
                pass
            else:
                raise RuntimeError("first-use overwrite not rejected")
            check(s.LIVE.read_bytes() == original)
            print("HTTP pairing, initial CN/JP draft, no-clobber and no-input checks pass")
        finally:
            n.close()
            http.shutdown()
            thread.join(timeout=5)


http_checks()

def step(v, **kwargs):
    cmd = v if v in ("open", "close", "save", "back") else "next"
    x = n.interact(cmd, dict(owner="a" * 32, revision=n.revision, value=v, **kwargs))
    print(
        v,
        x.get("title"),
        len(x.get("choices", [])),
        x.get("dirty"),
        x.get("draft", {}).get("queue"),
        x.get("draft", {}).get("warning"),
    )
    return x


before = s.LIVE.read_bytes()
check(len(s.status()["tasks"]) == 29)
check(step("open")["home"])
for t in ("1", "6", "06", "6 8", "6\n", "save"):
    try:
        step(t)
    except ValueError:
        continue
    raise RuntimeError("should be blocked")
check(len(step("3")["choices"]) == 29)
check(len(step("1")["choices"]) == 9)
check(step("1")["draft"]["parameters"][1] == ["包名 · B服"])
check(s.LIVE.read_bytes() == before)
step("close")
check(s.LIVE.read_bytes() == before)
step("open")
step("3")
check(step("3")["draft"]["queue"] == ["截图", "种树"])
step("3")
check(step("back")["draft"]["queue"] == ["截图", "种树"])
step("4")
step("2")
check(step("1")["draft"]["queue"] == ["种树", "截图"])
step("5")
check(step("2")["draft"]["queue"] == ["种树"])
check(step("save", confirm=True)["saved"])
check(step("open")["draft"]["queue"] == ["种树"])
step("3")
step("6")
s.LIVE.write_bytes(before)
try:
    step("save", confirm=True)
except ValueError:
    pass
else:
    raise RuntimeError("expected conflict")
step("close")
check(s.LIVE.read_bytes() == before)
step("open")
step("2")
result = step("2")
if result["home"]:
    check(result["draft"]["warning"])
step("close")
step("open")
step("7")
step("close")
print("isolated tests pass")
# 新增验证在 USB 隔离环境运行，绝不提交游戏任务。
from features import validate, identify_field, preview

step("open")
step("3")
fld = step("10")
print("field", fld["field"])
check(fld["field"]["kind"] == "number")
for val in ["0", "1000", "1\n6"]:
    try:
        step(val)
    except ValueError:
        continue
    raise AssertionError("invalid number")
a = step("12")
check(bool(a["choices"]) or a["field"])
step("back")
step("3")
text = step("26")
check(text["field"]["kind"] == "text")
x = step("example.json")
check("example.json" not in str(x) and x["switch"])
check(step("N")["switch"])
step("close")
check(s.LIVE.read_bytes() == before)
print("fields ok")
from features import records
import tempfile

field = identify_field(
    s.PI,
    '## Input option "补牌策略微调（可选）" for "任务" ##\n补牌策略 JSON [{}]: ',
    None,
)
check(field["kind"] == "json" and validate(field, '{"value": 2}') == '{"value":2}')
try:
    validate(field, "[1,2]")
except ValueError:
    pass
else:
    raise AssertionError("object required")
with tempfile.TemporaryDirectory() as tmp:
    p = Path(tmp) / "check.log"
    p.write_text(
        "[2026-01-01 12:00:00.100][ERR][Px1][Tx2][Parser.cpp][L19] PRIVATE-TEST"
    )
    r = records(p)
    check("PRIVATE-TEST" not in str(r) and "Parser.cpp" in str(r))
try:
    preview.action("/frame", dict(owner="a" * 32, key="invalid"), s.LIVE)
except ValueError:
    pass
else:
    raise AssertionError("missing preview consent")
print("new controls and log filtering pass")
