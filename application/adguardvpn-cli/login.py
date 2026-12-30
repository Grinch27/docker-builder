import base64, errno, hmac, json, os, pty, re, select
import signal, subprocess, sys, termios, time
from pathlib import Path

os.umask(0o077)
sys.excepthook = lambda t, v, tb: print("Login worker error: " + t.__name__, file=sys.stderr)
target = Path(sys.argv[1]) / "adguardvpn-cli.conf"
if target.exists():
    raise SystemExit("Account output already exists")

account = json.load(sys.stdin)
user = account["username"].encode()
password = account["password"].encode()
key = base64.b32decode(account["totp"]) if "totp" in account else None

cli = "adguardvpn-cli"
source = Path("/root/.local/share/adguardvpn-cli/adguardvpn-cli.conf")
for setting, value in [("set-mode", "socks"), ("set-telemetry", "off"),
                       ("set-crash-reporting", "off"), ("set-show-hints", "off")]:
    operation = subprocess.run([cli, "config", setting, value], stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=10)
    if operation.returncode or b"cannot encrypt config file" in (operation.stdout + operation.stderr).lower():
        raise SystemExit("Config initialization failed. Check the CLI and network MAC.")

# Initialization can create an unauthenticated config. Compare privately before
# running license, which can itself touch the file. Never log either payload.
def config_bytes():
    return source.read_bytes() if source.is_file() else b""

def check_license(timeout):
    try:
        result = subprocess.run([cli, "license"], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "timeout", False
    except OSError:
        return "unavailable", False
    data = re.sub(rb"\x1b\[[0-9;]*m", b"", (result.stdout + b"\n" + result.stderr).lower())
    identities = re.findall(rb"[^\s<>()\[\],:]+@[a-z0-9.-]+", data)
    return result.returncode, result.returncode == 0 and user.lower() in identities

# Output labels only. An exit code alone cannot distinguish MFA from email.
email_prompt = re.compile(rb"unusual login|sent to (?:your )?(?:e-?mail|inbox)|e-?mail verification|check your e-?mail")
browser_prompt = re.compile(rb"open link in browser|speed up check")
bad_code = re.compile(rb"(?:incorrect|invalid|expired|wrong)\s+(?:(?:mfa|2fa|totp|verification)\s+)?(?:code|otp)")
responses = (
    ("email", email_prompt),
    ("browser", browser_prompt),
    ("code_rejected", bad_code),
    ("code_rejected", re.compile(rb"(?:2fa|mfa|totp|verification) code (?:is )?(?:invalid|incorrect|expired|wrong)|invalid totp")),
    ("rate_limit", re.compile(rb"too many (?:requests|attempts)|rate limit|try again later")),
    ("account", re.compile(rb"account (?:is )?(?:locked|blocked|disabled|suspended)|user (?:is )?not registered|invalid credentials|(?:invalid|incorrect|wrong) (?:username|password)")),
    ("network", re.compile(rb"timed out|timeout|cannot resolve|could not resolve|connection (?:refused|reset|failed)|network (?:error|is unreachable)|tls handshake|certificate verify")),
    ("config", re.compile(rb"cannot (?:encrypt|decrypt) config file")),
    ("login_success", re.compile(rb"successfully logged in|logged in successfully")),
    ("request_failed", re.compile(rb"request failed|unknown error")),
)

def classify(data):
    return next((label for label, pattern in responses if pattern.search(data)),
                "unknown" if data.strip() else "empty")

before_login = config_bytes()
# Keep the tested terminal geometry and never log PTY content.
pid, fd = pty.fork()
if pid == 0:
    try:
        termios.tcsetwinsize(0, (40, 160))
        os.environ["TERM"] = "xterm"
        os.execlp(cli, cli, "login", "--username", user, "--password", password)
    except (OSError, termios.error):
        os._exit(127)

started = time.monotonic()
deadline = started + 90
tail = b""
sent = matched = received = ansi = cursor = echo_off = False
category = "none"
candidate = b""
stable_since = started
status = None
eof = drained_data = False
clean = b""
exit_code = drain_until = stop_at = None
blocked = None
# Only submit on a recognized, stable input prompt. Redraws of the
# same prompt must not restart the timer or prevent a deadline check.
challenge = re.compile(
    rb"^(?:(?:please\s+)?(?:enter|input|provide|type)\s+(?:(?:your|the|a)\s+)?)?"
    rb"(?:(?:mfa|2fa|totp|authenticator(?: app)?|authentication|two[- ]factor|one[- ]time)"
    rb"(?:\s+verification)?\s+|verification\s+)?(?:code|otp)(?:\s+required)?\s*[:?]\s*\Z"
    rb"|^(?:2fa|mfa|totp)\s*:\s*\Z"
    rb"|(?:^|\s)(?:2fa|mfa|totp|authenticator(?: app)?)\s+(?:verification\s+)?code(?:\s+required)?\s*[:?]?\s*\Z"
    rb"|^(?:please\s+)?(?:enter|input|provide|type)\s+(?:(?:your|the)\s+)?(?:verification|authentication)\s+code\Z"
)
print(f"pty_created=yes totp_configured={key is not None}")
try:
    while time.monotonic() < deadline:
        if eof:
            time.sleep(0.05)
        elif select.select([fd], [], [], 0.1)[0]:
            try:
                chunk = os.read(fd, 4096)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                chunk = b""
            eof = not chunk
            if chunk:
                received = True
                tail = (tail + chunk)[-16384:]
                ansi |= b"\x1b" in tail
                cursor |= b"\x1b[6n" in tail
                clean = re.sub(rb"\x1b\[[0-?]*[ -/]*[@-~]", b"", tail).lower()
                drained_data |= pid is None
                if sent:
                    # A terminal echo alone is not a CLI response.
                    clean = clean.removeprefix(payload[:-1]).lstrip(b"\r\n")
                    # No further input. Give an explicit failure a short window
                    # to finish printing and return its own exit status.
                    label = classify(clean)
                    if label in ("email", "browser", "code_rejected") and blocked is None:
                        blocked = label
                        stop_at = time.monotonic() + 1
                else:
                    if email_prompt.search(clean):
                        category = "email"
                        raise SystemExit("Email verification required. No config exported.")
                    if browser_prompt.search(clean):
                        category = "browser"
                        raise SystemExit("Browser authorization required. No config exported.")
                    line = re.split(rb"[\r\n]", clean.strip())[-1].strip()
                    # CLI 1.9.4 can display this prompt before any code is submitted.
                    # A split read may deliver the trailing colon in the next chunk.
                    rejection = bad_code.search(clean)
                    legacy = re.fullmatch(rb"incorrect 2fa code\s*:", line)
                    partial = line == b"incorrect 2fa code"
                    if rejection and not ((legacy or partial) and rejection.start() == len(clean.rstrip()) - len(line)):
                        category = "pre_submit_error"
                        raise SystemExit("Verification error. No further input sent.")
                    current = line if legacy or (not partial and challenge.search(line)) else b""
                    if current != candidate:
                        candidate = current
                        stable_since = time.monotonic()
                    if candidate:
                        if not matched:
                            print("prompt_matched=yes")
                        matched = True
                        category = "mfa" if re.search(rb"mfa|2fa|totp|authenticator|two[- ]factor", line) else "code"
                    else:
                        category = "unknown"

        if pid is not None:
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                pid = None
                exit_code = os.waitstatus_to_exitcode(status)
                print(f"login_exit={exit_code}")
                # The PTY can contain more than one read after the child exits.
                drain_until = time.monotonic() + 1
        if pid is None:
            if eof or time.monotonic() >= drain_until:
                break
            continue
        if stop_at is not None and time.monotonic() >= stop_at:
            raise SystemExit("Verification failed. No further input sent.")
        if eof or sent:
            continue
        try:
            echo_off |= not bool(termios.tcgetattr(fd)[3] & termios.ECHO)
        except termios.error:
            pass  # A closing PTY may stop reporting terminal attributes.
        now = time.monotonic()
        if not candidate or now - started < 3 or now - stable_since < 0.25:
            continue
        if key is None:
            raise SystemExit("Additional verification required for password account. No config exported.")
        # Keep reading the terminal while waiting for a fresh 30-second window.
        timestamp = time.time()
        if timestamp % 30 > 26:
            continue
        digest = hmac.digest(key, (int(timestamp) // 30).to_bytes(8, "big"), "sha1")
        offset = digest[-1] & 15
        number = int.from_bytes(digest[offset:offset + 4], "big") & 0x7fffffff
        payload = f"{number % 1000000:06d}\r".encode()
        if os.write(fd, payload) != len(payload):
            raise SystemExit("Incomplete terminal write. No retry.")
        sent = True
        tail = clean = b""  # Classify only new output after submission.
        print("totp_submitted=yes enter_submitted=yes")
    else:
        stage = "after_submission" if sent else "before_submission" if matched else "before_prompt"
        raise SystemExit(f"Login timed out. timeout_stage={stage}")
    if exit_code != 0 or blocked or not eof:
        raise SystemExit("Login failed or PTY output incomplete. No config exported.")
finally:
    try:
        rows, cols = termios.tcgetwinsize(fd)
    except (OSError, termios.error):
        rows, cols = 0, 0
    print(f"tty_size={cols}x{rows} terminal_output={received} prompt_category={category} prompt_matched={matched} "
          f"totp_submitted={sent} ansi={ansi} cursor_query={cursor} echo_off={echo_off}")
    os.close(fd)
    if pid is not None:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(pid, 0)

    label = blocked or classify(clean)
    print(f"response_stage={'after_submission' if sent else 'before_submission'} "
          f"response_category={label} pty_eof={eof} drained_data={drained_data}")
    after_login = config_bytes()
    print(f"config_before={bool(before_login)} config_after={bool(after_login)} "
          f"config_changed={before_login != after_login}")
    # Diagnostic only on failure. A matching license never overrides a failed login.
    license_exit, verified = check_license(30 if exit_code == 0 and not blocked and eof else 10)
    print(f"license_exit={license_exit} account_match={verified}")

if not verified:
    raise SystemExit("Could not confirm account via license. No config exported.")
print(f"login=PASS totp_configured={key is not None} totp_submitted={sent}")
# Export a separate file before logging out of the disposable CLI profile.
try:
    if not after_login or not config_bytes():
        raise SystemExit("No config generated")
    with target.open("xb") as output:
        output.write(source.read_bytes())
    print("account verified, config exported")
finally:
    try:
        result = subprocess.run([cli, "logout"], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=10)
    except subprocess.TimeoutExpired:
        raise SystemExit("logout timed out") from None
    print(f"logout_exit={result.returncode}")
    if result.returncode:
        raise SystemExit("logout failed")
