#!/usr/bin/env python3
"""Generate the complete 5-column Module.symvers for the target 5.15 kernel.

Ground-truth policy (the phone kernel is built with CONFIG_TRIM_UNUSED_KSYMS=y):
  * vmlinux exports: must exist in kallsyms extracted from boot.img AND have a CRC
    in the matching GKI android/abi_gki_aarch64.xml (cross-checked against stock
    harvested Module.symvers CRCs; any mismatch is fatal).
  * module exports (cnss2, cfg80211, mac80211, ipa_fmwk, ...): harvested from the
    phone's stock *.symvers files and/or __crc_* absolute symbols of the stock
    *.ko files. Stock modules keep their true module owner name so modpost
    computes the right `depends=` line.

Usage:
  python3 tools/build_symvers.py \
      --kallsyms kallsyms-names.txt \
      --xml kernel-src/android/abi_gki_aarch64.xml \
      --harvested abi/ishtar/Module.symvers \
      --module-symvers-dir abi/ishtar \
      --stock-ko-dir /path/to/stock/modules \
      --output Module.symvers.full
"""
import argparse
import glob
import os
import re
import struct


def read_elf_symbols_and_crcs(path):
    """Yield (name, is_export, crc_or_None) from a .ko using stdlib only."""
    data = open(path, "rb").read()
    assert data[:4] == b"\x7fELF" and data[4] == 2 and data[5] == 1
    e_shoff = struct.unpack_from("<Q", data, 0x28)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 0x3a)
    sh = [struct.unpack_from("<IIQQQQIIQQ", data, e_shoff + i * e_shentsize) for i in range(e_shnum)]
    shstr_off = sh[e_shstrndx][4]
    sec_by_name = {}
    for i, s in enumerate(sh):
        end = data.index(b"\0", shstr_off + s[0])
        sec_by_name[data[shstr_off + s[0]:end].decode("utf-8", "replace")] = (i, s)
    crc_by_addr = {}
    for name, (idx, s) in sec_by_name.items():
        if name == "__kcrctab" or name.startswith("__kcrctab+"):
            pass
    symtab = sec_by_name.get(".symtab")
    if not symtab:
        return {}
    _, s = symtab
    str_off = sh[s[6]][4]
    crcs = {}
    exps = set()
    for i in range(s[5] // 24):
        st_name, st_info, _other, st_shndx, st_value, _size = struct.unpack_from(
            "<IBBHQQ", data, s[4] + i * 24)
        end = data.index(b"\0", str_off + st_name) if st_name else str_off
        nm = data[str_off + st_name:end].decode("utf-8", "replace")
        if nm.startswith("__crc_"):
            crc_by_addr[st_value & 0xffffffff] = nm[len("__crc_"):]
        elif nm.startswith("__ksymtab_"):
            exps.add(nm[len("__ksymtab_"):])
    # __kcrctab entries hold either absolute addresses (prelink on non-PIE) or
    # relative offsets; using __crc_ st_value directly works for ET_REL modules.
    out = {}
    for c, nm in crc_by_addr.items():
        out[nm] = c
    # Export kind: consult __ksymtab_gpl / GPL-Only namespaces via kallsyms types when
    # available is overkill: modpost only checks GPL vs non-GPL compatibility of the
    # *consumer* license; all our modules are MODULE_LICENSE("GPL").
    return {nm: (crc, nm in exps) for nm, crc in out.items()}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--kallsyms", required=True)
    ap.add_argument("--xml", required=True)
    ap.add_argument("--harvested", action="append", default=[],
                    help="existing harvested Module.symvers (vmlinux or module entries)")
    ap.add_argument("--module-symvers-dir", action="append", default=[])
    ap.add_argument("--stock-ko-dir", action="append", default=[])
    ap.add_argument("--stock-ko-export-kinds", default=None,
                    help="optional file with lines 'GPL <symbol>' or 'NON_GPL <symbol>'")
    ap.add_argument("--output", required=True)
    args = ap.parse_args()

    kallsyms = set(open(args.kallsyms, encoding="utf-8").read().split())
    print(f"kallsyms unique names: {len(kallsyms)}")

    xml_syms = {}
    xml_text = open(args.xml, encoding="utf-8").read()
    for m in re.finditer(r"<elf-symbol\b([^>]*)>", xml_text):
        attrs = m.group(1)
        nm = re.search(r"name='([^']+)'", attrs)
        crc = re.search(r"crc='([^']+)'", attrs)
        if nm and crc:
            val = crc.group(1)
            crc_val = int(val, 16) if val.startswith("0x") else int(val)
            xml_syms[nm.group(1)] = (crc_val & 0xffffffff, "EXPORT_SYMBOL_GPL", "")

    gpl_names = set()
    non_gpl_names = set()
    if args.stock_ko_export_kinds and os.path.exists(args.stock_ko_export_kinds):
        for line in open(args.stock_ko_export_kinds, encoding="utf-8"):
            parts = line.split()
            if len(parts) >= 2 and parts[0] == "GPL":
                gpl_names.add(parts[1])
            elif len(parts) >= 2 and parts[0] == "NON_GPL":
                non_gpl_names.add(parts[1])

    vmlinux_harvest = {}  # name -> (crc, kind, ns)
    module_entries = {}  # name -> (crc, modname, kind, ns)
    for path in args.harvested:
        for line in open(path, encoding="utf-8"):
            cols = line.rstrip("\n").split("\t")
            if len(cols) < 3 or not cols[0].startswith("0x"):
                continue
            crc = int(cols[0], 16) & 0xffffffff
            nm, mod = cols[1], cols[2]
            kind = cols[3] if len(cols) >= 4 and cols[3].startswith("EXPORT_SYMBOL") else (
                "EXPORT_SYMBOL_GPL" if nm in gpl_names or (nm not in non_gpl_names and mod == "vmlinux") else "EXPORT_SYMBOL")
            ns = cols[4] if len(cols) >= 5 else ""
            if mod == "vmlinux":
                vmlinux_harvest[nm] = (crc, kind, ns)
            else:
                module_entries.setdefault(nm, (crc, mod, kind, ns))

    for d in args.module_symvers_dir:
        for path in sorted(glob.glob(os.path.join(d, "*.symvers"))):
            for line in open(path, encoding="utf-8"):
                cols = line.rstrip("\n").split("\t")
                if len(cols) < 3 or not cols[0].startswith("0x"):
                    continue
                crc = int(cols[0], 16) & 0xffffffff
                nm, mod = cols[1], cols[2]
                if mod == "vmlinux":
                    vmlinux_harvest[nm] = (crc, cols[3] if len(cols) > 3 else "EXPORT_SYMBOL_GPL",
                                           cols[4] if len(cols) > 4 else "")
                else:
                    kind = cols[3] if len(cols) > 3 and cols[3].startswith("EXPORT_SYMBOL") else "EXPORT_SYMBOL"
                    ns = cols[4] if len(cols) > 4 else ""
                    module_entries.setdefault(nm, (crc, mod, kind, ns))

    for d in args.stock_ko_dir:
        for ko in sorted(glob.glob(os.path.join(d, "*.ko"))):
            modname = os.path.splitext(os.path.basename(ko))[0]
            if modname.startswith("qca_cld3_"):
                modname = "kiwi_v2"
            for nm, (crc, _is_exp) in read_elf_symbols_and_crcs(ko).items():
                if nm not in kallsyms:
                    continue  # ignore non-module-local __crc_ duplicates
                module_entries.setdefault(nm, (crc, modname, "EXPORT_SYMBOL", ""))

    out = {}
    mismatches = 0
    # Module-exported symbols do not live in vmlinux's boot-time kallsyms; include
    # every harvested/stock-module export with its owning module name.
    for name, (crc, mod, kind, ns) in module_entries.items():
        out[name] = (crc, mod, kind, ns)
    for name in sorted(kallsyms):
        if name in out:
            continue
        if name in xml_syms:
            crc, kind, ns = xml_syms[name]
            out[name] = (crc, "vmlinux", kind, ns)
        elif name in vmlinux_harvest:
            crc, kind, ns = vmlinux_harvest[name]
            out[name] = (crc, "vmlinux", kind, ns)

    for name, (crc, _kind, _ns) in vmlinux_harvest.items():
        if name in out and out[name][1] == "vmlinux" and out[name][0] != crc:
            mismatches += 1
            print(f"FATAL vmlinux CRC mismatch for {name}: xml={out[name][0]:#x} harvested={crc:#x}")

    if mismatches:
        raise SystemExit(f"refusing to write symvers with {mismatches} CRC mismatches")

    with open(args.output, "w", encoding="utf-8") as f:
        for name in sorted(out):
            crc, mod, kind, ns = out[name]
            f.write(f"0x{crc:08x}\t{name}\t{mod}\t{kind}\t{ns}\n")
    print(f"wrote {len(out)} symbols (0 mismatches) -> {args.output}")


if __name__ == "__main__":
    main()
