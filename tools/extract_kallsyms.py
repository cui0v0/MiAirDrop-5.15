#!/usr/bin/env python3
"""Extract the exact kallsyms symbol-name set from an uncompressed ARM64 Image.

Use this on the kernel extracted from the device's boot.img when the kernel is
built with CONFIG_TRIM_UNUSED_KSYMS=y: the AOSP GKI ABI XML lists symbols that a
given vendor build may have trimmed, whereas kallsyms is ground truth for which
symbols actually exist in the running kernel.

Usage: python3 -I tools/extract_kallsyms.py <Image.raw> <names.txt>
"""
import struct
import sys


def find_token_table(data):
    """Locate kallsyms_token_table followed immediately by kallsyms_token_index.

    token_index[0] == 0 and token offsets strictly increase; every token string
    is NUL-terminated ASCII with tokens[i+1] == end(tokens[i]) + 1.
    """
    # kallsyms_token_index is u16[256] and usually 4-byte aligned.
    for ti in range(0, len(data) - 1024, 4):
        # Quick reject using marker token_index[1] typical small stride? Instead
        # look for the common pattern where offset 0 is 0 and offset 1 is small.
        v0, v1 = struct.unpack_from("<HH", data, ti)
        if v0 != 0 or not (1 <= v1 <= 16):
            continue
        # Find exact token_table start so that ti - ts - 1 == end of last token.
        for cand_ts in range(max(0, ti - 8192), ti, 8):
            vals = struct.unpack_from("<256H", data, ti)
            if vals[0] != 0 or any(vals[i + 1] <= vals[i] for i in range(255)):
                continue
            if vals[255] > ti - cand_ts:
                continue
            toks = []
            ok = True
            for i, off in enumerate(vals):
                st = cand_ts + off
                en = data.find(b"\0", st, min(st + 32, ti))
                if en < 0 or (i < 255 and cand_ts + vals[i + 1] != en + 1):
                    ok = False
                    break
                s = data[st:en]
                if not s or any(b < 0x20 or b > 0x7e for b in s):
                    ok = False
                    break
                toks.append(s)
            if ok and ti - (cand_ts + vals[255] + len(toks[255]) + 1) in range(16):
                return cand_ts, toks
    raise RuntimeError("kallsyms token table not found")


def decode_entry(data, pos, tokens):
    if pos >= len(data):
        raise ValueError("eof")
    length = data[pos]
    pos += 1
    if length == 0:
        raise ValueError("zero length")
    out = bytearray()
    for _ in range(length):
        out.extend(tokens[data[pos]])
        pos += 1
    s = bytes(out).split(b"\0", 1)[0].decode("ascii")
    if not s or not all(32 < ord(c) < 127 for c in s):
        raise ValueError("non-printable")
    return s, pos


def extract(data):
    ts, tokens = find_token_table(data)
    # num_syms sits 8 or 16 bytes before kallsyms_names (arm64 alignment).
    for npos in range(ts - 8, max(0, ts - 64 * 1024 * 1024), -4):
        n = struct.unpack_from("<I", data, npos)[0]
        if not (20000 <= n <= 500000):
            continue
        for q in range(npos + 4, npos + 20, 4):
            # Cheap pre-filter: decode 64 entries with plausible symbol chars.
            r = q
            good = True
            try:
                sample = []
                for _ in range(64):
                    s, r = decode_entry(data, r, tokens)
                    sample.append(s)
            except Exception:
                good = False
            if not good:
                continue
            # ELF type letters (T/t/D/d/B/b/R/r/W/w/A/?/U/V) prefix real names.
            score = sum(1 for s in sample if len(s) > 2 and s[1] in "abcdefghijklmnopqrstuvwxyz_")
            if score < 40:
                continue
            r = q
            syms = []
            try:
                for _ in range(n):
                    s, r = decode_entry(data, r, tokens)
                    # First character is the symbol type ('T', 'D', ...).
                    syms.append(s[1:])
            except Exception:
                continue
            st = set(syms)
            if "_text" in st and "init_task" in st and "kallsyms_lookup_name" in st:
                return syms
    raise RuntimeError("kallsyms names stream not found")


def main():
    data = open(sys.argv[1], "rb").read()
    names = sorted(set(extract(data)))
    with open(sys.argv[2], "w", encoding="utf-8") as f:
        f.write("\n".join(names) + "\n")
    print(f"extracted {len(names)} unique symbols -> {sys.argv[2]}")


if __name__ == "__main__":
    main()
