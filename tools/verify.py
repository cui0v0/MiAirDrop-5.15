"""Check the 5.15 module on the host without an Android device."""
import argparse
import hashlib
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import zipfile
from build import (BINS, FIRMWARE_DIR, MODULE, MODULE_FILES, MODULE_VERSION, ROOT,
                   firmware_path, load_profile, module_files, sha, validate_elf, validate_profile, version_code)


def host_cc():
    return shutil.which('gcc') or shutil.which('clang') or 'cc'


def shell_sha256sum_prelude():
    """Provide sha256sum on hosts (e.g. stock macOS) that only ship shasum."""
    if shutil.which('sha256sum'):
        return ''
    return ('sha256sum() { shasum -a 256 "$@"; }\n'
            'cut() { command cut "$@"; }\n')


def write_file(root, name, data):
    target = Path(root, name)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data if isinstance(data, bytes) else data.encode('utf-8'))


def install_config(root, files, *overrides):
    """Stage the profile and config a module script sources, followed by test overrides."""
    write_file(root, 'profile.sh', files['profile.sh'])
    write_file(root, 'config.sh', files['config.sh'] + ''.join(f'\n{line}\n' for line in overrides).encode('utf-8'))


def run_sh(directory, script, filename=None):
    if filename is not None:
        Path(directory, filename).write_text(script, encoding='utf-8')
        return subprocess.run([shutil.which('sh'), f'./{filename}'], cwd=directory,
                              text=True, encoding='utf-8', capture_output=True)
    return subprocess.run([shutil.which('sh'), '-s'], input=script, cwd=directory,
                          text=True, encoding='utf-8', capture_output=True)


def verify_install(files, profile):
    customize = files['customize.sh'].decode('utf-8')
    harness = r'''
KSU=true
MODPATH=$PWD
abort() { printf '%s\n' "$*" >&2; exit 1; }
ui_print() { printf '%s\n' "$*"; }
getprop() {
    value=$(printf '%s\n' "$TEST_PROPS" | awk -F= -v key="$1" \
        '$1 == key { print substr($0, length(key) + 2); found=1; exit } END { exit !found }') ||
        { printf 'UNEXPECTED_QUERY %s\n' "$1" >&2; return 99; }
    printf '%s\n' "$value"
}
uname() {
    [ "$1" = -r ] || { printf 'UNEXPECTED_QUERY\n' >&2; return 99; }
    printf '%s\n' "$TEST_KERNEL"
}
dumpsys() {
    [ "$TARGET_SDK" != invalid ] || return 1
    case "$DUMPSYS_FORMAT" in
        sameline)
            printf 'Packages:\n  Package [com.miui.mishare.connectivity] (abc):\n    versionCode=%s targetSdk=%s minSdk=28\n' "$TEST_VERSION_CODE" "$TARGET_SDK"
            ;;
        targetSdkVersion)
            printf 'Packages:\n  versionCode=%s targetSdkVersion=%s\n' "$TEST_VERSION_CODE" "$TARGET_SDK"
            ;;
        bracket)
            printf 'Packages:\n    versionCode=%s targetSdk=%s\n' "$TEST_VERSION_CODE" "$TARGET_SDK"
            ;;
        hidden)
            printf 'Hidden system packages:\n  versionCode=99999 targetSdk=36\n'
            ;;
        *)
            printf 'Packages:\n  versionCode=%s\n  targetSdk=%s\n' "$TEST_VERSION_CODE" "$TARGET_SDK"
            ;;
    esac
}
ksud() { return 0; }
set_perm() { printf '%s\n' "$*" >>permissions.log; }
set_perm_recursive() { printf '%s\n' "$*" >>permissions.log; }
pm() { printf '%s\n' "$*" >>pm.log; return "$GRANT_RC"; }
'''
    good = dict(item.split('=', 1) for item in profile['PLATFORM_PROPS'].split())
    series = profile['KERNEL_SERIES']
    release = profile['KERNEL_RELEASE']
    firmware_rule = files['firmware_sepolicy.rule'].decode('utf-8')
    scenarios = []

    def add(props=good, kernel=None, driver=True, loadable=True, grant_rc=0,
            version_code='50404', target_sdk='36', allowed=True, pin_release='', dump_format='sameline'):
        resolved_kernel = (release or f'{series}.197-android13-8-abcdef') if kernel is None else kernel
        scenarios.append((props, resolved_kernel,
                          driver, loadable, grant_rc, version_code, target_sdk, allowed, pin_release, dump_format))

    for kernel in (f'{series}.0', f'{series}.41', f'{series}.197-android13-8-gb9cc6ec16bc8-ab1',
                   f'{series}.200+', f'{series}.200-android17'):
        add(kernel=kernel, allowed=not release or kernel == release)
    for kernel in ('', '6.12.69', '6.1.75', f'{series}0.1', series, f'{series}.x', f'{series}.41abc', f'{series}.41.1'):
        add(kernel=kernel, allowed=False)
    # Pinning KERNEL_RELEASE narrows the accepted kernel to that exact string.
    add(kernel=f'{series}.99-pinned', pin_release=f'{series}.99-pinned', allowed=True)
    add(kernel=f'{series}.100-pinned', pin_release=f'{series}.99-pinned', allowed=False)
    # Minimum version check only: current floor and future Xiaomi updates pass.
    for vc, ok in (('50403', False), ('50404', True), ('60000', True), ('99999', True)):
        add(version_code=vc, allowed=ok)
    for sdk in ('34', '36', '28'):
        add(target_sdk=sdk, allowed=True)
    add(target_sdk='invalid', allowed=False)
    add(target_sdk='abc', allowed=False)
    for dfmt in ('sameline', 'split', 'targetSdkVersion', 'bracket', 'hidden'):
        add(version_code='50501', target_sdk='36', dump_format=dfmt, allowed=(dfmt != 'hidden'))
        add(version_code='50403', target_sdk='36', dump_format=dfmt, allowed=False)
    add(grant_rc=1, allowed=True)
    add(driver=False, allowed=False)
    add(loadable=False, allowed=False)
    wrong_hw = dict(good)
    wrong_hw['ro.hardware'] = 'mt6985'
    for key, value in good.items():
        add(props=dict(good, **{key: ''}), allowed=False)
        add(props=dict(good, **{key: value + '-extra'}), allowed=False)
    add(props=wrong_hw, allowed=False)
    for props, kernel, driver, loadable, grant_rc, version_code, target_sdk, allowed, pin_release, dump_format in scenarios:
        test_props_dict = dict(props)
        if 'ro.hardware' not in test_props_dict:
            test_props_dict['ro.hardware'] = 'qcom'
        with TemporaryDirectory() as directory:
            root = Path(directory)
            write_file(root, 'disable', '')  # installer must remove a prior disable marker
            write_file(root, 'arm', 'stale\n')
            write_file(root, 'state/attempted', 'stale\n')
            write_file(root, 'firmware_sepolicy.rule', firmware_rule)
            install_config(root, files, f'KERNEL_RELEASE={pin_release}')
            write_file(root, 'check-version.awk', files['check-version.awk'])
            if driver:
                (root / profile['DRIVER_MODULE']).mkdir()
            write_file(root, 'proc_modules',
                       f"{profile['DRIVER_MODULE']} 4096 0 - Live 0x0000000000000000\n" if loadable else '')
            test_props = '\n'.join(f'{k}={v}' for k, v in test_props_dict.items())
            script = (harness + f"\nTEST_PROPS='{test_props}'\nTEST_KERNEL='{kernel}'\n"
                      f"GRANT_RC={grant_rc}\nTEST_VERSION_CODE='{version_code}'\nTARGET_SDK='{target_sdk}'\n"
                      f"DUMPSYS_FORMAT='{dump_format}'\n"
                      + customize.replace('/system/bin/', '').replace('/data/adb/ksud', 'ksud')
                      .replace('/proc/modules', './proc_modules').replace('/sys/module/', './'))
            result = run_sh(directory, script)
            case = (props, kernel, driver, loadable, grant_rc, version_code, target_sdk, allowed, pin_release, dump_format)
            expected_rc = grant_rc if allowed else 1
            assert result.returncode == expected_rc, (case, result.returncode, result.stdout, result.stderr)
            assert 'UNEXPECTED_QUERY' not in result.stderr, result.stderr
            succeeded = allowed and grant_rc == 0
            assert ('安装完成，重启后将自动启用' in result.stdout) == succeeded, (case, result.stdout)
            assert 'su -c' not in result.stdout, (case, result.stdout)
            assert (root / 'sepolicy.rule').exists() == (allowed), (case, result.stdout, result.stderr)
            # sepolicy.rule is written before pm grant, so only assert its content on success.
            if succeeded:
                assert (root / 'sepolicy.rule').read_text() == (
                    'allow platform_app default_android_service service_manager find\n'
                    f'allow platform_app_{target_sdk} default_android_service service_manager find\n'
                    + firmware_rule)
                assert f'platform_app_{target_sdk} ' in (root / 'sepolicy.rule').read_text()
                assert 'permissions.log' and (root / 'permissions.log').exists()
                assert 'android.permission.NETWORK_FACTORY' in (root / 'pm.log').read_text()
            # Installer arms the first boot itself; disable/attempted are cleared.
            if succeeded:
                for marker in ('disable', 'state/attempted'):
                    assert not (root / marker).exists(), (case, marker)
                assert (root / 'arm').read_text() == '', (case, (root / 'arm').read_text())
            # Stock firmware path is never touched during install.
            assert 'firmware_class/parameters/path' not in customize.replace(
                'cat /sys/module/firmware_class/parameters/path', '')
            assert 'fw_select' not in customize and 'preinit' not in customize
            assert 'su -c' not in customize and '手动启用' not in customize
            # Never hardcode platform_app_36 or ro.product.device in installer logic.
            assert 'platform_app_36' not in customize and 'ro.product.device' not in customize


def verify_check_version_awk(awk_bytes):
    fixtures = [
        ('Packages:\n    versionCode=50501 targetSdk=36\n', True),
        ('Packages:\n    versionCode=50501 minSdk=28 targetSdk=36\n', True),
        ('Packages:\n    versionCode=50404\n    targetSdk=36\n', True),
        ('Packages:\n    versionCode=50403 targetSdk=36\n', False),
        ('Hidden system packages:\n  versionCode=99999 targetSdk=36\n', False),
        ('Packages:\n  versionName=5.5.1\n', False),
    ]
    for text, expected in fixtures:
        with TemporaryDirectory() as directory:
            f = Path(directory, 'check-version.awk')
            f.write_bytes(awk_bytes)
            r = subprocess.run(['awk', '-v', 'minimum=50404', '-f', str(f)], input=text,
                               text=True, capture_output=True)
            assert (r.returncode == 0) == expected, (text, r.returncode)


def verify_provider_load(controller, profile):
    flat = controller.replace('\\\n', ' ')
    loads = [line.strip() for line in flat.splitlines()
             if line.strip().startswith('/system/bin/insmod "$MODDIR/kmod/$DRIVER_KO"')]
    assert loads == ['/system/bin/insmod "$MODDIR/kmod/$DRIVER_KO" $DRIVER_PARAMS'], loads
    assert set(profile['DRIVER_PARAMS'].split()) == {'prealloc_disabled=1', 'qdf_log_dump_at_kernel_enable=1',
                                                     'wonder_dual_sta=1'}
    # Dual-WLAN adaptation lives in the kernel provider layer, is opt-in through a
    # module param and must stay inert (default 0) for single-STA boots.
    apply = (ROOT / 'kernel/ishtar/provider/apply-ishtar.sh').read_text(encoding='utf-8')
    assert 'module_param(wonder_dual_sta, bool, 0644);' in apply
    assert 'sta_cnt == 2 && !wonder_dual_sta &&' in apply
    assert 'sta_cnt > 2 ||' in apply
    assert 'ishtar: unpopulated SAP+PASSTHRU PCL' in apply
    assert "mode == PM_PASSTHRU_MODE && pcl == PM_MAX_PCL_TYPE" in apply
    # Wonder AST peer override + rate adaptation switch (wxx 878154c port).
    assert 'static bool wonder_ast_override = true;' in apply
    assert 'module_param(wonder_ast_override, bool, 0644);' in apply
    assert 'module_param_cb(wonder_ast_overrides' in apply
    assert 'static bool wonder_rate_adaptation;' in apply
    assert 'module_param(wonder_rate_adaptation, bool, 0644);' in apply
    assert '!READ_ONCE(wonder_rate_adaptation)' in apply
    assert 'firmware rate adaptation nss' in apply
    assert 'dp_tx_wonder_peer_ast' in apply
    assert 'ast_hash: HW AST hash for link peers' in apply
    assert 'Initialize the link AST before making peer_id visible to TX.' in apply
    assert profile['DRIVER_MODULE'] == 'kiwi_v2'
    assert '/system/bin/rmmod "$DRIVER_MODULE"' in controller
    quiet = controller[controller.index('phase=QUIET_WLAN'):]
    rmmod_pos = quiet.index('/system/bin/rmmod "$DRIVER_MODULE"')
    assert '\nensure_ipa_fmwk\n' in quiet and quiet.index('\nensure_ipa_fmwk\n') < rmmod_pos
    consumer = controller[controller.index('phase=LOAD_CONSUMER'):]
    w_insmod_pos = consumer.index('/system/bin/insmod "$MODDIR/kmod/wonder.ko"')
    assert '\nensure_mac80211\n' in consumer and consumer.index('\nensure_mac80211\n') < w_insmod_pos
    assert '/system/bin/insmod "$MODDIR/kmod/wonder.ko" $WONDER_PARAMS' in controller
    assert "'MIAIRDROP_MHIFIX_OK mode=report'" in controller
    assert "'MIAIRDROP_MHIFIX_OK mode=freed'" in controller
    assert '"$MODDIR/bin/xos_bridge" --probe "$XOS_ENGINE"' in controller
    assert '"$MODDIR/bin/xos_bridge" --serve "$XOS_ENGINE" "$mishare_uid" &\n' in controller
    # Firmware class path is switched only at runtime (comma-separated, not colon).
    assert "printf '%s,%s' \"$fw_root\" \"$FW_SEARCH_DIRS\" >/sys/module/firmware_class/parameters/path" in controller
    # Post-fs-data and boot-completed must never write firmware_class path or rmmod.
    post = (MODULE / 'post-fs-data.sh').read_text(encoding='utf-8')
    boot_c = (MODULE / 'boot-completed.sh').read_text(encoding='utf-8')
    for text in (post, boot_c):
        assert '>/sys/module/firmware_class/parameters/path' not in text
        assert 'rmmod' not in text and 'insmod' not in text


def verify_tx_amsdu_switch():
    source = (ROOT / 'xos_engine/android/engine.c').read_text(encoding='utf-8')
    assignment = re.search(r'(?ms)^\s*state\.tx_amsdu_enabled = .*?;', source).group(0)
    fixture = r'''
#include <assert.h>
#include <stdbool.h>
#include <string.h>

static const char *property;
static int __system_property_get(const char *key, char *out) {
    assert(!strcmp(key, "debug.miairdrop.tx_amsdu"));
    strcpy(out, property);
    return (int) strlen(property);
}

static bool enabled(int chan_num) {
    struct { bool tx_amsdu_enabled; } state;
    char value[32] = "previous property value";
''' + assignment + r'''
    return state.tx_amsdu_enabled;
}

int main(void) {
    property = "";
    assert(enabled(149) && enabled(44) && !enabled(6));
    property = "0";
    assert(!enabled(149));
    property = "1";
    assert(enabled(149) && !enabled(6));
    property = "invalid";
    assert(!enabled(149));
}
'''
    with TemporaryDirectory() as directory:
        path = Path(directory)
        cfile, binary = path / 'test.c', path / 'test.exe'
        cfile.write_text(fixture, encoding='utf-8')
        subprocess.run([host_cc(), '-Wall', '-Wextra', '-Werror', str(cfile), '-o', str(binary)], check=True)
        subprocess.run([str(binary)], check=True)


def verify_wonder_rate_adaptation():
    engine = (ROOT / 'xos_engine/android/engine.c').read_text(encoding='utf-8')
    for prop in ('debug.miairdrop.xos_mcs', 'debug.miairdrop.xos_preamble',
                 'debug.miairdrop.xos_gi'):
        assert prop in engine, prop
    assert 'io_tx_mcs = -1;' in engine
    io = (ROOT / 'xos_engine/android/io.c').read_text(encoding='utf-8')
    assert 'int io_tx_mcs = -1;' in io
    body = io[io.index('static int configure_wonder('):io.index('static int open_wlan(')]
    assert body.count('wnl_set_tx_rate_mask(') == 1
    assert 'WONDER_VEN_ATTR_FIXED_TX_RATE_BW_80, 2, 9)' in body
    up = io[io.index('err = set_if_flags(wlan, IFF_UP);'):]
    post = up[:up.index('err = link_ether_addr_get')]
    # Re-send the VHT MCS 9 mask after IFF_UP to replace the driver's own ceiling.
    assert 'wnl_set_tx_rate_mask(' in post and 'io_wlan_channel > 14' in post
    nl = (ROOT / 'xos_engine/android/wonder_nl.c').read_text(encoding='utf-8')
    assert 'WONDER_VEN_SUBCMD_SET_TX_RATE_TEST' in nl
    assert 'WONDER_VEN_ATTR_TX_RATE_TEST_MCS' in nl
    nl_h = (ROOT / 'xos_engine/android/wonder_nl.h').read_text(encoding='utf-8')
    assert 'int wnl_set_tx_rate_mask(' in nl_h
    wonder = (ROOT / 'kernel/wonder/wondertap_internal.h').read_text(encoding='utf-8')
    assert '#define WONDERTAP_RA_MAX_MCS 9' in wonder
    assert '#define WONDERTAP_RA_MAX_MCS 7' not in wonder


def verify_tun_dad():
    source = (ROOT / 'xos_engine/android/io.c').read_text(encoding='utf-8')
    assert 'static void disable_ipv6_dad(const char *ifname)' in source
    for name in ('accept_dad', 'dad_transmits'):
        assert f'"{name}"' in source
    body = source[source.index('static int open_tun('):]
    dns = body.index('disable_ipv6_dad(dev);')
    assert dns < body.index('SIOCSIFHWADDR') < body.index('IFF_UP'), \
        'DAD must be disabled after TUNSETIFF and before the interface is brought up'


def verify_hotspot_hopping():
    source = (ROOT / 'xos_engine/android/hopping.c').read_text(encoding='utf-8')
    # The SoftAP interface (wlan2) is the only live 5 GHz link while a hotspot
    # runs; hopping must follow whichever wlan* interface conflicts, not wlan0.
    assert 'static int find_wifi_iface(uint32_t *freq)' in source
    assert 'if_nameindex()' in source and 'strncmp(p->if_name, "wlan", 4)' in source
    assert 'hop.wifi_ifindex = find_wifi_iface(&hop.sta_freq);' in source
    assert 'hop.wifi_ifindex = find_wifi_iface(&sta);' in source
    assert 'WIFI_IFNAME' not in source
    # The S24 provider calls any differing primary channel on the same MAC
    # MCC; a 5 GHz SoftAP channel inside the same 80 MHz block must conflict.
    assert 'if (hop.awdl_freq == 5745)' not in source
    assert 'sta_freq < 4900 || sta_freq == hop.awdl_freq' in source


def verify_start_race_recovery():
    hopping = (ROOT / 'xos_engine/android/hopping.c').read_text(encoding='utf-8')
    assert 'static bool wifi_sta_up(void)' in hopping
    assert 'waiting for Wi-Fi association before AWDL start' in hopping
    assert 'usleep(WIFI_POLL_US)' in hopping
    assert 'if (!hop.wifi_ifindex && wifi_sta_up())' in hopping
    engine = (ROOT / 'xos_engine/android/engine.c').read_text(encoding='utf-8')
    assert 'START_ATTEMPTS 2' in engine and 'START_RETRY_US 300000' in engine
    assert 'err != -EBUSY && err != -EINVAL && err != -EAGAIN' in engine
    assert 'could not initialize core (%d), attempt %d' in engine
    session = (ROOT / 'xos_bridge/session.cpp').read_text(encoding='utf-8')
    failure = session[session.index('int native_result = backend_.start(channel);'):
                      session.index('if (!backend_.wait_ready(2500))')]
    assert 'backend_.stop()' in failure and 'backend_.stopped()' in failure
    assert 'finish_stop()' in failure and 'phase_ = Phase::Idle' in failure
    assert 'native cleanup after failed start is unconfirmed' in failure


def verify_vht_rx_ini(controller, profile):
    assert 'ro.product.device' not in controller
    setup = controller[controller.index('prepare_vht_rx_ini() {'):
                       controller.index('phase=WAIT_ANDROID_SETTINGS')]
    setup = setup.replace('/vendor/firmware/', './vendor/firmware/')
    setup = setup.replace('/vendor/etc/wifi/kiwi_v2/', './vendor/etc/wifi/kiwi_v2/')
    for stock_ini, chcon_rc, enabled, source in (
            (b'other_setting=1\n dp_rx_buffer_size = 2048\nEND\n', 0, True, 'fw'),
            (None, 0, True, 'etc'),
            (None, 0, False, 'none'),
            (b'dp_rx_buffer_size=2048\n', 0, False, 'fw'),
            (b'END\n', 1, False, 'fw')):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            ini_name = f"{profile['INI_REL']}/WCNSS_qcom_cfg.ini"
            stock = root / 'vendor/firmware' / ini_name
            stock_etc = root / 'vendor/etc/wifi/kiwi_v2/WCNSS_qcom_cfg.ini'
            if stock_ini is not None and source == 'fw':
                stock.parent.mkdir(parents=True)
                stock.write_bytes(stock_ini)
            elif source == 'etc':
                stock_etc.parent.mkdir(parents=True)
                stock_etc.write_bytes(b'from_etc=1\nEND\n')
                expected_etc = b'from_etc=1\ndp_rx_buffer_size=4096\nEND\n'
            generated = root / 'firmware' / ini_name
            generated.parent.mkdir(parents=True)
            pending = generated.with_suffix('.ini.pending')
            generated.write_bytes(b'old overlay\n')
            pending.write_bytes(b'incomplete overlay\n')
            script = f'''set -eu
FIRMWARE_PATH=./firmware
INI_REL={profile['INI_REL']}
chcon() {{ return {chcon_rc}; }}
{setup}
sh -c 'printf "VHT_RX=%s\\n" "$XOS_AWDL_VHT_RX"'
'''
            result = run_sh(directory, script)
            assert result.returncode == 0, result.stderr
            assert f'VHT_RX={int(enabled)}' in result.stdout.splitlines(), result.stdout
            assert generated.exists() == enabled and not pending.exists()
            if enabled and source == 'fw':
                assert generated.read_bytes() == b'other_setting=1\ndp_rx_buffer_size=4096\nEND\n'
            elif enabled and source == 'etc':
                assert generated.read_bytes() == expected_etc
            assert (stock.read_bytes() if stock.exists() else None) == (stock_ini if source == 'fw' else None)


def verify_service_readiness(controller):
    functions = '\n'.join(re.search(r'(?ms)^' + name + r'\(\) \{\n.*?^\}', controller).group(0)
                          for name in ('android_limited', 'check_xos_service', 'service_manager_ready'))
    start = controller.index('count=0\nwhile :; do\n    kill -0 "$child"')
    loop = controller[start:controller.index('rm -f "$STATE/preferences"\nsync\nphase=READY', start)]
    precheck = controller[controller.index('phase=CHECK_EXISTING_BINDER'):
                          controller.index('phase=WAIT_MISHARE_PACKAGE')]
    for rc, reply, ready in ((0, 'Service fixture: found', True),
                             (0, 'Service fixture: not found', False),
                             (124, '', False), (1, 'Permission denied', False),
                             (0, 'Unexpected reply', False),
                             (1, 'Service fixture: not found', False)):
        script = f'''set -eu
INSTANCE=fixture
child=$$
sleep() {{ :; }}
timeout() {{ printf '%s' '{reply}'; return {rc}; }}
{functions}
{loop}
printf 'READY\\n'
'''
        result = subprocess.run(
            [shutil.which('sh'), '-s'], input=script, text=True, encoding='utf-8', capture_output=True)
        assert (result.returncode == 0 and 'READY' in result.stdout) == ready, (rc, reply, result.stderr)
        result = subprocess.run([shutil.which('sh'), '-s'], input=script.replace(loop, 'service_manager_ready\n' + precheck),
                                text=True, encoding='utf-8', capture_output=True)
        assert (result.returncode == 0) == (rc == 0 and reply.endswith(': not found')), (rc, reply)


def verify_service_guard(service, controller, files):
    # Service launcher must start controller.sh only on an authorized boot
    # (one-shot arm file, or a previous success with AUTO_ENABLE_AFTER_SUCCESS=1)
    # whose post-fs-data attempt marker equals this boot_id.
    launcher = service.replace('/data/adb/ksu/bin/busybox nohup /data/adb/ksu/bin/busybox sh', 'sh')
    for armed, disabled, attempt_boot, succeeded, auto_off in (
            (True, False, 'fixture-boot', False, False), (False, False, 'fixture-boot', False, False),
            (True, True, 'fixture-boot', False, False), (True, False, 'other-boot', False, False),
            (True, False, None, False, False),
            # After one successful boot, later boots auto-enable without arm.
            (False, False, 'fixture-boot', True, False),
            (False, True, 'fixture-boot', True, False),
            (False, False, 'other-boot', True, False),
            (False, False, None, True, False),
            # AUTO_ENABLE_AFTER_SUCCESS=0 restores strict one-shot arming.
            (False, False, 'fixture-boot', True, True)):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            overrides = ('AUTO_ENABLE_AFTER_SUCCESS=0',) if auto_off else ()
            install_config(root, files, *overrides)
            write_file(root, 'fixture-boot', 'fixture-boot\n')
            if armed:
                (root / 'arm').touch()
            if disabled:
                (root / 'disable').touch()
            if succeeded:
                write_file(root, 'state/last_success', 'previous-boot\n')
            if attempt_boot is not None:
                write_file(root, 'state/attempted', attempt_boot + '\n')
            write_file(root, 'controller.sh', '#!/system/bin/sh\nprintf "CONTROLLER_RAN\\n"\n')
            (root / 'controller.sh').chmod(0o755)
            script = launcher.replace('/proc/sys/kernel/random/boot_id', './fixture-boot') + '\nwait\n'
            result = run_sh(directory, script + '\nwait\n', filename='service.sh')
            assert result.returncode == 0, result.stderr
            log_path = root / 'logs/controller.log'
            ran = log_path.exists() and 'CONTROLLER_RAN' in log_path.read_text()
            authorized = armed or (succeeded and not auto_off)
            assert ran == (authorized and not disabled and attempt_boot == 'fixture-boot'), (
                armed, disabled, attempt_boot, succeeded, auto_off, result.stdout, result.stderr)

    # Exercise KSU display API inside controller status(), including a failed config write.
    prop = files['module.prop'].decode('utf-8')
    setup = controller[:controller.index('phase=PRECHECK')]
    status_fn = re.search(r'(?ms)^status\(\) \{\n.*?^\}', controller).group(0)
    setup = ('flock() { :; }\n' + setup + 'phase=PRECHECK\n' + status_fn + '\nstatus STARTING\nstatus READY\n'
             + 'printf "CONTINUED\\n"\n')
    setup = setup.replace('/proc/sys/kernel/random/boot_id', './fixture-boot')
    setup = setup.replace('/proc/uptime', './fixture-uptime')
    setup = setup.replace('MODDIR=${0%/*}', 'export MODDIR=$PWD\nKSUD=$PWD/ksud_mock')
    base_description = next(line.removeprefix('description=') for line in prop.splitlines()
                            if line.startswith('description='))
    for display_rc in (0, 1, 124, 127):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            install_config(root, files)
            (root / 'module.prop').write_bytes(prop.encode('utf-8'))
            (root / 'state').mkdir()
            (root / 'logs').mkdir()
            (root / 'fixture-boot').write_bytes(b'fixture-boot\n')
            (root / 'fixture-uptime').write_bytes(b'30.0 20.0\n')
            write_file(root, 'ksud_mock', f'''#!/bin/sh
printf '%s\\n' "$@" >>"$MODDIR/ksu.calls"
[ {display_rc} = 0 ] || exit {display_rc}
printf '%s\\n' "$6" >"$MODDIR/ksu.description"
''')
            (root / 'ksud_mock').chmod(0o755)
            mock = 'timeout() { shift; "$@"; }\n'
            (root / 'body.sh').write_bytes((mock + setup).encode('utf-8'))
            result = run_sh(directory, (mock + setup).replace('MODDIR=${0%/*}', 'MODDIR=$PWD'),
                            filename='body.sh')
            assert result.returncode == 0, result.stderr
            assert 'CONTINUED' in result.stdout, result.stdout
            assert not (root / 'state/status').exists()
            expected_calls = [arg for message in ('STARTING', 'READY') for arg in (
                'module', 'config', 'set', '--temp', 'override.description',
                f'{base_description} | {message}')]
            assert (root / 'ksu.calls').read_text(encoding='utf-8').splitlines() == expected_calls
            if display_rc == 0:
                assert (root / 'ksu.description').read_text(encoding='utf-8').strip() == f'{base_description} | READY'
            else:
                assert not (root / 'ksu.description').exists()


def verify_post_fs_data_and_crash_guard(post_script, service, files, profile):
    script = post_script.replace('/proc/sys/kernel/random/boot_id', './fixture-boot')
    script = script.replace('/sys/module/firmware_class/parameters/path', './fixture-path')
    script = script.replace('/dev/.booting', './fixture-booting').replace('/dev/kmsg', './fixture-kmsg')
    script = script.replace('for directory in /data /data/adb /data/adb/modules ', 'for directory in ')
    digest = hashlib.sha256(b'firmware fixture\n').hexdigest()
    image = '/'.join(part for part in (profile['FW_SUBDIR'], profile['FW_FILE']) if part)
    stock_path = '/vendor/firmware_mnt/image,/vendor/firmware_mnt/image/kiwi'
    scenarios = (
        # name, armed, disabled, prior_attempt, bad_hash, expect_rc, expect_attempt, expect_disable,
        # succeeded, auto_off
        ('not_armed', False, False, None, False, 0, False, False, False, False),
        ('already_disabled', True, True, None, False, 0, False, True, False, False),
        ('armed_ok', True, False, None, False, 0, True, False, False, False),
        ('crash_guard', True, False, 'previous-boot', False, 0, False, True, False, False),
        ('crash_guard_still_armed', False, False, 'previous-boot', False, 0, False, True, False, False),
        ('bad_hash', True, False, None, True, 1, False, True, False, False),
        # Once state/last_success exists, later boots auto-enable without arm.
        ('auto_enabled_after_success', False, False, None, False, 0, True, False, True, False),
        ('auto_disabled_explicit', False, False, None, False, 0, False, False, True, True),
        ('auto_but_disabled', False, True, None, False, 0, False, True, True, False),
        ('auto_crash_guard', False, False, 'previous-boot', False, 0, False, True, True, False),
    )
    for (name, armed, disabled, prior_attempt, bad_hash, expect_rc, expect_attempt, expect_disable,
         succeeded, auto_off) in scenarios:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            install_config(root, files, f'FIRMWARE_PATH={root}/firmware/fixture', f'FW_SHA256={digest}',
                           'KSUD=true', *(['AUTO_ENABLE_AFTER_SUCCESS=0'] if auto_off else []))
            write_file(root, 'fixture-boot', 'fixture-boot\n')
            write_file(root, 'fixture-booting', '')
            write_file(root, 'fixture-path', stock_path + '\n')
            (root / 'firmware/fixture').mkdir(parents=True)
            if profile['FW_SUBDIR']:
                (root / 'firmware/fixture' / profile['FW_SUBDIR']).mkdir(parents=True)
            if not bad_hash:
                write_file(root, f'firmware/fixture/{image}', 'firmware fixture\n')
            else:
                write_file(root, f'firmware/fixture/{image}', 'changed image\n')
            if armed:
                (root / 'arm').touch()
            if disabled:
                (root / 'disable').touch()
            if succeeded:
                write_file(root, 'state/last_success', 'previous-boot\n')
            if prior_attempt is not None:
                write_file(root, 'state/attempted', prior_attempt + '\n')
            props = dict(item.split('=', 1) for item in profile['PLATFORM_PROPS'].split())
            props['ro.hardware'] = 'qcom'
            props['sys.boot_completed'] = '0'
            prop_cases = ' '.join(f"{k}) printf '%s\\n' '{v}';;" for k, v in props.items())
            kern = profile['KERNEL_RELEASE'] or (profile['KERNEL_SERIES'] + '.197-android13-8-abcdef')
            harness = (f"{shell_sha256sum_prelude()}getprop() {{\n    case \"$1\" in\n        {prop_cases}\n"
                       f"        *) printf '0\\n';;\n    esac\n}}\n"
                       f"uname() {{ printf '%s\\n' '{kern}'; }}\n"
                       "readlink() { printf 'mnt:[fixture]\\n'; }\nchcon() { return 0; }\n")
            result = run_sh(directory, harness + script, filename='post-fs-data.sh')
            assert result.returncode == expect_rc, (name, result.returncode, result.stderr)
            assert (root / 'state/attempted').exists() == expect_attempt, (name, result.stderr)
            if expect_attempt:
                assert (root / 'state/attempted').read_text() == 'fixture-boot\n'
            assert (root / 'disable').exists() == expect_disable, name
            # Boot scripts never touch the runtime firmware path.
            assert (root / 'fixture-path').read_text() == stock_path + '\n'
            log = (root / 'logs/post-fs-data.log').read_text()
            assert f'POST_FS_EXIT={expect_rc}' in log, (name, log)
            if name == 'crash_guard':
                assert 'CRASH_GUARD' in log and not (root / 'arm').exists()
            if name == 'auto_enabled_after_success':
                assert 'auto-enabled after previous success' in log, log
            if name == 'armed_ok':
                # Simulate an uncontrolled reboot (no controller cleanup): next
                # boot must trip CRASH_GUARD instead of retrying automatically.
                result2 = run_sh(directory, harness + script, filename='post-fs-data.sh')
                assert result2.returncode == 0
                assert (root / 'disable').exists() and not (root / 'state/attempted').exists()


def verify_activation_commit_and_rollback(controller, profile):
    commit_start = controller.index('rm -f "$STATE/preferences"\nsync\nphase=READY')
    commit = controller[commit_start:controller.index("status '已就绪", commit_start)]
    for snapshot in (True, False):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'state').mkdir()
            (root / 'arm').touch()
            (root / 'state/attempted').write_text('fixture-boot\n')
            if snapshot:
                (root / 'state/preferences').write_text('saved_wifi=0\n')
            script = ('set -eu\nSTATE=./state\nMODDIR=.\nBOOT=fixture-boot\nphase=PUBLISH_BINDER\n'
                      'activation_complete=false\nckpt() { :; }\nstop_kernel_capture() { :; }\n'
                      'status() { :; }\nsync() { :; }\n' + commit + '\n[ "$activation_complete" = true ]\n')
            result = run_sh(directory, script)
            assert result.returncode == 0, result.stderr
            assert not (root / 'arm').exists() and not (root / 'state/attempted').exists()
            assert not (root / 'state/preferences').exists()
            assert (root / 'state/last_success').read_text() == 'fixture-boot\n'

    # Controlled failure before READY: disable module, consume attempt/arm,
    # restore original firmware path and stock driver, restore preferences.
    funcs = '\n'.join(re.search(r'(?ms)^' + name + r'\(\) \{\n.*?^\}', controller).group(0)
                      for name in ('phase_description', 'ckpt', 'stop_kernel_capture',
                                   'find_stock_ko', 'rollback_to_stock', 'restore_preferences', 'fail'))
    with TemporaryDirectory() as directory:
        root = Path(directory)
        (root / 'state').mkdir()
        write_file(root, 'arm', '')
        write_file(root, 'state/attempted', 'fixture-boot\n')
        write_file(root, 'state/preferences',
                   'saved_wifi=1\nsaved_scan=1\nsaved_hal=running\nsaved_wpa=running\n')
        write_file(root, 'state/original_fw_path', '/stock/fw\n')
        write_file(root, 'sys_module/firmware_class/parameters/path', './mod/fw,/stock\n')
        write_file(root, 'stock_ko_fixture', 'ko')
        (root / 'sys_module/wonder').mkdir(parents=True)
        write_file(root, 'wonder_enable', '1\n')
        # Candidate kiwi_v2 already unloaded/failed probe: leave sys_module/kiwi_v2 absent.
        script = f'''{shell_sha256sum_prelude()}set -eu
MODDIR=.
STATE=./state
phase=LOAD_PROVIDER
activation_complete=false
settings_saved=true
original_retired=true
klog_pid=
DRIVER_MODULE={profile['DRIVER_MODULE']}
WIFI_HAL_SERVICE={profile['WIFI_HAL_SERVICE']}
WPA_SERVICE={profile['WPA_SERVICE']}
STOCK_KO_PATHS=./stock_ko_fixture
INSTANCE=x
mkdir() {{ command mkdir "$@"; }}
status() {{ printf '%s\\n' "$*"; }}
sync() {{ :; }}
android() {{ printf 'android %s\\n' "$*" >>actions; }}
android_limited() {{ shift; "$@"; }}
fixture_rmmod() {{ printf 'rmmod %s\\n' "$*" >>actions; }}
fixture_insmod() {{ printf 'insmod %s\\n' "$*" >>actions; mkdir -p sys_module/kiwi_v2; }}
fixture_start() {{ printf 'start %s\\n' "$*" >>actions; }}
fixture_stop() {{ printf 'stop %s\\n' "$*" >>actions; }}
{funcs.replace('/system/bin/rmmod', 'fixture_rmmod').replace('/system/bin/insmod', 'fixture_insmod')
     .replace('/system/bin/start', 'fixture_start').replace('/system/bin/stop', 'fixture_stop')
     .replace('/sys/module/firmware_class/parameters/path', './sys_module/firmware_class/parameters/path')
     .replace('/sys/module/wonder', './sys_module/wonder')
     .replace('/proc/sys/net/wonder/wonder_enable', './wonder_enable')
     .replace('/sys/module/$DRIVER_MODULE', './sys_module/$DRIVER_MODULE')}
trap fail EXIT
false
'''
        result = run_sh(directory, script)
        assert result.returncode == 1, result.returncode
        assert (root / 'disable').exists()
        assert not (root / 'arm').exists() and not (root / 'state/attempted').exists()
        assert (root / 'sys_module/firmware_class/parameters/path').read_text().strip() == '/stock/fw'
        actions = (root / 'actions').read_text()
        assert 'insmod ./stock_ko_fixture' in actions, actions
        assert 'wifi set-wifi-enabled enabled' in actions, actions
        assert 'wifi set-scan-always-available enabled' in actions, actions
    # Rollback with empty original path (EPERM on stock) writes empty string cleanly.
    with TemporaryDirectory() as directory:
        root = Path(directory)
        write_file(root, 'state/original_fw_path', '')
        write_file(root, 'sys_module/firmware_class/parameters/path', './mod/fw\n')
        script = f'''set -eu
STATE=./state
printf() {{ command printf "$@" >"$DEST" ; }}
DEST=./sys_module/firmware_class/parameters/path
orig_fw_path=$(cat "$STATE/original_fw_path" 2>/dev/null || true)
command printf '%s\\n' "$orig_fw_path" >"$DEST"
'''
        result = run_sh(directory, script)
        assert result.returncode == 0
        assert (root / 'sys_module/firmware_class/parameters/path').read_text() == '\n'


def verify_preferences(controller, profile):
    functions = '\n'.join(re.search(r'(?ms)^' + name + r'\(\) \{\n.*?^\}', controller).group(0)
                          for name in ('preferences_available', 'restore_preferences', 'wait_for_dependency'))
    functions = functions.replace('/system/bin/settings', 'fixture_settings')
    functions = functions.replace('/system/bin/start', 'fixture_start').replace('/system/bin/cmd', 'fixture_cmd')
    snapshot = controller[controller.index('phase=WAIT_ANDROID_SETTINGS'):controller.index('phase=QUIET_WLAN')]
    scenarios = [
        ('0', 'null', '', '', '', '0', '0'),
        ('null', 'null', '', '', '', '0', '0'),
        ('0', '0', 'stopped', 'stopped', '', '0', '0'),
        ('0', '1', 'running', '', '', '0', '1'),
        ('1', '1', 'running', 'running', '', '1', '1'),
        ('1', '0', 'restarting', 'restarting', '', '1', '0'),
        ('2', '1', 'running', 'stopped', '', '1', '1'),
        ('3', 'null', '', '', '', '0', '0'),
        ('invalid', '0', '', '', '', None, None),
        ('0', 'invalid', '', '', '', None, None),
        ('0', '0', '', '', 'wifi_on', None, None),
        ('0', '0', '', '', 'wifi_scan_always_enabled', None, None),
    ]
    for wifi, scan, hal, wpa, query_failure, expected_wifi, expected_scan in scenarios:
        for command_rc in ((0, 1) if expected_wifi is not None else (0,)):
            with TemporaryDirectory() as directory:
                root = Path(directory)
                (root / 'state').mkdir()
                script = f'''set -eu
MODDIR=.
STATE=./state
BOOT=fixture-boot
WIFI_HAL_SERVICE={profile['WIFI_HAL_SERVICE']}
WPA_SERVICE={profile['WPA_SERVICE']}
settings_saved=false
original_retired=false
queries_allowed=true
status() {{ :; }}
ckpt() {{ :; }}
sleep() {{ :; }}
sync() {{ :; }}
android_limited() {{ shift; "$@"; }}
android() {{ "$@"; }}
getprop() {{
    case "$1" in
        init.svc.{profile['WIFI_HAL_SERVICE']}) printf '%s\\n' '{hal}';;
        init.svc.{profile['WPA_SERVICE']}) printf '%s\\n' '{wpa}';;
        *) return 99;;
    esac
}}
fixture_settings() {{
    [ "$queries_allowed" = true ] || {{ touch unexpected_query; return 99; }}
    [ "$3" != '{query_failure}' ] || return 1
    case "$3" in
        wifi_on) printf '%s\\n' '{wifi}';;
        wifi_scan_always_enabled) printf '%s\\n' '{scan}';;
        *) return 99;;
    esac
}}
fixture_start() {{ :; }}
fixture_cmd() {{ printf '%s\\n' "$*" >>commands; return {command_rc}; }}
{functions}
{snapshot}
queries_allowed=false
restore_preferences
touch completed
'''
                result = run_sh(directory, script)
                accepted = expected_wifi is not None
                assert (root / 'state/preferences').exists() == accepted, (wifi, scan, hal, wpa, result.stderr)
                assert (root / 'completed').exists() == (accepted and command_rc == 0), (wifi, scan, result.stderr)
                assert not (root / 'unexpected_query').exists()
                assert (result.returncode == 0) == (accepted and command_rc == 0), result.stderr
                if accepted:
                    saved = (root / 'state/preferences').read_text().splitlines()
                    assert f'saved_wifi={expected_wifi}' in saved and f'saved_scan={expected_scan}' in saved
                    if command_rc == 0:
                        assert (root / 'commands').read_text().splitlines() == [
                            'wifi set-scan-always-available ' + ('enabled' if expected_scan == '1' else 'disabled'),
                            'wifi set-wifi-enabled ' + ('enabled' if expected_wifi == '1' else 'disabled')]


def verify_dependency_waits(controller, profile):
    functions = '\n'.join(re.search(r'(?ms)^' + name + r'\(\) \{\n.*?^\}', controller).group(0)
                          for name in ('phase_description', 'wait_for_dependency', 'on_signal', 'fail'))
    for scenario in ('immediate', 'delayed', 'timeout', 'signal_waiting', 'signal_ready', 'precheck_error'):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'state').mkdir()
            invocation = 'on_signal' if scenario.startswith('signal_') else "wait_for_dependency 3 '等待测试条件…' '测试条件未满足，等待超时。' dependency"
            if scenario == 'precheck_error':
                invocation = 'false'
            script = f'''set -eu
MODDIR=.
STATE=./state
phase=WAIT_FIXTURE
activation_complete={'true' if scenario == 'signal_ready' else 'false'}
scenario={scenario}
attempts=0
status() {{ printf '%s\\n' "$*"; }}
ckpt() {{ printf '%s\\n' "$*" >>ckpt.log; }}
stop_kernel_capture() {{ :; }}
rollback_to_stock() {{ :; }}
sync() {{ :; }}
sleep() {{ :; }}
dependency() {{
    attempts=$((attempts+1))
    [ "$scenario" = immediate ] || {{ [ "$scenario" = delayed ] && [ "$attempts" -ge 2 ]; }}
}}
{functions}
trap fail EXIT
{invocation}
touch proceeded
'''
            result = run_sh(directory, script)
            failure = scenario not in ('immediate', 'delayed', 'signal_ready')
            assert (result.returncode != 0) == failure, (scenario, result.stderr)
            assert (root / 'proceeded').exists() == (scenario in ('immediate', 'delayed')), scenario
            assert (root / 'disable').exists() == failure, scenario
            if scenario in ('immediate', 'delayed', 'timeout'):
                assert '等待测试条件…' in result.stdout, result.stdout


def verify_scripts(files, profile):
    prop = files['module.prop'].decode('utf-8')
    lines = prop.splitlines()
    assert lines[:2] == ['id=miairdrop', 'name=MiAirDrop - Kernel5.15']
    assert 'author=Simprole' in lines
    version = next(line.removeprefix('version=') for line in lines if line.startswith('version='))
    assert f'versionCode={version_code(version)}' in lines
    assert profile['PROFILE_SUMMARY'] in prop
    config = files['config.sh']
    controller = files['controller.sh'].decode('utf-8')
    service = files['service.sh'].decode('utf-8')
    post_script = files['post-fs-data.sh'].decode('utf-8')
    boot_c = files['boot-completed.sh'].decode('utf-8')
    verify_check_version_awk(files['check-version.awk'])
    verify_provider_load(controller, profile)
    verify_install(files, profile)
    verify_tx_amsdu_switch()
    verify_wonder_rate_adaptation()
    verify_tun_dad()
    verify_hotspot_hopping()
    verify_start_race_recovery()
    verify_vht_rx_ini(controller, profile)
    verify_service_readiness(controller)
    verify_service_guard(service, controller, files)
    verify_post_fs_data_and_crash_guard(post_script, service, files, profile)
    verify_activation_commit_and_rollback(controller, profile)
    verify_dependency_waits(controller, profile)
    verify_preferences(controller, profile)
    assert b'FIRMWARE_PATH="$MODDIR/firmware/$FW_TOKEN"' in config
    assert b'AUTO_ENABLE_AFTER_SUCCESS=1' in config and b'is_armed()' in config
    assert 'XOS_ENGINE=' in config.decode() and 'custom.conf' in config.decode()
    # Generated at install time from Xiaomi Share's targetSdk; runtime ksud applies firmware rules.
    assert 'sepolicy.rule' not in files
    assert 'firmware_sepolicy.rule' in files
    for script_text in (service, post_script, boot_c):
        assert 'rm -rf' not in script_text
    for name in (*MODULE_FILES, 'module.prop'):
        assert b'\r' not in files[name], name
        if name.endswith(('.sh', '.sh.in', '.rule', '.awk')) or name == 'config.sh':
            text = files[name].decode('utf-8')
            assert not re.search(r'\$[A-Za-z_][A-Za-z0-9_]*[^\x00-\x7f]', text), name
        if name.endswith('.sh'):
            subprocess.run([shutil.which('sh'), '-n', '-'], input=files[name], check=True)


def verify_package(path, profile):
    kmods = [f'kmod/{profile["DRIVER_KO"]}', 'kmod/wonder.ko', 'kmod/mhifix.ko']
    image = firmware_path(profile)
    names = sorted((*MODULE_FILES, 'module.prop', image, *kmods, *BINS))
    with zipfile.ZipFile(path) as archive:
        assert sorted(archive.namelist()) == names, (sorted(archive.namelist()), names)
        assert archive.testzip() is None
        files = {name: archive.read(name) for name in names}
        for name in names:
            mode = 0o755 if name.endswith('.sh') or name in BINS else 0o644
            assert (archive.getinfo(name).external_attr >> 16) & 0o777 == mode, name
    rendered = module_files(profile, sha(files[image]))
    assert files['config.sh'] == rendered['config.sh']
    for name in (*kmods, *BINS):
        validate_elf(name, files[name], profile)
    assert b'debug.miairdrop.tx_amsdu\0' in files['bin/xos_bridge']
    verify_scripts(files, profile)
    print(f'PASS: {path} ({sha(path.read_bytes())})')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package', nargs='?', type=Path)
    parser.add_argument('--test-only', action='store_true', help='check the module sources without a ZIP')
    parser.add_argument('--profile', type=Path, help='device profile to check instead of module/profile.sh')
    args = parser.parse_args()
    try:
        profile = load_profile(args.profile)
        validate_profile(profile)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if args.test_only:
        files = module_files(profile, sha(b'firmware fixture\n'), source=args.profile)
        files['module.prop'] = (MODULE / 'module.prop.in').read_text(encoding='utf-8').replace(
            '@VERSION@', MODULE_VERSION).replace('@VERSION_CODE@', version_code(MODULE_VERSION)).replace(
            '@SUMMARY@', profile['PROFILE_SUMMARY']).encode('utf-8')
        verify_scripts(files, profile)
        print('PASS: module source checks')
    elif args.package:
        verify_package(args.package, profile)
    else:
        parser.error('pass the module ZIP or --test-only')


if __name__ == '__main__':
    main()
