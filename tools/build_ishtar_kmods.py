#!/usr/bin/env python3
"""Reproducible native macOS (or Linux) builder for the ishtar 5.15 modules.

Produces three verified modules in the output directory:
  * qca_cld3_kiwi_v2.ko  - S24 official qcacld-3.0 provider (module name kiwi_v2),
                           built with ishtar cnss2 compatibility shim. Provides
                           and exports qca_s23_wonder_priv -> wondertap ops.
  * wonder.ko            - upstream MiAirDrop wonder consumer (only main.c
                           provider binding + mechanical 5.15 mac80211 API
                           guards in our tree), linking against the provider's
                           exact qca_s23_wonder_priv CRC.
  * mhifix.ko            - one-shot helper that frees cnss2's boot-time fw_mem
                           DDR buffers after the stock driver is unloaded.

Every imported symbol's MODVERSIONS CRC is checked against the generated full
Module.symvers before the build succeeds. Nothing modifies the phone's boot
firmware path at boot time; firmware is switched at runtime by controller.sh.

Typical use (on Apple Silicon Mac with Homebrew make/coreutils/flex/bison/bc/openssl@3):
    tools/build-ishtar-kmods.sh \
        --boot-img /path/to/boot.img \
        --work-dir ~/mad5-build \
        --s24-tree ~/s24-src/tree \
        --stock-ko-dir /path/to/vendor/modules
"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
PROVIDER_DIR = ROOT / 'kernel/ishtar/provider'
MHI_FIX_DIR = ROOT / 'kernel/ishtar/mhifix'
WONDER_SRC = ROOT / 'kernel/wonder'

S24_REPO = 'https://github.com/bushman74/SM-S928B-Kernel.git'
CLANG_URL = ('https://android.googlesource.com/platform/prebuilts/clang/host/'
             'darwin-x86/+archive/refs/tags/android-14.0.0_r2/clang-r450784e.tar.gz')
DEFAULT_JOBS = str(os.cpu_count() or 8)


def run(cmd, cwd=None, env=None, log=None):
    if log:
        with open(log, 'ab') as f:
            f.write(('\n$ ' + ' '.join(str(c) for c in cmd) + '\n').encode())
            f.flush()
            subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, check=True, stdout=f, stderr=subprocess.STDOUT)
    else:
        subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, check=True)


def capture(cmd, env=None):
    return subprocess.check_output([str(c) for c in cmd], env=env, text=True).strip()


def sha256(data):
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# ELF helpers (stdlib only)
# ---------------------------------------------------------------------------

def elf_sections(data):
    e_shoff = struct.unpack_from('<Q', data, 0x28)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from('<HHH', data, 0x3a)
    sh = [struct.unpack_from('<IIQQQQIIQQ', data, e_shoff + i * e_shentsize) for i in range(e_shnum)]
    shstr_off = sh[e_shstrndx][4]
    out = {}
    for s in sh:
        end = data.index(b'\0', shstr_off + s[0])
        out[data[shstr_off + s[0]:end].decode('utf-8', 'replace')] = s
    return out


def import_crcs(data):
    sec = elf_sections(data)
    raw = data[sec['__versions'][4]:sec['__versions'][4] + sec['__versions'][5]] if '__versions' in sec else b''
    out = {}
    for base in range(0, len(raw) - 63, 64):
        crc = struct.unpack_from('<Q', raw, base)[0] & 0xffffffff
        seg = raw[base + 8:base + 64]
        end = seg.index(b'\0') if b'\0' in seg else len(seg)
        nm = seg[:end].decode('utf-8', 'replace')
        if nm:
            out[nm] = crc
    return out


def modinfo_fields(data):
    sec = elf_sections(data)
    raw = data[sec['.modinfo'][4]:sec['.modinfo'][4] + sec['.modinfo'][5]] if '.modinfo' in sec else b''
    out = {}
    for f in raw.split(b'\0'):
        if b'=' in f:
            k, v = f.split(b'=', 1)
            out[k.decode('utf-8', 'replace')] = v.decode('utf-8', 'replace')
    return out


def defined_crcs(data):
    """Exported symbol CRCs from a Module.symvers or __crc_* symbols."""
    sec = elf_sections(data)
    out = {}
    if '.symtab' not in sec:
        return out
    s = sec['.symtab']
    str_off = data[s[6]][4]
    for i in range(s[5] // 24):
        st_name, st_info, _other, st_shndx, st_value, _size = struct.unpack_from('<IBBHQQ', data, s[4] + i * 24)
        end = data.index(b'\0', str_off + st_name) if st_name else str_off
        nm = data[str_off + st_name:end].decode('utf-8', 'replace')
        if nm.startswith('__crc_'):
            out[nm[len('__crc_'):]] = st_value & 0xffffffff
    return out


# ---------------------------------------------------------------------------
# Step 1: extract kernel, banner, kallsyms from boot.img
# ---------------------------------------------------------------------------

def extract_boot_kernel(boot_img, work):
    boot = Path(boot_img).read_bytes()
    if boot[:8] != b'ANDROID!':
        raise SystemExit('boot.img does not start with ANDROID! magic')
    ksize = struct.unpack_from('<I', boot, 8)[0]
    hver = struct.unpack_from('<I', boot, 40)[0]
    page_size = struct.unpack_from('<I', boot, 36)[0] if hver <= 2 else 4096
    if page_size == 0:
        page_size = 4096
    kernel = boot[page_size:page_size + ksize]
    if kernel[0x38:0x3c] != b'ARMd':
        raise SystemExit('kernel is not an uncompressed ARM64 Image (ARMd magic missing at +0x38)')
    m = re.search(rb'Linux version (\S+).*?Android \((\d+), based on (r\d+[a-z]?)\)', kernel)
    if not m:
        raise SystemExit('Linux version banner not found in kernel')
    krel = m.group(1).decode()
    clang_build = m.group(2).decode()
    clang_tag = m.group(3).decode()
    commit_m = re.search(r'-g([0-9a-f]{12})\b', krel)
    commit = commit_m.group(1) if commit_m else '6a42d5ffa908'

    kpath = work / 'boot-kernel.bin'
    kpath.write_bytes(kernel)
    names_path = work / 'kallsyms-names.txt'
    run([sys.executable, '-B', '-I', ROOT / 'tools/extract_kallsyms.py', kpath, names_path])
    # resolve_btfids/trimUnusedKsyms: build vermagic string from kernel config in Image (IKCFG_ST)
    vermagic = f'{krel} SMP preempt mod_unload modversions aarch64'
    # Extract kernel config.gz appended in Image (IKCFG_ST ... IKCFG_ED) if needed for SMP/PREEMPT
    m_cfg = re.search(b'IKCFG_ST(.*?)IKCFG_ED', kernel, re.S)
    if m_cfg:
        import gzip
        cfg = gzip.decompress(m_cfg.group(1)).decode('utf-8', 'replace')
        preempt = 'preempt ' if 'CONFIG_PREEMPT=y' in cfg or 'CONFIG_PREEMPT_NONE=n' in cfg and 'CONFIG_PREEMPT_DYNAMIC' not in cfg else ''
        flags = []
        for c in ('CONFIG_SMP=y',):
            if c in cfg:
                flags.append('SMP')
        if 'CONFIG_PREEMPT=y' in cfg:
            flags.append('preempt')
        flags.extend(['mod_unload', 'modversions', 'aarch64'])
        vermagic = krel + ' ' + ' '.join(flags)
    print(f'boot.img kernel release={krel} clang={clang_tag} build {clang_build} commit={commit}')
    return {
        'kernel_release': krel,
        'vermagic': vermagic,
        'commit': commit,
        'clang_build': clang_build,
        'clang_tag': clang_tag,
        'kallsyms': names_path,
    }


# ---------------------------------------------------------------------------
# Step 2: prepare toolchain & GKI source for macOS host tools
# ---------------------------------------------------------------------------

def ensure_toolchain(work, info):
    clang_dir = work / 'clang'
    clang_bin = clang_dir / 'bin/clang-14'
    if not clang_bin.exists():
        if sys.platform == 'darwin':
            url = CLANG_URL
        else:
            url = CLANG_URL.replace('darwin-x86', 'linux-x86')
        tgz = work / 'clang-download.tar.gz'
        print(f'downloading clang {info["clang_tag"]} ...')
        urllib.request.urlretrieve(url, tgz)
        clang_dir.mkdir(parents=True, exist_ok=True)
        with tarfile.open(tgz, 'r:gz') as tf:
            tf.extractall(clang_dir, filter='data')
        tgz.unlink()
        for p in (clang_dir / 'bin').iterdir():
            p.chmod(0o755)
    # libxml2 symlink expected by prebuilt ld.lld on macOS
    if sys.platform == 'darwin':
        lib64 = clang_dir / 'lib64'
        lib64.mkdir(exist_ok=True)
        libxml = Path('/usr/lib/libxml2.2.dylib')
        target = lib64 / 'libxml2.2.9.13.dylib'
        if libxml.exists() and not target.exists():
            target.symlink_to(libxml)
    return clang_dir


def setup_kernel(work, info, clang_dir):
    commit = info['commit']
    ksrc = work / 'kernel'
    if not (ksrc / 'Makefile').exists():
        print(f'downloading GKI source {commit} ...')
        tgz = work / f'gki-{commit}.tar.gz'
        urllib.request.urlretrieve(f'https://android.googlesource.com/kernel/common/+archive/{commit}.tar.gz', tgz)
        ksrc.mkdir(parents=True, exist_ok=True)
        with tarfile.open(tgz, 'r:gz') as tf:
            tf.extractall(ksrc, filter='data')
        tgz.unlink()

    out = work / 'out-kernel'
    out.mkdir(exist_ok=True)
    # macOS hostprogs compatibility patches (idempotent)
    mk = ksrc / 'Makefile'
    txt = mk.read_text()
    txt = txt.replace('''ifdef CONFIG_BPF
ifdef CONFIG_DEBUG_INFO_BTF
prepare: tools/bpf/resolve_btfids
endif
endif''', '''ifdef CONFIG_BPF
ifdef CONFIG_DEBUG_INFO_BTF
# External-module builds do not link vmlinux: skip resolve_btfids.
endif
endif''')
    mk.write_text(txt)

    smk = ksrc / 'scripts/Makefile'
    txt = smk.read_text()
    txt = txt.replace('subdir-$(CONFIG_SECURITY_SELINUX) += selinux', '# skip selinux host scripts for external module builds')
    txt = txt.replace('hostprogs-always-$(CONFIG_BUILDTIME_TABLE_SORT)\t\t\t+= sorttable', '# skip sorttable for external module builds')
    smk.write_text(txt)

    mph = ksrc / 'scripts/mod/modpost.h'
    txt = mph.read_text()
    if '#define uuid_t kbuild_uuid_t' not in txt:
        txt += '\n#ifdef __APPLE__\n#define uuid_t kbuild_uuid_t\n#endif\n'
        mph.write_text(txt)

    f2a = ksrc / 'scripts/mod/file2alias.c'
    txt = f2a.read_text()
    txt = txt.replace('''typedef struct {
\t__u8 b[16];
} uuid_le;
typedef struct {
\t__u8 b[16];
} uuid_t;''', '')
    anchor = '#include "../../include/linux/mod_devicetable.h"\n'
    if 'typedef struct {\n\t__u8 b[16];\n} uuid_le;' not in txt:
        txt = txt.replace(anchor, '''typedef struct {
\t__u8 b[16];
} uuid_le;
typedef struct {
\t__u8 b[16];
} uuid_t;
''' + anchor)
    f2a.write_text(txt)

    # config from phone + matching GKI defconfig
    cfg_src = None
    # Prefer boot.img embedded config if extractable, else stock config in kernel/abi/ishtar/config.boot
    repo_cfg = ROOT / 'kernel/abi/ishtar/config.boot'
    env_path = build_env_path(clang_dir)
    env = dict(os.environ, PATH=env_path)
    if sys.platform == 'darwin':
        host_flags = f'-I{PROVIDER_DIR / "macos-include"} -D_DARWIN_C_SOURCE'
        oss_inc = '/opt/homebrew/opt/openssl@3/include'
        oss_lib = '/opt/homebrew/opt/openssl@3/lib'
        if Path(oss_inc).exists():
            host_flags += f' -I{oss_inc}'
        host_ld = f'-L{oss_lib}' if Path(oss_lib).exists() else ''
        hcc, hcxx = '/usr/bin/clang', '/usr/bin/clang++'
    else:
        host_flags, host_ld, hcc, hcxx = '', '', 'gcc', 'g++'

    # A stub `pahole` reporting v1.23 so Kconfig keeps PAHOLE_HAS_SPLIT_BTF=y and
    # CONFIG_DEBUG_INFO_BTF_MODULES=y (the phone's exact config). Never run on .ko
    # files because Makefile.modfinal skips btf_ko when $(objtree)/vmlinux is absent,
    # and btf.c ignores modules with btf_data_size == 0. Keeping CONFIG_DEBUG_INFO_BTF=y
    # and CONFIG_DEBUG_INFO_BTF_MODULES=y is CRITICAL: disabling them removes
    # `btf_data_size`/`btf_data` (16 bytes) from struct module and shifts target_list,
    # exit, refcnt etc. relative to the phone kernel, causing an Oops in
    # mod_sysfs_setup->add_usage_links before init_module ever runs.
    pahole_stub = out / 'pahole-stub'
    pahole_stub.write_text('#!/bin/sh\nif [ "$1" = "--version" ]; then echo "v1.23"; fi\nexit 0\n')
    pahole_stub.chmod(0o755)
    env['PAHOLE'] = str(pahole_stub)

    # Always regenerate .config from the phone's exact config so config drift can
    # never silently produce mismatched kernel struct layouts.
    if repo_cfg.exists():
        shutil.copy(repo_cfg, out / '.config')
    else:
        run(['make', '-C', ksrc, f'O={out}', 'ARCH=arm64', 'gki_defconfig'], env=env)
    cfg = (out / '.config').read_text()
    cfg = re.sub(r'^CONFIG_UNUSED_KSYMS_WHITELIST=.*$', 'CONFIG_UNUSED_KSYMS_WHITELIST=""', cfg, flags=re.M)
    cfg = re.sub(r'^CONFIG_DEBUG_INFO_BTF_MODULES=.*\n', '', cfg, flags=re.M)
    cfg = re.sub(r'^CONFIG_MODULE_ALLOW_BTF_MISMATCH=.*\n', '', cfg, flags=re.M)
    cfg = cfg.replace('CONFIG_LOCALVERSION_AUTO=y', 'CONFIG_LOCALVERSION_AUTO=n')
    (out / '.config').write_text(cfg)

    kbuild = [
        'make', '-C', ksrc, f'O={out}', 'ARCH=arm64', 'LLVM=1', 'LLVM_IAS=1',
        f'HOSTCC={hcc}', f'HOSTCXX={hcxx}', f'KBUILD_HOSTCFLAGS={host_flags}',
        f'HOSTLDFLAGS={host_ld}', f'PAHOLE={pahole_stub}',
    ]
    run(kbuild + ['olddefconfig'], env=env, log=work / 'kernel-prepare.log')
    run(kbuild + [f'-j{DEFAULT_JOBS}', 'modules_prepare'], env=env, log=work / 'kernel-prepare.log')

    autoconf = (out / 'include/generated/autoconf.h').read_text()
    for req in ('CONFIG_DEBUG_INFO_BTF', 'CONFIG_DEBUG_INFO_BTF_MODULES'):
        if not re.search(rf'^#define {req} 1$', autoconf, re.M):
            raise RuntimeError(f'{req} not enabled in generated autoconf.h; struct module ABI would mismatch')
    # Ensure external-module Makefile rules still keep CONFIG_DEBUG_INFO_BTF_MODULES
    # enabled when building the 3 .ko packages (their Kbuild may not touch .config,
    # but pass KCFLAGS explicitly is unnecessary: autoconf.h governs).
    (out / 'Module.symvers').touch(exist_ok=True)
    krel = info['kernel_release']
    (out / 'include/config/kernel.release').write_text(krel + '\n')
    (out / 'include/generated/utsrelease.h').write_text(f'#define UTS_RELEASE "{krel}"\n')
    return ksrc, out, env, host_flags, host_ld, hcc, hcxx


def build_env_path(clang_dir):
    extra = [
        str(clang_dir / 'bin'),
        '/opt/homebrew/opt/gnu-sed/libexec/gnubin',
        '/opt/homebrew/opt/coreutils/libexec/gnubin',
        '/opt/homebrew/opt/make/libexec/gnubin',
        '/opt/homebrew/opt/flex/bin',
        '/opt/homebrew/opt/bison/bin',
        '/opt/homebrew/opt/bc/bin',
        '/opt/homebrew/bin',
        '/usr/bin', '/bin', '/usr/sbin', '/sbin',
    ]
    return ':'.join(p for p in extra if Path(p).exists()) + ':' + os.environ.get('PATH', '')


def build_full_symvers(work, ksrc, info, stock_ko_dir):
    full = work / 'Module.symvers.full'
    cmd = [
        sys.executable, '-B', ROOT / 'tools/build_symvers.py',
        '--kallsyms', info['kallsyms'],
        '--xml', ksrc / 'android/abi_gki_aarch64.xml',
        '--harvested', ROOT / 'kernel/abi/ishtar/Module.symvers',
        '--module-symvers-dir', ROOT / 'kernel/abi/ishtar',
        '--stock-ko-dir', stock_ko_dir,
        '--output', full,
    ]
    run(cmd)
    shutil.copy(full, work / 'out-kernel/Module.symvers')
    return full


# ---------------------------------------------------------------------------
# Step 3: S24 provider (qca_cld3_kiwi_v2.ko)
# ---------------------------------------------------------------------------

def ensure_s24_sources(work, s24_tree):
    """Ensure S24 qcacld-3.0, qca-wifi-host-cmn, fw-api, wonder and dataipa headers exist."""
    if s24_tree and (Path(s24_tree) / 'vendor/qcom/opensource/wlan/qcacld-3.0/Kbuild').exists():
        s24_tree = Path(s24_tree)
    else:
        s24_tree = work / 's24-src/tree'
        if not (s24_tree / 'vendor/qcom/opensource/wlan/qcacld-3.0/Kbuild').exists():
            print('sparse-cloning S24 vendor trees ...')
            s24_tree.parent.mkdir(parents=True, exist_ok=True)
            if not (s24_tree / '.git').exists():
                run(['git', 'clone', '--depth', '1', '--filter=blob:none', '--sparse', '--no-checkout', S24_REPO, s24_tree])
            run(['git', '-C', s24_tree, 'sparse-checkout', 'set',
                 'vendor/qcom/opensource/wlan/qcacld-3.0',
                 'vendor/qcom/opensource/wlan/qca-wifi-host-cmn',
                 'vendor/qcom/opensource/wlan/fw-api',
                 'vendor/qcom/opensource/wlan/wonder',
                 'vendor/qcom/opensource/wlan/platform',
                 'vendor/qcom/opensource/dataipa'])
            run(['git', '-C', s24_tree, 'checkout'])
    return s24_tree / 'vendor/qcom/opensource'


def build_provider(work, ksrc, out_k, env, stock_ko_dir, s24_tree):
    oss = ensure_s24_sources(work, s24_tree)
    staging = work / 'kiwi-ishtar'
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, exist_ok=True)
    for sub, name in (('wlan/qcacld-3.0', 'qcacld-3.0'),
                      ('wlan/qca-wifi-host-cmn', 'qca-wifi-host-cmn'),
                      ('wlan/fw-api', 'fw-api')):
        dst = staging / name
        if not dst.exists():
            shutil.copytree(oss / sub, dst, symlinks=True)
    # Also copy the s23/S24 wonder include directory referenced by Kbuild if present
    if (oss / 'wlan/wonder/include').exists():
        wdst = staging / 'wonder-include'
        if not wdst.exists():
            shutil.copytree(oss / 'wlan/wonder/include', wdst)
    for link, target in (('cmn', '../qca-wifi-host-cmn'), ('api', '../fw-api')):
        lp = staging / 'qcacld-3.0' / link
        if not lp.exists():
            lp.symlink_to(target)

    run([str(PROVIDER_DIR / 'apply-ishtar.sh'), staging], env=env)
    # Make apply-ishtar.sh executable inside staging copy if copied from repo
    compat_hdr = staging / 'qcacld-3.0/core/pld/src/ishtar_cnss_compat.h'
    assert compat_hdr.exists()

    ipa = oss / 'dataipa/drivers/platform/msm/include'
    pin = PROVIDER_DIR / 'platform-inc'
    ch = PROVIDER_DIR / 'compat-headers'
    s24w = oss / 'wlan'

    # Vendor cfg80211.ko on ishtar is built with CONFIG_NL80211_TESTMODE=y, which adds
    # testmode_cmd at offset 440 in struct cfg80211_ops and shifts every subsequent
    # callback by 16 bytes (verified against phone cfg80211.ko disassembly: start_p2p_device
    # at 648, start_nan at 776). S24 Kbuild maps CONFIG_NL80211_TESTMODE to
    # -DWLAN_NL80211_TESTMODE and -DQCA_WIFI_FTM_NL80211 via ccflags-y.
    kcflags = ' '.join([
        '-D__ANDROID_COMMON_KERNEL__', '-DNO_HDM_SUPPORT', '-DCONFIG_IPA3=1',
        '-DCONFIG_NL80211_TESTMODE', '-DWLAN_NL80211_TESTMODE', '-DQCA_WIFI_FTM_NL80211',
        f'-I{ch}', f'-I{ipa}', f'-I{ipa}/uapi',
        '-Wno-error=declaration-after-statement', '-Wno-error=macro-redefined',
        '-Wno-error=visibility', '-Wno-unused-function',
        f'-include {compat_hdr}',
        f'-I{s24w}/wonder/include',
    ])
    cmd = [
        'make', '-C', ksrc, f'O={out_k}', 'ARCH=arm64', 'LLVM=1', 'LLVM_IAS=1',
        f'M={staging}/qcacld-3.0', f'-j{DEFAULT_JOBS}', '-k', 'modules',
        f'WLAN_ROOT={staging}/qcacld-3.0',
        'MODNAME=kiwi_v2', 'CHIP_NAME=kiwi_v2', 'WLAN_CTRL_NAME=wlan',
        'CONFIG_QCA_CLD_WLAN_PROFILE=pineapple_gki_kiwi-v2',
        'CONFIG_QCA_CLD_WLAN=m', 'CONFIG_QCA_WIFI_ISOC=0', 'CONFIG_QCA_WIFI_2_0=1',
        'QCA_WIFI_FTM_NL80211=y', 'CONFIG_NL80211_TESTMODE=y',
        'CONFIG_IPA_OUT_OF_TREE=y', 'CONFIG_CNSS2_SSR_DRIVER_DUMP=n',
        'CONFIG_ENABLE_SMMU_S1_TRANSLATION=n',
        f'WLAN_PLATFORM_INC={pin}',
        f'DATA_IPA_INC={ipa}',
        f'CFLAGS_MODULE=-I{pin}',
        f'KCFLAGS={kcflags}',
    ]
    run(cmd, cwd=ksrc, env=env, log=work / 'kiwi-build.log')
    ko = staging / 'qcacld-3.0/kiwi_v2.ko'
    assert ko.exists(), f'{ko} was not produced'
    return ko, staging / 'qcacld-3.0/Module.symvers'


# ---------------------------------------------------------------------------
# Step 4 & 5: wonder.ko and mhifix.ko
# ---------------------------------------------------------------------------

def build_wonder(work, ksrc, out_k, env, provider_symvers):
    wdir = work / 'wonder-ishtar'
    if wdir.exists():
        shutil.rmtree(wdir)
    shutil.copytree(WONDER_SRC, wdir, ignore=shutil.ignore_patterns('tests', 'Kconfig', 'Makefile'))
    shutil.copy(WONDER_SRC / 'Makefile', wdir / 'Makefile')
    # obj-$(CONFIG_ANDROID_WONDER) needs CONFIG_ANDROID_WONDER=m on the command line.

    # Extract qca_s23_wonder_priv line from provider's Module.symvers
    line = None
    for l in Path(provider_symvers).read_text().splitlines():
        cols = l.split('\t')
        if len(cols) >= 2 and cols[1] == 'qca_s23_wonder_priv':
            mod = cols[2] if not cols[2].endswith('/kiwi_v2') else 'kiwi_v2'
            line = f'{cols[0]}\tqca_s23_wonder_priv\tkiwi_v2\tEXPORT_SYMBOL_GPL\t\n'
            break
    assert line, 'provider Module.symvers does not export qca_s23_wonder_priv'
    psym = work / 'provider-only.symvers'
    psym.write_text(line)

    # Phone's mac80211.ko is also built with CONFIG_NL80211_TESTMODE=y: its
    # ieee80211_testmode_cmd/dump read ops+400/ops+408 (verified in disassembly).
    # Keep struct ieee80211_ops ABI aligned when linking wonder.ko to it.
    cmd = [
        'make', '-C', ksrc, f'O={out_k}', 'ARCH=arm64', 'LLVM=1', 'LLVM_IAS=1',
        f'M={wdir}', 'CONFIG_ANDROID_WONDER=m', f'-j{DEFAULT_JOBS}',
        f'KBUILD_EXTRA_SYMBOLS={psym}', 'CONFIG_NL80211_TESTMODE=y',
        'KCFLAGS=-DCONFIG_NL80211_TESTMODE', 'modules',
    ]
    run(cmd, env=env, log=work / 'wonder-build.log')
    ko = wdir / 'wonder.ko'
    assert ko.exists(), 'wonder.ko was not produced'
    return ko


def build_mhifix(work, ksrc, out_k, env, full_symvers):
    mdir = work / 'mhifix-ishtar'
    mdir.mkdir(parents=True, exist_ok=True)
    shutil.copy(MHI_FIX_DIR / 'mhifix.c', mdir / 'mhifix.c')
    (mdir / 'Makefile').write_text('obj-m += mhifix.o\n')
    run([
        'make', '-C', ksrc, f'O={out_k}', 'ARCH=arm64', 'LLVM=1', 'LLVM_IAS=1',
        f'M={mdir}', f'-j{DEFAULT_JOBS}', 'modules',
    ], env=env, log=work / 'mhifix-build.log')
    ko = mdir / 'mhifix.ko'
    assert ko.exists(), 'mhifix.ko was not produced'
    return ko


def verify_ko(label, data, expected_vermagic, expected_modname, ground_truth):
    info = modinfo_fields(data)
    assert info.get('name') == expected_modname, (label, info.get('name'), expected_modname)
    assert info.get('vermagic') == expected_vermagic, (label, info.get('vermagic'), expected_vermagic)
    # struct module layout must match the phone kernel (BTF-verified offsets:
    # kp=0x148, num_kp=0x150, init=0x178, exit=0x378). A mismatch in e.g.
    # CONFIG_DEBUG_INFO_BTF_MODULES shifts exit by 16 bytes and causes an Oops
    # in mod_sysfs_setup->add_usage_links before module init runs.
    sec = elf_sections(data)
    this = sec['.gnu.linkonce.this_module']
    relname = '.rela.gnu.linkonce.this_module'
    assert relname in sec, f'{label}: missing {relname}'
    rs = sec[relname]
    init_off = exit_off = None
    for i in range(rs[5] // 24):
        r_off, r_info, r_add = struct.unpack_from('<QQq', data, rs[4] + i * 24)
        sym_idx = r_info >> 32
        st = sec['.symtab']
        e_shoff = struct.unpack_from('<Q', data, 0x28)[0]
        e_shentsize = struct.unpack_from('<H', data, 0x3a)[0]
        strtab_off = struct.unpack_from('<Q', data, e_shoff + st[6] * e_shentsize + 24)[0]
        str_off = strtab_off
        st_name = struct.unpack_from('<I', data, st[4] + sym_idx * 24)[0]
        end = data.index(b'\0', str_off + st_name)
        sym_nm = data[str_off + st_name:end].decode('utf-8', 'replace')
        if sym_nm == 'init_module':
            init_off = r_off
        elif sym_nm == 'cleanup_module':
            exit_off = r_off
    assert init_off == 0x178, f'{label}: struct module .init at {init_off:#x}, expected 0x178'
    assert exit_off is None or exit_off == 0x378, f'{label}: struct module .exit at {exit_off and hex(exit_off)}, expected 0x378 (config ABI mismatch)'
    crcs = import_crcs(data)
    missing = []
    mismatches = []
    for sym, crc in crcs.items():
        if sym not in ground_truth:
            missing.append(sym)
        elif crc not in ground_truth[sym]:
            mismatches.append((sym, hex(crc), [hex(x) for x in ground_truth[sym]]))
    assert not missing, f'{label} missing symbols: {missing[:20]}'
    assert not mismatches, f'{label} CRC mismatches: {mismatches[:20]}'
    print(f'OK {label}: name={info["name"]} depends={info.get("depends", "")} '
          f'imports={len(crcs)} (0 missing, 0 CRC mismatches)')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--boot-img', required=True, type=Path, help='phone boot.img (e.g. from dd of boot slot)')
    ap.add_argument('--work-dir', required=True, type=Path, help='build workspace directory')
    ap.add_argument('--stock-ko-dir', required=True, type=Path,
                    help='directory of stock vendor .ko files pulled from phone (for module symbol CRCs)')
    ap.add_argument('--s24-tree', type=Path, help='existing S24 source tree root (containing vendor/qcom/opensource)')
    ap.add_argument('--out-dir', type=Path, help='output dir for the 3 .ko files (default <work-dir>/out-kmods)')
    args = ap.parse_args()

    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    info = extract_boot_kernel(args.boot_img, work)
    clang_dir = ensure_toolchain(work, info)
    ksrc, out_k, env, host_flags, host_ld, hcc, hcxx = setup_kernel(work, info, clang_dir)
    build_full_symvers(work, ksrc, info, args.stock_ko_dir)

    prov_ko, prov_symvers = build_provider(work, ksrc, out_k, env, args.stock_ko_dir, args.s24_tree)
    wond_ko = build_wonder(work, ksrc, out_k, env, prov_symvers)
    mhi_ko = build_mhifix(work, ksrc, out_k, env, work / 'Module.symvers.full')

    # Ground-truth CRC table (module exports win over vmlinux for same name)
    gt = {}
    for line in Path(work / 'Module.symvers.full').read_text().splitlines():
        p = line.split('\t')
        gt.setdefault(p[1], set()).add(int(p[0], 16) & 0xffffffff)
    for line in Path(prov_symvers).read_text().splitlines():
        p = line.split('\t')
        if len(p) >= 2 and p[0].startswith('0x'):
            gt.setdefault(p[1], set()).add(int(p[0], 16) & 0xffffffff)

    out_dir = (args.out_dir or (work / 'out-kmods')).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    prov_dst = out_dir / 'qca_cld3_kiwi_v2.ko'
    wond_dst = out_dir / 'wonder.ko'
    mhi_dst = out_dir / 'mhifix.ko'
    # Strip DWARF debug sections before packaging (kbuild modules_install does
    # the same); symbol tables, __versions CRCs and .modinfo are preserved.
    llvm_strip = clang_dir / 'bin' / 'llvm-strip'
    if not llvm_strip.is_file():
        llvm_strip = shutil.which('llvm-strip')
    assert llvm_strip, 'llvm-strip not found'
    for src, dst in ((prov_ko, prov_dst), (wond_ko, wond_dst), (mhi_ko, mhi_dst)):
        shutil.copy(src, dst)
        subprocess.run([str(llvm_strip), '--strip-debug', str(dst)], check=True)

    vermagic = info['vermagic']
    verify_ko('qca_cld3_kiwi_v2.ko', prov_dst.read_bytes(), vermagic, 'kiwi_v2', gt)
    verify_ko('wonder.ko', wond_dst.read_bytes(), vermagic, 'wonder', gt)
    verify_ko('mhifix.ko', mhi_dst.read_bytes(), vermagic, 'mhifix', gt)
    # wonder.ko must depend on kiwi_v2 to link the provider export
    wdeps = modinfo_fields(wond_dst.read_bytes()).get('depends', '')
    assert 'kiwi_v2' in wdeps, f'wonder.ko depends={wdeps} does not include kiwi_v2'

    print('\nBuilt and CRC-verified modules in', out_dir)
    for f in (prov_dst, wond_dst, mhi_dst):
        print(f'  {sha256(f.read_bytes())}  {f.name}')
    print('  expected vermagic:', vermagic)


if __name__ == '__main__':
    main()
