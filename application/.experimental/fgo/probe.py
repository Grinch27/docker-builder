# Requirements: inspect native MaaFramework or capture an explicitly selected USB device.
# Unknowns: real controller methods and frame dimensions depend on the phone.
# Future: offline replay and task resource integration; no gameplay or touch here.
# Risks/verification: do not select the first device implicitly or print device images.
"""Minimal headless MaaFramework probe."""

import argparse
from importlib.metadata import version
from pathlib import Path
import subprocess

from maa.controller import AdbController
from maa.resource import Resource
from maa.tasker import Tasker
from maa.toolkit import Toolkit


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', help='Exact authorized USB ADB serial')
    args = parser.parse_args()
    Toolkit.init_option(str(Path.cwd()))
    resource = Resource()
    tasker = Tasker()
    print(f'MaaFw: {version("maafw")}')
    print(f'Resource: {type(resource).__name__}; Tasker: {type(tasker).__name__}')
    if args.serial is None:
        return

    result = subprocess.run(
        ['adb', '-s', args.serial, 'get-devpath'],
        check=True, capture_output=True, text=True,
    )
    if not result.stdout.strip().startswith('usb:'):
        raise SystemExit('Selected transport is not USB')
    devices = Toolkit.find_adb_devices()
    device = next((item for item in devices if item.address == args.serial), None)
    if device is None:
        raise SystemExit('Selected USB serial not discovered by MaaFramework')
    controller = AdbController(
        adb_path=device.adb_path,
        address=device.address,
        screencap_methods=device.screencap_methods,
        input_methods=device.input_methods,
        config=device.config,
    )
    controller.post_connection().wait()
    image = controller.post_screencap().wait().get()
    if image is None or image.size == 0:
        raise SystemExit('No screenshot returned')
    print(f'Screenshot shape: {image.shape}')


if __name__ == '__main__':
    main()
