# R9-B public synthetic acceptance only. Reuse the accepted R7-C harness unchanged.
# Pending: actual Windows Onefile execution and double-layer temporary cleanup.
# Risk: runner console allocation and Onefile exit timing; no production credentials.
# Verify the existing sealed product twice, without rebuilding or repacking it.
"""Exercise the actual sealed public Onefile using the accepted Win32 harness."""
import argparse
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile


def worker(root, product, harness):
    k, handle = harness['windows_console']()
    with (root / 'result.txt').open('x', encoding='ascii') as report:
        for name, _, password, code in harness['CASES'][:2]:
            try:
                harness['run_case'](k, handle, root, name, product, password, code)
            except Exception as exc:
                report.write('{}: FAIL ({})\n'.format(name, type(exc).__name__))
                report.flush()
                raise
            report.write('{}: PASS (exit {})\n'.format(name, code))
            report.flush()
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('product', type=Path)
    parser.add_argument('--worker', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if os.name != 'nt':
        parser.error('Actual Windows console required')
    product = args.product.resolve(strict=True)
    if not product.is_file():
        parser.error('Expected sealed public executable')
    harness = runpy.run_path(str(Path(__file__).resolve().with_name('console_test.py')))
    if args.worker:
        return worker(args.worker.resolve(), product, harness)
    root = Path(tempfile.mkdtemp(prefix='r9-onefile-')).resolve()
    command = [sys.executable, '-I', str(Path(__file__).resolve()), str(product),
               '--worker', str(root)]
    result = subprocess.run(command, creationflags=subprocess.CREATE_NEW_CONSOLE,
                            close_fds=True, timeout=150)
    report = root / 'result.txt'
    actual = report.read_text(encoding='ascii').splitlines() if report.is_file() else []
    for line in actual:
        print(line, flush=True)
    expected = ['{}: PASS (exit {})'.format(name, code)
                for name, _, _, code in harness['CASES'][:2]]
    if result.returncode != 0 or actual != expected:
        raise RuntimeError('Sealed Onefile console acceptance failed')
    print('Sealed Onefile cases: 2/2 PASS', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
