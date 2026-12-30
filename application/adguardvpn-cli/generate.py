import base64, fcntl, json, os, re, shutil, stat, subprocess, sys, tempfile
from pathlib import Path

os.umask(0o077)
root = Path("/out")
published = root / "adguard"
def stop(reason):
    raise SystemExit(reason)

def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        stop("Duplicate alias or field")
    return obj

def generate():
    lock = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if os.path.lexists(published):
        stop("Account volume already initialized. Refusing to overwrite.")
    try:
        accounts = json.load(sys.stdin, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        stop("Invalid accounts JSON")
    if not isinstance(accounts, dict) or not accounts:
        stop("Expected a non-empty account object")
    active = next(iter(accounts))
    for alias, account in accounts.items():
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,47}", alias):
            raise SystemExit("Invalid account alias")
        if not isinstance(account, dict) or set(account) not in (
                {"username", "password"}, {"username", "password", "totp"}):
            raise SystemExit(f"Invalid fields for {alias}")
        if any(not isinstance(v, str) or not v.strip() or "\0" in v for v in account.values()):
            raise SystemExit(f"Empty or invalid field for {alias}")
        if "totp" in account:
            seed = "".join(account["totp"].split()).upper()
            try:
                if not re.fullmatch(r"[A-Z2-7]+=*", seed):
                    raise ValueError
                if "=" not in seed:
                    seed += "=" * (-len(seed) % 8)
                if base64.b32encode(base64.b32decode(seed)).decode() != seed:
                    raise ValueError
            except ValueError:
                raise SystemExit(f"Invalid TOTP seed for {alias}") from None
            account["totp"] = seed

    stage = Path(tempfile.mkdtemp(prefix=".accounts-", dir=root))
    profile = Path("/root/.local/share/adguardvpn-cli")
    try:
        for alias, account in accounts.items():
            dest = stage / alias
            dest.mkdir(mode=0o700)
            print(f"Generating account {alias}")
            # A fresh CLI profile and Python process per account. No credentials in argv of the worker.
            if profile.exists():
                shutil.rmtree(profile)
            try:
                result = subprocess.run(
                    [sys.executable, "-I", "-u", "/opt/adguard-setup/login.py", str(dest)],
                    input=json.dumps(account).encode(), timeout=180)
            except subprocess.TimeoutExpired:
                stop("Account login timed out. No batch published.")
            if result.returncode:
                stop(f"Account {alias} failed. No batch published.")
            check = (dest / "adguardvpn-cli.conf").lstat()
            if (not stat.S_ISREG(check.st_mode) or check.st_uid != 0 or not check.st_size
                    or stat.S_IMODE(check.st_mode) != 0o600 or stat.S_IMODE(dest.stat().st_mode) != 0o700):
                stop("Unexpected output permissions")
        (stage / "_active").mkdir(mode=0o700)
        os.link(stage / active / "adguardvpn-cli.conf", stage / "_active" / "adguardvpn-cli.conf")
        if os.path.lexists(published):
            stop("Output directory appeared. Refusing to overwrite.")
        stage.rename(published)
        print(f"Generated {len(accounts)} account(s), default={active}")
    finally:
        if stage.exists():
            shutil.rmtree(stage)

try:
    generate()
except Exception as exc:
    stop("Generator error: " + type(exc).__name__)
