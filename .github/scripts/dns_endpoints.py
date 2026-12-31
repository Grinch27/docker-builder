"""Shared dual-stack DNSCrypt listeners for standalone and Compose deployments."""
import json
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
    'bootstrap_cisco': cisco + [f"127.0.0.152:{port}"],
    'bootstrap_quad9': quad9,
    'bootstrap_google': google + [f"127.0.0.153:{port}"],
    'ecs': [
        f"{env['DNS_LOOPBACK']}:{port}", f'[::1]:{port}',
        *pair('127.53.4.1', 15341), f"{env['DNS_ECS_IP']}:{port}",
        f"{env['WARP_GATEWAY_V4']}:{port}", f"[{env['WARP_GATEWAY_V6']}]:{port}",
        f"{env['WARP_8120_GATEWAY_V4']}:{port}", f"[{env['WARP_8120_GATEWAY_V6']}]:{port}",
    ],
    'ecs_dallas': pair('127.53.4.2', 15342) + [f"{env['DNS_DALLAS_IP']}:{port}"],
}


# The separate R1 fixtures keep TSV. R0 and R3 read the public inline TOML.
services = dict(zip(listeners, (
    'dnscrypt_15311', 'dnscrypt_15321', 'dnscrypt_15331',
    'dnscrypt_15332', 'dnscrypt_15341', 'dnscrypt_15342',
), strict=True))


def read_inline(service):
    shell, flags, body = service['command']
    if (shell, flags) != ('/bin/sh', '-euc') or body.count("<<'EOF'\n") != 1:
        raise ValueError('Unexpected DNS command')
    return tomllib.loads(body.split("<<'EOF'\n")[1].split("\nEOF\n", 1)[0])


def check_public():
    model = json.load(sys.stdin)['services']
    if set(model) != set(services.values()):
        raise ValueError('Unexpected DNS service set')
    google_static = {'google-doh': {'stamp': 'sdns://AgAAAAAAAAAAAAAKZG5zLmdvb2dsZQovZG5zLXF1ZXJ5'}}
    lists = {
        'bootstrap_cisco': ('public-resolvers', [
            'https://raw.githubusercontent.com/DNSCrypt/dnscrypt-resolvers/master/v3/public-resolvers.md',
            'https://download.dnscrypt.info/dnscrypt-resolvers/v3/public-resolvers.md']),
        'bootstrap_quad9': ('quad9-resolvers', [
            'https://raw.githubusercontent.com/Quad9DNS/dnscrypt-settings/main/dnscrypt/quad9-resolvers.md',
            'https://quad9.net/dnscrypt/quad9-resolvers.md']),
    }
    seed = ['8.8.8.8:53', '[2001:4860:4860::8888]:53', '8.8.4.4:53', '[2001:4860:4860::8844]:53']
    bootstrap = dict(zip(listeners, (seed, ali, cisco, cisco, ecs_bootstrap, ecs_bootstrap), strict=True))
    for role, name in services.items():
        service = model[name]
        if service['container_name'] != name or service.get('volumes'):
            raise ValueError(f'{name}: unexpected name or mount')
        config = read_inline(service)
        if config['listen_addresses'] != listeners[role] or config['bootstrap_resolvers'] != bootstrap[role]:
            raise ValueError(f'{name}: unexpected endpoints')
        if config['monitoring_ui']['enabled'] or not config['cache'] or not config['ignore_system_dns']:
            raise ValueError(f'{name}: unexpected runtime policy')
        ecs = ['14.120.113.0/24', '240e:3b4:d030:7500::/56'] if role == 'bootstrap_ali' else None
        if config.get('edns_client_subnet') != ecs:
            raise ValueError(f'{name}: unexpected ECS override')
        if role in lists:
            source, urls = lists[role]
            if ('static' in config or list(config['sources']) != [source]
                    or config['sources'][source]['urls'] != urls):
                raise ValueError(f'{name}: unexpected resolver list')
        elif ('sources' in config or config.get('static') != google_static
              or config['server_names'] != ['google-doh']):
            raise ValueError(f'{name}: only the public Google stamp is allowed')



def check_instance(directory, instance):
    addresses = [addr for group in listeners.values() for addr in group]
    if len(addresses) != 23 or len(set(addresses)) != 23 or sum(a.startswith('[') for a in addresses) != 9:
        raise ValueError('Expected 14 distinct IPv4 and 9 distinct IPv6 DNS endpoints')
    model = Path(directory) / 'dns-compose.json'
    if model.exists():
        config = read_inline(json.loads(model.read_text())['services'][services[instance]])
    else:
        config = tomllib.loads((Path(directory) / f'{instance}.toml').read_text(encoding='utf-8'))
    if config['listen_addresses'] != listeners[instance] or config['monitoring_ui']['enabled'] is not False:
        raise ValueError(f'{instance}: unexpected listeners or monitoring UI')
    for endpoint in listeners[instance]:
        address, number = endpoint.rsplit(':', 1)
        print(address.strip('[]'), number)


if __name__ == '__main__':
    if sys.argv[1:] == ['--public']:
        check_public()
    else:
        check_instance(*sys.argv[1:])
