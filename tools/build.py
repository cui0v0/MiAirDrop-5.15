#!/usr/bin/env python3
"""Build the Qualcomm 5.15 (SM8550/kalama, kiwi_v2) MiAirDrop KernelSU module."""

import argparse
import hashlib
from io import BytesIO
import os
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / 'module'
ENGINE = ROOT / 'xos_engine'
BRIDGE = ROOT / 'xos_bridge'
WONDER = ROOT / 'kernel/wonder'
MODULE_VERSION = '2026.12.29.3'
MODULE_ID = 'miairdrop'
FIRMWARE_DIR = f'/data/adb/modules/{MODULE_ID}/firmware/'
NDK_VERSION = '30.0.16138531'
TARGET = '--target=aarch64-linux-android35'
STATIC_MODULE_FILES = ('boot-completed.sh', 'check-version.awk', 'controller.sh', 'customize.sh',
                       'firmware_sepolicy.rule', 'post-fs-data.sh', 'profile.sh', 'service.sh')
MODULE_FILES = (*STATIC_MODULE_FILES, 'config.sh')
BINS = ('bin/xos_bridge',)
PLACEHOLDER_TOKEN = '0' * 16
NAME = r'[A-Za-z0-9_.-]+'
DIR = r'/[A-Za-z0-9_.+-]+(/[A-Za-z0-9_.+-]+)*'
# Every value is constrained so it stays safe where a script expands it unquoted,
# passes it to grep, or turns it into a C string literal.
PROFILE_RULES = {
    'PROFILE_NAME': r'[a-z0-9_]+',
    'PROFILE_SUMMARY': r'[^"\x00-\x1f]+',
    'PLATFORM_PROPS': r'[A-Za-z0-9_.=-]+( [A-Za-z0-9_.=-]+)*',
    'KERNEL_SERIES': r'[0-9]+[.][0-9]+',
    'KERNEL_RELEASE': r'[0-9A-Za-z.+_-]*',
    'DRIVER_MODULE': r'[A-Za-z0-9_]+',
    'DRIVER_KO': r'[A-Za-z0-9_]+[.]ko',
    'DRIVER_PARAMS': r'[A-Za-z0-9_=.,-]+( [A-Za-z0-9_=.,-]+)*',
    'DRIVER_PARAM_CHECK': r'[A-Za-z0-9_]+',
    'FW_TOKEN': r'[0-9a-f]{16}',
    'FW_SUBDIR': rf'({NAME}(/{NAME})*)?',
    'FW_FILE': NAME,
    'FW_BUILD_ID': r'[0-9A-Za-z._-]*',
    'FW_SEARCH_DIRS': rf'({DIR}(,{DIR})*)?',
    'INI_REL': rf'wlan/qca_cld/{NAME}',
    'WIFI_HAL_SERVICE': NAME,
    'WPA_SERVICE': NAME,
    'KERNEL_VERMAGIC': r'[ -~]*',
    'PROFILE_UNVERIFIED': r'([A-Z][A-Z0-9_]*( [A-Z][A-Z0-9_]*)*)?',
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def version_code(version):
    match = re.fullmatch(r'([0-9]{4})\.([0-9]{2})\.([0-9]{2})\.([0-9]{1,2})', version)
    if not match:
        raise ValueError('version must be YYYY.MM.DD.N with a build number below 100')
    year, month, day, build = match.groups()
    return f'{year}{month}{day}{int(build):02d}'


def load_profile(path=None):
    """Read the shell-style device profile (one KEY=value per line) without executing it."""
    source = Path(path) if path else MODULE / 'profile.sh'
    profile = {}
    for number, line in enumerate(source.read_text(encoding='utf-8').splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        match = re.fullmatch(r'([A-Z][A-Z0-9_]*)=(.*)', line)
        if not match or match.group(1) in profile:
            raise ValueError(f'{source}:{number}: expected one KEY=value assignment')
        value = match.group(2)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in '\'"':
            value = value[1:-1]
        profile[match.group(1)] = value
    return profile


def validate_profile(profile, for_package=False, allow_unverified=False):
    """Check the profile against PROFILE_RULES, and against packaging requirements."""
    missing = [key for key in PROFILE_RULES if key not in profile]
    if missing:
        raise ValueError('profile is missing: ' + ', '.join(missing))
    for key, pattern in PROFILE_RULES.items():
        if not re.fullmatch(pattern, profile[key]):
            raise ValueError(f'profile {key} has an unsupported value: {profile[key]!r}')
    for key in ('FW_SUBDIR', 'FW_FILE', 'INI_REL'):
        if any(part in ('.', '..') for part in profile[key].split('/')):
            raise ValueError(f'profile {key} must not contain . or .. path segments')
    if any(part in ('.', '..') for entry in profile['FW_SEARCH_DIRS'].split(',')
           for part in entry.split('/')):
        raise ValueError('profile FW_SEARCH_DIRS must not contain . or .. path segments')
    if not for_package:
        return
    if not profile['KERNEL_VERMAGIC']:
        raise ValueError('profile KERNEL_VERMAGIC must be filled in before packaging')
    if profile['FW_TOKEN'] == PLACEHOLDER_TOKEN:
        raise ValueError('profile FW_TOKEN is still the placeholder; '
                         'use the first 16 hex digits of the firmware SHA-256')
    if not profile['KERNEL_VERMAGIC'].startswith(profile['KERNEL_SERIES'] + '.'):
        raise ValueError('profile KERNEL_VERMAGIC does not belong to KERNEL_SERIES')
    if profile['PROFILE_UNVERIFIED'] and not allow_unverified:
        raise ValueError('profile fields are still unverified on the device: '
                         + profile['PROFILE_UNVERIFIED'] + ' (pass --allow-unverified to package anyway)')


def firmware_path(profile):
    """Path of the firmware image inside the blobs directory and the ZIP."""
    return '/'.join(part for part in ('firmware', profile['FW_TOKEN'], profile['FW_SUBDIR'],
                                      profile['FW_FILE']) if part)


def render(template, **values):
    text = (MODULE / template).read_text(encoding='utf-8')
    for key, value in values.items():
        text = text.replace(f'@{key}@', value)
    if re.search(r'@[A-Z_]+@', text):
        raise ValueError(f'{template} still contains an unresolved placeholder')
    return text.encode('utf-8')


def module_files(profile, digest, source=None):
    """Module files for a ZIP or a host test run: the static ones plus the rendered ones."""
    files = {name: (MODULE / name).read_bytes() for name in STATIC_MODULE_FILES}
    if source is not None:
        files['profile.sh'] = Path(source).read_bytes()
    files['config.sh'] = render('config.sh.in', FW_SHA256=digest)
    return files


def find_firmware_blobs(blobs_dir, profile):
    """Locate amss20.bin in common --blobs layouts and verify its FW_TOKEN prefix."""
    rel = profile['FW_SUBDIR'] + '/' if profile['FW_SUBDIR'] else ''
    candidates = [
        Path(blobs_dir) / firmware_path(profile),
        Path(blobs_dir) / 'firmware' / profile['FW_TOKEN'] / f"{rel}{profile['FW_FILE']}",
        Path(blobs_dir) / profile['FW_TOKEN'] / f"{rel}{profile['FW_FILE']}",
        Path(blobs_dir) / 'firmware' / profile['FW_FILE'],
        Path(blobs_dir) / profile['FW_FILE'],
    ]
    for candidate in candidates:
        if candidate.is_file():
            data = candidate.read_bytes()
            if not sha(data).startswith(profile['FW_TOKEN']):
                raise ValueError(f'{candidate} SHA-256 does not start with profile FW_TOKEN '
                                 f"{profile['FW_TOKEN']}")
            return data, candidate
    raise FileNotFoundError('firmware not found; checked: ' + ', '.join(str(c) for c in candidates))


def find_ndk(explicit):
    windows_sdk = Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData/Local')) / 'Android/Sdk'
    sdks = (os.environ.get('ANDROID_HOME'), os.environ.get('ANDROID_SDK_ROOT'),
            Path.home() / 'Library/Android/sdk', Path.home() / 'Android/Sdk', windows_sdk)
    candidates = (explicit, os.environ.get('ANDROID_NDK_HOME'),
                  *(Path(sdk) / 'ndk' / NDK_VERSION for sdk in sdks if sdk))
    for candidate in candidates:
        if candidate and (Path(candidate) / 'build/cmake/android.toolchain.cmake').is_file():
            return Path(candidate).resolve()
    sys.exit(f'Android NDK not found; pass --ndk, or install NDK {NDK_VERSION} into the Android SDK')


def ndk_bin(ndk):
    host = {'Darwin': 'darwin-x86_64', 'Linux': 'linux-x86_64', 'Windows': 'windows-x86_64'}[platform.system()]
    return ndk / 'toolchains/llvm/prebuilt' / host / 'bin'


def ndk_program(bin_dir, name):
    return bin_dir / (name + '.exe' if os.name == 'nt' else name)


def vermagic_tail(profile):
    """With CONFIG_MODVERSIONS, Linux ignores the kernel release in vermagic (same_magic)."""
    value = profile['KERNEL_VERMAGIC']
    parts = value.split(' ', 1)
    return parts[1] if len(parts) == 2 and parts[0][0].isdigit() else value


class ElfImage:
    """Minimal 64-bit little-endian ELF reader using only the standard library."""

    def __init__(self, data):
        assert data[:4] == b'\x7fELF' and data[4] == 2 and data[5] == 1, 'not a 64-bit LE ELF'
        self.data = data
        self.e_type, self.e_machine = struct.unpack_from('<HH', data, 16)
        e_shoff = struct.unpack_from('<Q', data, 40)[0]
        e_shentsize, e_shnum, e_shstrndx = struct.unpack_from('<HHH', data, 58)
        self.shdrs = [struct.unpack_from('<IIQQQQIIQQ', data, e_shoff + i * e_shentsize)
                      for i in range(e_shnum)]
        shstr_off = self.shdrs[e_shstrndx][4]
        self.sections = {}
        for s in self.shdrs:
            end = data.index(b'\0', shstr_off + s[0])
            self.sections[data[shstr_off + s[0]:end].decode('utf-8', 'replace')] = s
        e_phoff = struct.unpack_from('<Q', data, 32)[0]
        e_phentsize, e_phnum = struct.unpack_from('<HH', data, 54)
        self.phdrs = [struct.unpack_from('<IIQQQQQQ', data, e_phoff + i * e_phentsize)
                      for i in range(e_phnum)]
        self.vaddr_off = None
        for p in self.phdrs:
            if p[0] == 1 and p[3] <= 0 and p[4] >= 0:  # PT_LOAD
                self.vaddr_off = (p[2], p[4])  # (p_offset, p_vaddr)

    def section_data(self, name):
        s = self.sections.get(name)
        return self.data[s[4]:s[4] + s[5]] if s else b''

    def vaddr_to_offset(self, vaddr):
        if self.vaddr_off is not None:
            off, base_vaddr = self.vaddr_off
            # ET_REL sections: map via sh_addr using sh_offset
        for s in self.shdrs:
            if s[3] and s[3] <= vaddr < s[3] + s[5] and s[1] != 8:  # SHT_NOBITS = 8
                return s[4] + (vaddr - s[3])
        return vaddr

    def symbols(self):
        """Yield (name, st_info, st_shndx, st_value)."""
        symtab = self.sections.get('.symtab')
        if not symtab:
            return
        strtab_off = self.shdrs[symtab[6]][4]
        count = symtab[5] // 24
        for i in range(count):
            base = symtab[4] + i * 24
            st_name, st_info, _other, st_shndx, st_value, _size = struct.unpack_from('<IBBHQQ', self.data, base)
            end = self.data.index(b'\0', strtab_off + st_name) if st_name else strtab_off
            name = self.data[strtab_off + st_name:end].decode('utf-8', 'replace')
            yield name, st_info, st_shndx, st_value


def modversion_crcs(data):
    """Read {symbol: crc32} from a module's __versions section (64-byte entries)."""
    elf = ElfImage(data)
    raw = elf.section_data('__versions')
    crcs = {}
    for base in range(0, len(raw) - 63, 64):
        crc = struct.unpack_from('<Q', raw, base)[0] & 0xffffffff
        end = raw.index(b'\0', base + 8, base + 64) if b'\0' in raw[base + 8:base + 64] else base + 64
        name = raw[base + 8:end].decode('utf-8', 'replace')
        if name:
            crcs[name] = crc
    return crcs


def validate_elf(name, data, profile):
    elf = ElfImage(data)
    assert elf.e_machine == 183, name  # EM_AARCH64
    if name.endswith('.ko'):
        assert elf.e_type == 1, name  # ET_REL
        fields = elf.section_data('.modinfo').split(b'\0')
        suffix = (' ' + vermagic_tail(profile)).encode()
        assert any(f.startswith(b'vermagic=') and f.endswith(suffix) for f in fields), name
        mod_name = next((f[5:].decode() for f in fields if f.startswith(b'name=')), None)
        depends = next((f[8:].decode() for f in fields if f.startswith(b'depends=')), '')
        deps = set(depends.split(',')) - {''}
        assert mod_name and f'name={mod_name}'.encode() in fields, name
        if name == 'kmod/' + profile['DRIVER_KO']:
            assert mod_name == profile['DRIVER_MODULE'], (name, mod_name)
            assert b'parmtype=prealloc_disabled:bool' in fields, name
            assert b'parmtype=qdf_log_dump_at_kernel_enable:bool' in fields, name
            assert {'cnss2', 'ipa_fmwk'} <= deps, (name, deps)
        elif name == 'kmod/wonder.ko':
            assert mod_name == 'wonder' and profile['DRIVER_MODULE'] in deps, (name, deps)
        elif name == 'kmod/mhifix.ko':
            assert mod_name == 'mhifix' and 'cnss2' in deps, (name, deps)
    if name == 'bin/xos_bridge':
        assert elf.e_type == 3, name  # ET_DYN
        assert b'built-in AWDL engine\0' in data and b'tcp_unicast\0' in data
        dynamic = elf.section_data('.dynamic')
        needed = set()
        strtab = elf.section_data('.dynstr')
        for off in range(0, len(dynamic) - 15, 16):
            tag, val = struct.unpack_from('<qQ', dynamic, off)
            if tag == 0:
                break
            if tag == 1:  # DT_NEEDED
                end = strtab.index(b'\0', val)
                needed.add(strtab[val:end].decode('utf-8'))
        assert needed == {'libbinder_ndk.so', 'liblog.so', 'libdl.so', 'libm.so', 'libc.so'}, needed


def build_xos_bridge(bin_dir, work, out):
    includes = [ENGINE / name for name in ('owl', 'radiotap', 'libev', 'android')]
    sources = (sorted((ENGINE / 'owl').glob('*.c')) + [ENGINE / 'radiotap/radiotap.c', ENGINE / 'libev/ev.c']
               + sorted((ENGINE / 'android').glob('*.c')))
    flags = ['-O2', '-Wall', '-fstack-protector-strong', f'-ffile-prefix-map={ROOT}/=',
             *[f'-I{path}' for path in (*includes, WONDER)],
             '-DEV_STANDALONE=1', '-DEV_USE_EPOLL=1', '-DEV_USE_POLL=1', '-DEV_USE_SELECT=0',
             '-DEV_USE_INOTIFY=0', '-DEV_USE_SIGNALFD=0', '-DEV_USE_EVENTFD=1', '-DEV_USE_MONOTONIC=1',
             '-DEV_USE_CLOCK_SYSCALL=0', '-DEV_USE_NANOSLEEP=1', '-DEV_USE_LINUXAIO=0',
             '-DEV_USE_IOURING=0', '-DEV_USE_TIMERFD=0', '-DHAVE_CLOCK_GETTIME=1',
             '-Wno-comment', '-Wno-extern-initializer', '-Wno-unused-value', '-Wno-address-of-packed-member',
             f'-ffile-prefix-map={ENGINE}/=xos_engine/']
    objects = []
    for source in sources:
        obj = work / f'{source.parent.name}_{source.stem}.o'
        libev_flags = ['-Wno-bitwise-op-parentheses', '-Wno-unused-function'] if source.parent.name == 'libev' else []
        subprocess.run([ndk_program(bin_dir, 'clang'), TARGET, *flags, *libev_flags, '-c', source, '-o', obj], check=True)
        objects.append(obj)
    bridge_sources = sorted(path for path in BRIDGE.glob('*.cpp') if not path.name.startswith('test_'))
    subprocess.run([ndk_program(bin_dir, 'clang++'), TARGET, '-std=c++17', '-O2', '-Wall', '-Wextra', '-Werror',
                    '-fstack-protector-strong', '-static-libstdc++', '-Wl,-z,relro,-z,now', '-Wl,--strip-all',
                    f'-ffile-prefix-map={ROOT}/=', f'-I{BRIDGE / "include"}', f'-I{ENGINE / "android"}',
                    *bridge_sources, *objects, '-lbinder_ndk', '-llog', '-ldl', '-o', out], check=True)


def build_tx_amsdu_replay(bin_dir):
    owl = ENGINE / 'owl'
    output = ROOT / 'out/tx-amsdu-replay'
    output.parent.mkdir(exist_ok=True)
    subprocess.run([ndk_program(bin_dir, 'clang'), TARGET, '-O2', '-Wall', '-Wextra', '-Wno-extern-initializer',
                    '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
                    *[f'-I{path}' for path in (owl, ENGINE / 'android', ENGINE / 'libev', ENGINE / 'radiotap', WONDER)],
                    ROOT / 'tools/test-tx-amsdu.c', ENGINE / 'android/station.c',
                    *[owl / f'{name}.c' for name in ('tx', 'rx', 'wire', 'state', 'crc32')], '-o', output], check=True)
    print(output)


def host_tests():
    cxx = shutil.which('g++') or shutil.which('clang++') or sys.exit('g++ or clang++ is needed for host tests')
    flags = ['-std=c++17', '-O1', '-Wall', '-Wextra', '-Werror', '-pthread', f'-I{BRIDGE / "include"}']
    with TemporaryDirectory() as directory:
        for component, test in (('session.cpp', 'test_session.cpp'), ('wonder_codec.cpp', 'test_wonder_codec.cpp')):
            exe = Path(directory) / (Path(test).stem + ('.exe' if os.name == 'nt' else ''))
            subprocess.run([cxx, *flags, BRIDGE / component, BRIDGE / test, '-o', exe], check=True)
            subprocess.run([exe], check=True)
    for script in ('verify_wonder_xiaomi.py', 'verify_wonder_station_consumer.py'):
        subprocess.run([sys.executable, '-B', WONDER / 'tests' / script], check=True)
    subprocess.run([sys.executable, '-B', ROOT / 'tools/verify.py', '--test-only'], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', default=MODULE_VERSION, help='module version, YYYY.MM.DD.N')
    parser.add_argument('--kmods', type=Path,
                        help='directory with kiwi_v2 driver (DRIVER_KO), wonder.ko and mhifix.ko')
    parser.add_argument('--blobs', type=Path, help='directory containing amss20.bin (see blobs/README.md)')
    parser.add_argument('--profile', type=Path, help='device profile to package instead of module/profile.sh')
    parser.add_argument('--allow-unverified', action='store_true',
                        help='package although PROFILE_UNVERIFIED still lists fields')
    parser.add_argument('--ndk', type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--test-only', action='store_true')
    mode.add_argument('--build-tx-amsdu-replay', action='store_true', help='build the ARM64 frame replay executable')
    parser.add_argument('--skip-tests', action='store_true')
    args = parser.parse_args()
    if args.build_tx_amsdu_replay:
        build_tx_amsdu_replay(ndk_bin(find_ndk(args.ndk)))
        return
    if args.test_only or not args.skip_tests:
        host_tests()
    if args.test_only:
        return
    if not (args.kmods and args.blobs):
        parser.error('--kmods and --blobs are required to build the ZIP')
    try:
        code = version_code(args.version)
        profile = load_profile(args.profile)
        validate_profile(profile, for_package=True, allow_unverified=args.allow_unverified)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    image = firmware_path(profile)
    try:
        firmware, fw_src = find_firmware_blobs(args.blobs, profile)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(f'firmware: {fw_src} (sha256 {sha(firmware)})')
    files = module_files(profile, sha(firmware), source=args.profile)
    files[image] = firmware
    for name in (profile['DRIVER_KO'], 'wonder.ko', 'mhifix.ko'):
        data = (args.kmods / name).read_bytes()
        validate_elf(f'kmod/{name}', data, profile)
        files[f'kmod/{name}'] = data

    bin_dir = ndk_bin(find_ndk(args.ndk))
    with TemporaryDirectory(prefix='miairdrop-build-') as directory:
        work = Path(directory)
        bridge = work / 'xos_bridge'
        build_xos_bridge(bin_dir, work, bridge)
        files['bin/xos_bridge'] = bridge.read_bytes()
    for name in BINS:
        validate_elf(name, files[name], profile)
    template = (MODULE / 'module.prop.in').read_text(encoding='utf-8')
    files['module.prop'] = render('module.prop.in', VERSION=args.version, VERSION_CODE=code,
                                  SUMMARY=profile['PROFILE_SUMMARY'])
    assert all(b'\r' not in files[name] for name in (*MODULE_FILES, 'module.prop'))

    output = ROOT / 'out'
    output.mkdir(exist_ok=True)
    package = output / f'MiAirDrop-{args.version}.zip'
    with ZipFile(package, 'w', ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in sorted(files.items()):
            entry = ZipInfo(name, (2026, 11, 2, 0, 0, 0))
            entry.create_system = 3
            mode = 0o755 if name.endswith('.sh') or name in BINS else 0o644
            entry.external_attr = (0o100000 | mode) << 16
            entry.compress_type = ZIP_DEFLATED
            archive.writestr(entry, data, compresslevel=9)
    print(f'{sha(package.read_bytes())}  {package}')


if __name__ == '__main__':
    main()
