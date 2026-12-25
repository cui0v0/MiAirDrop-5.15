#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Reconstruct Module.symvers from stock .ko files without kernel build outputs.

Usage:
    python3 -I -B tools/make-symvers.py OUT_DIR KO [KO ...]

Exports are resolved from __ksymtab / __kcrctab + their .rela* relocations; kernel symbol
CRCs used by modules are collected from __versions. Writes per-module <module>.symvers
plus a combined Module.symvers. GPL-only vs regular export kind is recorded when known
via __ksymtab vs __ksymtab_gpl section names (merged into __ksymtab here, so marked
EXPORT_SYMBOL; Kbuild only uses the CRC and the existence of the symbol for module link).
"""
import os
import struct
import sys

SHT_RELA = 4
R_AARCH64_PREL32 = 261


def elf_tables(data):
    assert data[:4] == b'\x7fELF' and data[4] == 2 and data[5] == 1
    e_shoff = struct.unpack_from('<Q', data, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from('<HHH', data, 58)
    shdrs = [struct.unpack_from('<IIQQQQIIQQ', data, e_shoff + i * e_shentsize)
             for i in range(e_shnum)]
    shstr_off = shdrs[e_shstrndx][4]
    named_idx = []
    name_to_idx = {}
    for i, s in enumerate(shdrs):
        off = shstr_off + s[0]
        nm = data[off:data.index(b'\0', off)].decode('utf-8', 'replace')
        named_idx.append((nm, s))
        name_to_idx.setdefault(nm, i)
    return shdrs, named_idx, name_to_idx


def sym_entry(data, symtab_shdr, sym_idx):
    pos = symtab_shdr[4] + sym_idx * 24
    _st_name, _st_info, _o, st_shndx, st_value, _sz = struct.unpack_from('<IBBHQQ', data, pos)
    return st_shndx, st_value


def iter_rela(data, named_idx, target_idx):
    for _nm, s in named_idx:
        if s[1] == SHT_RELA and s[7] == target_idx:
            for pos in range(s[4], s[4] + s[5], 24):
                r_off, r_info, r_add = struct.unpack_from('<QQq', data, pos)
                yield r_off, r_info >> 32, r_info & 0xffffffff, r_add


def extract_exports(data):
    shdrs, named_idx, name_to_idx = elf_tables(data)
    if '__ksymtab' not in name_to_idx:
        return {}
    # Collect __crc_<name> -> CRC from absolute symbols in .symtab
    crc_by_name = {}
    for _nm, st_info, st_shndx, st_value in _iter_symbols(data, shdrs):
        if st_shndx == 0xfff1 and _nm.startswith('__crc_'):
            crc_by_name[_nm[6:]] = st_value

    out = {}
    for sec_name in ('__ksymtab', '__ksymtab_gpl'):
        if sec_name not in name_to_idx:
            continue
        ks_idx = name_to_idx[sec_name]
        ks_sec = shdrs[ks_idx]
        for r_off, sym, r_type, r_add in iter_rela(data, named_idx, ks_idx):
            # name_offset field is at offset%12 == 4 within each 12-byte kernel_symbol
            if r_off % 12 != 4:
                continue
            st_shndx, st_val = sym_entry(data, _symtab_shdr(shdrs), sym)
            str_sec = shdrs[st_shndx]
            f_off = str_sec[4] + st_val + r_add
            name = data[f_off:data.index(b'\0', f_off)].decode()
            if name in crc_by_name:
                out[name] = crc_by_name[name]
    return out


def _symtab_shdr(shdrs):
    for s in shdrs:
        if s[1] == 2:  # SHT_SYMTAB
            return s
    raise KeyError('.symtab')


def _iter_symbols(data, shdrs):
    s = _symtab_shdr(shdrs)
    str_off = shdrs[s[6]][4]
    for i in range(s[5] // 24):
        st_name, st_info, _o, st_shndx, st_value, _sz = struct.unpack_from('<IBBHQQ', data, s[4] + i * 24)
        name = data[str_off + st_name:data.index(b'\0', str_off + st_name)].decode('utf-8', 'replace') if st_name else ''
        yield name, st_info, st_shndx, st_value


def modversion_crcs(data):
    _shdrs, _named, name_to_idx = elf_tables(data)
    if '__versions' not in name_to_idx:
        return {}
    shdrs, _, _ = elf_tables(data)
    s = shdrs[name_to_idx['__versions']]
    out = {}
    for pos in range(s[4], s[4] + s[5], 64):
        crc = struct.unpack_from('<I', data, pos)[0]
        nm = data[pos + 8:pos + 64].split(b'\0', 1)[0].decode()
        out[nm] = crc
    return out


def mod_name(data, fallback):
    _sh, _ni, name_to_idx = elf_tables(data)
    if '.modinfo' in name_to_idx:
        s = _sh[name_to_idx['.modinfo']]
        mi = data[s[4]:s[4] + s[5]]
        for entry in mi.split(b'\0'):
            if entry.startswith(b'name='):
                return entry[5:].decode('utf-8', 'replace')
    return fallback


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    out_dir = sys.argv[1]
    os.makedirs(out_dir, exist_ok=True)
    exports = {}
    per_mod = {}
    imports = {}
    for path in sys.argv[2:]:
        data = open(path, 'rb').read()
        ex = extract_exports(data)
        mname = mod_name(data, os.path.splitext(os.path.basename(path))[0])
        per_mod[mname] = ex
        for name, crc in ex.items():
            if name in exports and exports[name][0] != crc:
                print(f'warning: export CRC mismatch for {name}: {exports[name]} vs {(crc, mname)}', file=sys.stderr)
            exports.setdefault(name, (crc, mname))
        for name, crc in modversion_crcs(data).items():
            imports.setdefault(name, crc)

    for mname, ex in sorted(per_mod.items()):
        if not ex:
            continue
        with open(os.path.join(out_dir, mname + '.symvers'), 'w') as f:
            for name in sorted(ex):
                f.write(f'0x{ex[name]:08x}\t{name}\t{mname}\tEXPORT_SYMBOL\n')
    kernel_only = {k: v for k, v in imports.items() if k not in exports}
    with open(os.path.join(out_dir, 'Module.symvers'), 'w') as f:
        for name in sorted(kernel_only):
            f.write(f'0x{kernel_only[name]:08x}\t{name}\tvmlinux\tEXPORT_SYMBOL\n')
        for name in sorted(exports):
            crc, mname = exports[name]
            f.write(f'0x{crc:08x}\t{name}\t{mname}\tEXPORT_SYMBOL\n')
    print(f'modules={len(per_mod)} module-exports={len(exports)} kernel-crcs={len(kernel_only)} total={len(kernel_only) + len(exports)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
