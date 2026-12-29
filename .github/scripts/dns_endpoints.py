"""Shared dual-stack DNSCrypt listeners for standalone and Compose deployments."""
import os
import sys
import tomllib
from pathlib import Path

env = os.environ
port = env['DNS_PORT_SYSTEM']


def pair(address, v6_port):
    return [f'{address}:{port}', f'[::1]:{v6_port}']


ali = pair('127.53.1.1', 15311)
cisco = pair('127.53.2.1', 15321)
quad9 = pair('127.53.3.1', 15331)
google = pair('127.53.3.2', 15332)
ecs_bootstrap = google + quad9

listeners = {
    'bootstrap_ali': ali + [f"127.0.0.151:{port}"],
    'bootstrap_cisco': cisco,
    'bootstrap_quad9': quad9,
    'bootstrap_google': google,
    'ecs': [
        f"{env['DNS_LOOPBACK']}:{port}", f'[::1]:{port}',
        *pair('127.53.4.1', 15341), f"{env['DNS_ECS_IP']}:{port}",
        f"{env['WARP_GATEWAY_V4']}:{port}", f"[{env['WARP_GATEWAY_V6']}]:{port}",
        f"{env['WARP_8120_GATEWAY_V4']}:{port}", f"[{env['WARP_8120_GATEWAY_V6']}]:{port}",
    ],
    'ecs_dallas': pair('127.53.4.2', 15342) + [f"{env['DNS_DALLAS_IP']}:{port}"],
}


def check_instance(directory, instance):
    addresses = [addr for group in listeners.values() for addr in group]
    if len(addresses) != 21 or len(set(addresses)) != 21 or sum(a.startswith('[') for a in addresses) != 9:
        raise ValueError('Expected 12 distinct IPv4 and 9 distinct IPv6 DNS endpoints')
    config = tomllib.loads((Path(directory) / f'{instance}.toml').read_text(encoding='utf-8'))
    if config['listen_addresses'] != listeners[instance] or config['monitoring_ui']['enabled'] is not False:
        raise ValueError(f'{instance}: unexpected listeners or monitoring UI')
    for endpoint in listeners[instance]:
        address, number = endpoint.rsplit(':', 1)
        print(address.strip('[]'), number)


if __name__ == '__main__':
    check_instance(*sys.argv[1:])
