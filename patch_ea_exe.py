#!/usr/bin/env python3
"""Turns EA's BFHeroes.exe (patch31.p) into the one the Phoenix launcher installs, byte for byte.

Usage:  python3 patch_ea_exe.py <path to BFHeroes.exe>

Written by the Phoenix Heroes team (Superpaul209), included here with permission.

The launcher makes two changes after the download: it adds a ".pnimp" section whose import table also loads
pn_bfh.dll (export pn_bfh_load), and it sets the LARGE_ADDRESS_AWARE flag. The file is only written when the
result has the expected sha256. Running it again on a patched file does nothing.
"""
import hashlib
import os
import shutil
import struct
import sys

EA = "e96f40e3f06f847e9706eee2d11a0af3c4de381faad6e61def4f5eb836b92cda"
PATCHED = "b395103d0cfb7ec01fdf63b00c05a833ca09ebfd0d09f8b9b3720ef399616c7b"
DLL, EXPORT = b"pn_bfh.dll\0", b"pn_bfh_load\0"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def align(n, a):
    return (n + a - 1) // a * a


def checksum(data):
    """The PE checksum; the checksum field itself must be zero."""
    total = sum(struct.unpack("<%dH" % (len(data) // 2), data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return total + len(data)


def patch(data):
    d = bytearray(data)
    u16 = lambda o: struct.unpack_from("<H", d, o)[0]
    u32 = lambda o: struct.unpack_from("<I", d, o)[0]
    pe = u32(0x3C)
    opt = pe + 24
    count = u16(pe + 6)
    headers = opt + u16(pe + 20)
    section_align, file_align = u32(opt + 32), u32(opt + 36)
    sections = [struct.unpack_from("<4I", d, headers + 40 * i + 8) for i in range(count)]  # vsize, rva, rawsize, raw

    # The current import descriptors, up to the empty one that ends the table.
    imports = u32(opt + 104)
    start = next(raw + imports - rva for vsize, rva, rawsize, raw in sections if rva <= imports < rva + rawsize)
    end = start
    while any(d[end:end + 20]):
        end += 20

    # New section: descriptors, ours, the empty one, lookup table, address table, hint + export name, DLL name.
    rva = align(max(r + v for v, r, _, _ in sections), section_align)
    size = end - start + 40
    lookup, address, hint = rva + size, rva + size + 8, rva + size + 16
    name = hint + 2 + len(EXPORT)
    body = (bytes(d[start:end]) + struct.pack("<5I", lookup, 0, 0, name, address) + bytes(20)
            + struct.pack("<4I", hint, 0, hint, 0) + bytes(2) + EXPORT + DLL)
    rawsize = align(len(body), file_align)

    struct.pack_into("<8s6I2HI", d, headers + 40 * count, b".pnimp", len(body), rva, rawsize, len(d), 0, 0, 0, 0,
                     0xC0000040)
    struct.pack_into("<H", d, pe + 6, count + 1)
    struct.pack_into("<H", d, pe + 22, u16(pe + 22) | 0x20)  # LARGE_ADDRESS_AWARE
    struct.pack_into("<I", d, opt + 56, align(rva + len(body), section_align))
    struct.pack_into("<2I", d, opt + 104, rva, size)
    d += body.ljust(rawsize, b"\0")
    struct.pack_into("<I", d, opt + 64, 0)
    struct.pack_into("<I", d, opt + 64, checksum(d))
    return bytes(d)


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    path = sys.argv[1]
    with open(path, "rb") as f:
        data = f.read()
    found = sha256(data)
    if found == PATCHED:
        print("already patched")
        return
    if found != EA:
        sys.exit("unknown BFHeroes.exe (sha256 %s): left as it is" % found)
    patched = patch(data)
    if sha256(patched) != PATCHED:
        sys.exit("the result does not have the expected sha256: file left as it is")
    temporary = path + ".tmp"
    with open(temporary, "wb") as f:
        f.write(patched)
    shutil.copymode(path, temporary)
    os.replace(temporary, path)
    print("patched")


if __name__ == "__main__":
    main()
