# R7-B candidate: build-only packer; no real source/passwords tested.
# Pending: Windows CNG interoperability, MSVC/Win7 and PE execution tests.
# Risks: offline guessing, clock rollback, authorized plaintext recovery, memory usage.
# Limit: 256 MiB payload, 1..8 distinct UTF-8 passwords; no overwrite or extra delivery.
"""Append an authenticated encrypted payload to a native Win7 launcher."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import struct

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag

MAGIC = b'R7PKG001'
FOOT = b'R7END001'
HEADER = struct.Struct('<8sIQQQI12s')
SLOT = struct.Struct('<16s12s48s')
FOOTER = struct.Struct('<8sQ')
ITERATIONS = 600_000
MAX_PAYLOAD = 256 * 1024 * 1024
MAX_SLOTS = 8


def expiry(start):
    dt = datetime.fromtimestamp(start, timezone.utc)
    try:
        return int(dt.replace(year=dt.year + 1).timestamp())
    except ValueError:
        return int(dt.replace(year=dt.year + 1, day=28).timestamp())


def password_bytes(value):
    if not isinstance(value, str) or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError('Invalid password format')
    result = value.encode('utf-8')
    if not 1 <= len(result) <= 256:
        raise ValueError('Invalid password length')
    return result


def derive(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password, salt, ITERATIONS, dklen=32)


def slot_aad(header, index, salt):
    return b'R7S1' + header + struct.pack('<I', index) + salt


def seal(data, passwords, start):
    passwords = [password_bytes(p) for p in passwords]
    if not 1 <= len(passwords) <= MAX_SLOTS or len(set(passwords)) != len(passwords):
        raise ValueError('Expected 1..8 distinct passwords')
    if not 1 <= len(data) <= MAX_PAYLOAD or not 0 < start < 253402214400:
        raise ValueError('Invalid payload or build time')
    nonce = os.urandom(12)
    header = HEADER.pack(MAGIC, 1, start, expiry(start), len(data), len(passwords), nonce)
    dek = AESGCM.generate_key(bit_length=256)
    slots = []
    for i, password in enumerate(passwords):
        salt, wrap_nonce = os.urandom(16), os.urandom(12)
        wrapped = AESGCM(derive(password, salt)).encrypt(wrap_nonce, dek, slot_aad(header, i, salt))
        slots.append(SLOT.pack(salt, wrap_nonce, wrapped))
    body = header + b''.join(slots) + AESGCM(dek).encrypt(nonce, data, b'R7P1' + header)
    return body + FOOTER.pack(FOOT, len(body))


def parse(container):
    if len(container) < HEADER.size + SLOT.size + 17 + FOOTER.size:
        raise ValueError('Truncated package')
    magic, n = FOOTER.unpack_from(container, len(container) - FOOTER.size)
    if magic != FOOT or n > len(container) - FOOTER.size:
        raise ValueError('Bad package footer')
    body = container[len(container)-FOOTER.size-n:-FOOTER.size]
    if len(body) < HEADER.size:
        raise ValueError('Bad package header')
    header = body[:HEADER.size]
    magic, version, start, end, size, count, nonce = HEADER.unpack(header)
    if (magic != MAGIC or version != 1 or not 1 <= size <= MAX_PAYLOAD
            or not 1 <= count <= MAX_SLOTS or not 0 < start < 253402214400
            or end != expiry(start) or len(body) != HEADER.size + count*SLOT.size + size + 16):
        raise ValueError('Invalid package metadata')
    slots = [SLOT.unpack_from(body, HEADER.size + i*SLOT.size) for i in range(count)]
    return header, start, end, nonce, slots, body[HEADER.size+count*SLOT.size:]


def unlock(container, password, now):
    """Reference decoder only; no launching. Explicit time injection for synthetic tests."""
    header, start, end, nonce, slots, ciphertext = parse(container)
    if not start <= now < end:
        raise PermissionError('Outside validity window')
    password = password_bytes(password)
    for i, (salt, wrap_nonce, wrapped) in enumerate(slots):
        try:
            dek = AESGCM(derive(password, salt)).decrypt(wrap_nonce, wrapped, slot_aad(header, i, salt))
        except InvalidTag:
            continue
        return AESGCM(dek).decrypt(nonce, ciphertext, b'R7P1' + header)
    raise PermissionError('Password rejected')


def require_x64_pe(path):
    with path.open('rb') as stream:
        head = stream.read(64)
        if len(head) != 64 or head[:2] != b'MZ':
            raise ValueError('Expected PE executable')
        offset = struct.unpack_from('<I', head, 60)[0]
        if not 64 <= offset <= path.stat().st_size - 26:
            raise ValueError('Bad PE offset')
        stream.seek(offset)
        pe = stream.read(26)
        if pe[:6] != b'PE\0\0\x64\x86' or pe[24:26] != b'\x0b\x02' or struct.unpack_from('<H', pe, 22)[0] & 0x2000:
            raise ValueError('Expected x64 PE32+ EXE')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('launcher', type=Path)
    parser.add_argument('payload', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--compiled-at', type=int, required=True)
    args = parser.parse_args()
    passwords = json.loads(os.environ.pop('R7_PASSWORDS'))
    if not isinstance(passwords, list):
        raise ValueError('Expected JSON password list')
    require_x64_pe(args.launcher)
    require_x64_pe(args.payload)
    if args.payload.stat().st_size > MAX_PAYLOAD:
        raise ValueError('Payload exceeds candidate bound')
    data = args.payload.read_bytes()
    package = seal(data, passwords, args.compiled_at)
    # Verify every slot against the original bytes before emitting a single product.
    for password in passwords:
        if unlock(package, password, args.compiled_at) != data:
            raise RuntimeError('Package round-trip failed')
    with args.launcher.open('rb') as src:
        launcher = src.read()
    if len(launcher) >= FOOTER.size and launcher[-FOOTER.size:-8] == FOOT:
        raise ValueError('Already packaged launcher')
    dst = args.output.open('xb')
    try:
        with dst:
            dst.write(launcher)
            dst.write(package)
    except BaseException:
        args.output.unlink()
        raise


if __name__ == '__main__':
    main()
