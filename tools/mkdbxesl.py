#!/usr/bin/env python3
"""Build an unsigned EFI_SIGNATURE_LIST with the dbx SHA-256 hashes that are
missing from the current dbx, for "Append DBX" in the BIOS (Custom mode).

Usage: mkdbxesl.py CURRENT_DBX UPDATE [UPDATE ...] -o OUT.ESL

CURRENT_DBX: efivarfs file (with the 4-byte attribute prefix) or a plain ESL.
UPDATE: Microsoft dbx files (.bin / .efiauth2, EFI_VARIABLE_AUTHENTICATION_2
followed by ESLs). Owner GUID of the new entries: Microsoft
77fa9abd-0359-4d32-bd60-28f4e78f784b.
"""
import argparse
import uuid

SHA256 = bytes.fromhex('2616c4c14c509240aca941f936934328')   # EFI_CERT_SHA256_GUID
OWNER = uuid.UUID('77fa9abd-0359-4d32-bd60-28f4e78f784b').bytes_le


def esl_hashes(b):
    out, o = [], 0
    while o + 28 <= len(b):
        size = int.from_bytes(b[o + 16:o + 20], 'little')
        hdr = int.from_bytes(b[o + 20:o + 24], 'little')
        sig = int.from_bytes(b[o + 24:o + 28], 'little')
        if size == 0:
            break
        if b[o:o + 16] == SHA256:
            out += [b[i + 16:i + sig] for i in range(o + 28 + hdr, o + size, sig)]
        o += size
    return out


def payload(path):
    b = open(path, 'rb').read()
    cert_len = int.from_bytes(b[16:20], 'little')     # after the 16-byte EFI_TIME
    return b[16 + cert_len:]


def current(path):
    b = open(path, 'rb').read()
    known = (SHA256, bytes.fromhex('a159c0a5e494a74a87b5ab155c2bf072'))   # + X509
    return b[4:] if b[4:20] in known else b      # strip efivarfs attributes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('current')
    ap.add_argument('updates', nargs='+')
    ap.add_argument('-o', required=True)
    a = ap.parse_args()
    have = set(esl_hashes(current(a.current)))
    new = []
    for u in a.updates:
        for h in esl_hashes(payload(u)):
            if h not in have and h not in new:
                new.append(h)
    entry = 16 + 32
    esl = (SHA256 + (28 + entry * len(new)).to_bytes(4, 'little')
           + (0).to_bytes(4, 'little') + entry.to_bytes(4, 'little')
           + b''.join(OWNER + h for h in new))
    open(a.o, 'wb').write(esl)
    print(f'{len(have)} hashes in current dbx, {len(new)} new -> {a.o} ({len(esl)} bytes)')


if __name__ == '__main__':
    main()
