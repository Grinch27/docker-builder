# R7-C candidate: public synthetic fixture only; Windows execution not yet verified.
# Pending: actual runner console allocation, cooked input, Win7 and timeout behavior.
# No real passwords, ECID data, network, production changes or clock changes.
# A failed/timed-out test retains its own temporary directory for diagnosis.
"""Test R7 using a dedicated Win32 console, never a redirected stdin pipe."""
import argparse
import ctypes as C
from ctypes import wintypes as W
from pathlib import Path
import os
import struct
import subprocess
import sys
import tempfile
import time


ARGS = ['two words', 'quote"inside', 'trail\\', '', '\u4e2d\u6587']
CASES = [('password-a', 'valid', '1234', 37),
         ('password-b', 'valid', '5678', 37),
         ('wrong-password', 'valid', '9999', 1),
         ('expired', 'expired', None, 1),
         ('future', 'future', None, 1),
         ('ciphertext', 'ciphertext', '1234', 1),
         ('time-metadata', 'metadata', '1234', 1)]


class KeyEvent(C.Structure):
    _fields_ = [('down', W.BOOL), ('repeat', W.WORD), ('vk', W.WORD),
                ('scan', W.WORD), ('char', W.WCHAR), ('state', W.DWORD)]


class InputRecord(C.Structure):
    # KEY_EVENT_RECORD is the largest member of the Win32 INPUT_RECORD union.
    _fields_ = [('kind', W.WORD), ('key', KeyEvent)]


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def windows_console():
    k = C.WinDLL('kernel32', use_last_error=True)
    k.GetStdHandle.argtypes = [W.DWORD]
    k.GetStdHandle.restype = W.HANDLE
    k.GetConsoleMode.argtypes = [W.HANDLE, C.POINTER(W.DWORD)]
    k.GetConsoleMode.restype = W.BOOL
    k.FlushConsoleInputBuffer.argtypes = [W.HANDLE]
    k.FlushConsoleInputBuffer.restype = W.BOOL
    k.WriteConsoleInputW.argtypes = [W.HANDLE, C.POINTER(InputRecord), W.DWORD,
                                    C.POINTER(W.DWORD)]
    k.WriteConsoleInputW.restype = W.BOOL
    require(C.sizeof(KeyEvent) == 16 and C.sizeof(InputRecord) == 20,
            'Unexpected Win32 input record layout')
    handle = k.GetStdHandle(W.DWORD(-10).value)
    require(handle not in (None, C.c_void_p(-1).value), 'No console stdin')
    return k, handle


def mode(k, handle):
    value = W.DWORD()
    if not k.GetConsoleMode(handle, C.byref(value)):
        raise C.WinError(C.get_last_error())
    return value.value


def send_public_password(k, handle, password):
    require(password in ('1234', '5678', '9999'), 'Only public test passwords')
    records = []
    for ch in password + '\r':
        vk = 13 if ch == '\r' else ord(ch)
        for down in (True, False):
            records.append(InputRecord(1, KeyEvent(down, 1, vk, 0, ch, 0)))
    data = (InputRecord * len(records))(*records)
    written = W.DWORD()
    if not k.WriteConsoleInputW(handle, data, len(data), C.byref(written)):
        raise C.WinError(C.get_last_error())
    require(written.value == len(data), 'Incomplete console input')


def run_case(k, handle, root, name, product, password, expected):
    cwd = root / name
    cwd.mkdir()
    temp = cwd / 'temp'
    temp.mkdir()
    env = dict(os.environ, TEMP=str(temp), TMP=str(temp))
    marker = cwd / 'fixture-result.txt'
    initial_mode = mode(k, handle)
    require(initial_mode & 4, 'Dedicated console must initially enable echo')
    require(k.FlushConsoleInputBuffer(handle), 'Cannot flush dedicated console')
    child = subprocess.Popen([str(product), *ARGS], cwd=str(cwd), env=env,
                             close_fds=True)
    try:
        if password is not None:
            deadline = time.monotonic() + 30
            while mode(k, handle) & 4:  # ENABLE_ECHO_INPUT, disabled by read_password()
                require(child.poll() is None, 'Launcher exited before password prompt')
                require(time.monotonic() < deadline, 'Console input readiness timeout')
                time.sleep(0.02)  # bounded condition polling, not a fixed startup delay
            send_public_password(k, handle, password)
        code = child.wait(timeout=30)
        require(code == expected, 'Unexpected exit code: {}'.format(code))
        if expected == 37:
            require(marker.is_file() and marker.read_bytes() == b'ARGS_CWD_OK\n',
                    'Payload argv/cwd marker missing or wrong')
        else:
            require(not marker.exists(), 'Rejected payload executed')
        require(mode(k, handle) == initial_mode, 'Console mode not restored')
        require(not any(temp.iterdir()), 'Temporary product files remain')
    finally:
        if child.poll() is None:
            child.kill()  # only the directly created synthetic launcher
            child.wait(timeout=10)
    print('{}: PASS (exit {})'.format(name, code), flush=True)


def worker(root):
    k, handle = windows_console()
    result = root / 'result.txt'
    with result.open('x', encoding='ascii') as log:
        for name, product, password, expected in CASES:
            try:
                run_case(k, handle, root, name, root / (product + '.exe'), password, expected)
            except Exception as exc:
                log.write('{}: FAIL ({})\n'.format(name, type(exc).__name__))
                log.flush()
                raise
            log.write('{}: PASS (exit {})\n'.format(name, expected))
            log.flush()
    return 0


def pack_products(args, root):
    env = dict(os.environ, R7_PASSWORDS='["1234","5678"]')
    start = int(time.time()) - 120
    for name, stamp in [('valid', start), ('expired', start - 2 * 366 * 86400),
                        ('future', start + 86400)]:
        subprocess.run([sys.executable, '-I', str(args.packer), str(args.launcher),
                        str(args.payload), str(root / (name + '.exe')),
                        '--compiled-at', str(stamp)], env=env, check=True, timeout=60)
    original = (root / 'valid.exe').read_bytes()
    changed = bytearray(original)
    body_size = struct.unpack_from('<Q', changed, len(changed) - 8)[0]
    header = len(changed) - 16 - body_size
    count = struct.unpack_from('<I', changed, header + 36)[0]
    changed[header + 52 + count * 76] ^= 1  # actual ciphertext, not footer or tag
    (root / 'ciphertext.exe').write_bytes(changed)
    changed = bytearray(original)
    for offset in (12, 20):  # preserve plausible length/current validity; AAD must reject
        stamp = struct.unpack_from('<Q', changed, header + offset)[0]
        struct.pack_into('<Q', changed, header + offset, stamp - 60)
    (root / 'metadata.exe').write_bytes(changed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--launcher', type=Path)
    parser.add_argument('--packer', type=Path)
    parser.add_argument('--payload', type=Path)
    args = parser.parse_args()
    if os.name != 'nt':
        parser.error('Actual Windows console required')
    if args.worker:
        return worker(args.worker.resolve())
    if not all((args.launcher, args.packer, args.payload)):
        parser.error('Supply the accepted launcher, packer and public fixture PE')
    for key in ('launcher', 'packer', 'payload'):
        path = getattr(args, key).resolve(strict=True)
        require(path.is_file(), 'Expected input file')
        setattr(args, key, path)
    root = Path(tempfile.mkdtemp(prefix='r7c-console-')).resolve()
    print('Synthetic test directory:', root, flush=True)
    pack_products(args, root)
    # New actual console; no redirected standard handles. Parent reads only test results.
    result = subprocess.run([sys.executable, '-I', str(Path(__file__).resolve()),
                             '--worker', str(root)], creationflags=subprocess.CREATE_NEW_CONSOLE,
                            close_fds=True, timeout=500)
    report = root / 'result.txt'
    if report.is_file():
        print(report.read_text(encoding='ascii'), end='')
    require(result.returncode == 0, 'Console test worker failed')
    require(report.is_file() and len(report.read_text(encoding='ascii').splitlines()) == len(CASES),
            'Incomplete test report')
    print('R7-C console cases: {}/{} PASS'.format(len(CASES), len(CASES)))
    # Keep public fixture evidence locally; do not upload or delete outside this directory.
    return 0


if __name__ == '__main__':
    sys.exit(main())
