#!/system/bin/sh
# Runtime hot-switch activation for ishtar 5.15.
# Never modifies stock partitions; never writes firmware_class.path at boot.
# Boot authorization: post-fs-data.sh writes state/attempted when $MODDIR/arm
# exists (one-shot test) or, once state/last_success exists, on every boot when
# AUTO_ENABLE_AFTER_SUCCESS=1. On uncontrolled reboot during activation
# CRASH_GUARD disables the module on the next boot instead of retrying.
set -eu
umask 077
MODDIR=${0%/*}
cd "$MODDIR"
. ./config.sh
mkdir -p "$LOGDIR" "$STATE"
chmod 700 "$LOGDIR" "$STATE"
exec 9>"$STATE/lock"
flock -n 9 || exit 0
BOOT=$(cat /proc/sys/kernel/random/boot_id)
phase=PRECHECK
settings_saved=false
activation_complete=false
original_retired=false
child=
klog_pid=

# Crash forensics: every risky step writes a synced checkpoint so a hard
# reboot still leaves the exact failing stage on disk.
ckpt() {
    printf '%s %s %s\n' "$(cat /proc/uptime)" "$phase" "$*" >"$STATE/checkpoint"
    sync
}
start_kernel_capture() {
    # Stream new kernel messages via unbuffered cat /dev/kmsg (dmesg -w uses 4KB
    # stdio block buffering and loses the tail on a PS_HOLD hard reset). A second
    # bounded subshell syncs regularly so page-cache data reaches flash.
    (
        trap - EXIT HUP INT TERM
        cat /dev/kmsg >"$LOGDIR/kernel-live.log" 2>/dev/null
    ) &
    klog_pid=$!
    (
        trap - EXIT HUP INT TERM
        n=0
        while [ "$n" -lt 2400 ]; do
            sync
            sleep 0.1 || sleep 1
            n=$((n+1))
        done
    ) &
    ksync_pid=$!
}
stop_kernel_capture() {
    if [ -n "${klog_pid:-}" ]; then kill "$klog_pid" 2>/dev/null || true; fi
    if [ -n "${ksync_pid:-}" ]; then kill "$ksync_pid" 2>/dev/null || true; fi
}
phase_description() {
    case "$phase" in
        PRECHECK) printf '准备启动模块';;
        WAIT_BOOT) printf '等待系统启动完成';;
        CHECK_PLATFORM) printf '检查平台和内核';;
        WAIT_STOCK_WLAN) printf '等待原厂 WLAN 驱动初始化';;
        WAIT_SERVICE_MANAGER) printf '等待系统服务响应';;
        CHECK_EXISTING_BINDER|EXISTING_BINDER) printf '检查互传服务是否已运行';;
        WAIT_MISHARE_PACKAGE) printf '读取小米互传信息';;
        CHECK_MISHARE_VERSION) printf '检查小米互传版本';;
        RESOLVE_MISHARE_UID) printf '读取小米互传用户标识';;
        NETWORK_FACTORY) printf '检查小米互传权限';;
        WAIT_ANDROID_SETTINGS) printf '读取 Wi-Fi 设置';;
        SNAPSHOT_PREFERENCES) printf '保存 Wi-Fi 设置';;
        QUIET_WLAN) printf '停止 Wi-Fi 服务';;
        UNLOAD_STOCK) printf '卸载原厂 WLAN 驱动';;
        RELEASE_FW_MEM) printf '释放固件内存缓冲';;
        SELECT_FIRMWARE) printf '选择互传固件并授权';;
        LOAD_PROVIDER) printf '加载 WLAN 驱动';;
        WAIT_ORDINARY_WLAN) printf '等待 WLAN 初始化完成';;
        LOAD_CONSUMER) printf '加载互传驱动';;
        PUBLISH_BINDER) printf '启动互传服务';;
        RESTORE_PREFERENCES) printf '恢复 Wi-Fi 设置';;
        READY) printf '完成互传服务启动';;
        BACKEND_EXITED) printf '运行互传服务';;
        *) printf '准备启动模块';;
    esac
}
status() {
    printf '%s phase=%s %s\n' "$(cat /proc/uptime)" "$phase" "$*"
    sync
    # Manager display failures must not interrupt activation or recovery.
    if [ "$KSUD" != ksud ] || command -v ksud >/dev/null 2>&1; then
        if description=$(sed -n 's/^description=//p' "$MODDIR/module.prop"); then
            timeout 5 "$KSUD" module config set --temp override.description "$description | $*" || true
        fi
    fi
}
# Pipe Android replies so system_server never inherits the private log FD.
android_limited() {
    android_limit=$1
    shift
    if reply=$(timeout "$android_limit" "$@" 2>&1); then rc=0; else rc=$?; fi
    printf '%s\n' "$reply"
    return "$rc"
}
android() { android_limited 25 "$@"; }
check_xos_service() {
    if service_reply=$(android_limited 5 /system/bin/service check "$INSTANCE"); then
        case "$service_reply" in
            "Service $INSTANCE: found") return 0 ;;
            "Service $INSTANCE: not found") return 1 ;;
        esac
    fi
    printf '%s\n' "$service_reply" >&2
    return 2
}
wait_for_dependency() {
    dependency_limit=$1
    dependency_message=$2
    dependency_timeout_message=$3
    shift 3
    status "$dependency_message"
    dependency_count=0
    while :; do
        if "$@"; then return 0; fi
        dependency_count=$((dependency_count+1))
        if [ "$dependency_count" = 1 ]; then
            printf 'dependency_not_ready phase=%s limit=%s interval_seconds=2\n' "$phase" "$dependency_limit"
        fi
        if [ "$dependency_count" -ge "$dependency_limit" ]; then
            status "$dependency_timeout_message"
            return 1
        fi
        sleep 2
    done
}

preferences_available() {
    saved_wifi=$(android_limited 5 /system/bin/settings get global wifi_on) || return 1
    saved_scan=$(android_limited 5 /system/bin/settings get global wifi_scan_always_enabled) || return 1
    case "$saved_wifi" in 0|3|null) saved_wifi=0;; 1|2) saved_wifi=1;; *) return 1;; esac
    case "$saved_scan" in 0|null) saved_scan=0;; 1) :;; *) return 1;; esac
    # Wi-Fi services may be absent while disabled; their state is not a gate.
    case "$(getprop "init.svc.$WIFI_HAL_SERVICE")" in
        running|restarting) saved_hal=running;; *) saved_hal=stopped;;
    esac
    case "$(getprop "init.svc.$WPA_SERVICE")" in
        running|restarting) saved_wpa=running;; *) saved_wpa=stopped;;
    esac
}
boot_ready() { [ "$(getprop sys.boot_completed 2>/dev/null)" = 1 ]; }
stock_ready() { [ "$(cat "/sys/module/$DRIVER_MODULE/initstate" 2>/dev/null)" = live ]; }
service_manager_ready() {
    if check_xos_service; then
        existing_xos=true
    else
        [ "$?" = 1 ] || return 1
        existing_xos=false
    fi
}
package_available() {
    package_dump=$(android_limited 5 /system/bin/dumpsys package "$PACKAGE") || return 1
    package_listing=$(android_limited 5 /system/bin/cmd package list packages -U --user 0 "$PACKAGE") || return 1
    [ -n "$package_dump" ] && [ -n "$package_listing" ]
}

wait_service() {
    count=0
    while [ "$(getprop "init.svc.$1")" != "$2" ]; do
        count=$((count+1))
        [ "$count" -lt 25 ] || return 1
        sleep 1
    done
}
restore_preferences() {
    # Only our saved Wi-Fi/scan/service values are restored; Bluetooth is never
    # changed.
    [ -f "$STATE/preferences" ] || return 1
    . "$STATE/preferences"
    if [ "$saved_hal" = running ]; then /system/bin/start "$WIFI_HAL_SERVICE"; fi
    if [ "$saved_wpa" = running ]; then /system/bin/start "$WPA_SERVICE"; fi
    if [ "$saved_scan" = 1 ]; then scan_word=enabled; else scan_word=disabled; fi
    if [ "$saved_wifi" = 1 ]; then wifi_word=enabled; else wifi_word=disabled; fi
    android /system/bin/cmd wifi set-scan-always-available "$scan_word"
    android /system/bin/cmd wifi set-wifi-enabled "$wifi_word"
}

# Locate stock qca_cld3_kiwi_v2.ko on disk (never overwrite it).
find_stock_ko() {
    for p in $STOCK_KO_PATHS; do
        if [ -f "$p" ]; then printf '%s\n' "$p"; return 0; fi
    done
    return 1
}

# Restore original firmware path, stock driver and HAL/WPA services on failure.
# Only called from fail() before READY, never on shutdown after READY.
rollback_to_stock() {
    ckpt "ROLLBACK_BEGIN"
    stop_kernel_capture
    if [ -d /sys/module/wonder ]; then
        printf '0\n' >/proc/sys/net/wonder/wonder_enable 2>/dev/null || true
        /system/bin/rmmod wonder 2>/dev/null || true
    fi
    if [ "$original_retired" = true ]; then
        if [ -d "/sys/module/$DRIVER_MODULE" ]; then
            /system/bin/stop "$WPA_SERVICE" 2>/dev/null || true
            /system/bin/stop "$WIFI_HAL_SERVICE" 2>/dev/null || true
            rcount=0
            while [ "$rcount" -lt 10 ]; do
                [ "$(cat "/sys/module/$DRIVER_MODULE/refcnt" 2>/dev/null || echo 1)" = 0 ] && break
                rcount=$((rcount+1))
                sleep 1
            done
            [ "$(cat "/sys/module/$DRIVER_MODULE/refcnt" 2>/dev/null || echo 1)" = 0 ] &&
                /system/bin/rmmod "$DRIVER_MODULE" 2>/dev/null || true
        fi
        # Restore original firmware_class path (captured before SELECT_FIRMWARE).
        if [ -f "$STATE/original_fw_path" ]; then
            orig_fw_path=$(cat "$STATE/original_fw_path" 2>/dev/null || true)
            printf '%s\n' "$orig_fw_path" >/sys/module/firmware_class/parameters/path 2>/dev/null || true
        else
            printf '\n' >/sys/module/firmware_class/parameters/path 2>/dev/null || true
        fi
        stock_ko=$(find_stock_ko || true)
        if [ -n "$stock_ko" ] && [ ! -d "/sys/module/$DRIVER_MODULE" ]; then
            /system/bin/insmod "$stock_ko" 2>/dev/null || true
        fi
    fi
    if [ "$settings_saved" = true ]; then
        restore_preferences || true
    else
        /system/bin/start "$WIFI_HAL_SERVICE" 2>/dev/null || true
        /system/bin/start "$WPA_SERVICE" 2>/dev/null || true
    fi
    ckpt "ROLLBACK_DONE"
}

# wonder.ko depends on mac80211, which is a separate loadable module on ishtar
# (stock kiwi_v2 only pulls cfg80211). Load mac80211 before insmod wonder.ko.
ensure_mac80211() {
    [ -d /sys/module/mac80211 ] && return 0
    for p in /vendor/lib/modules/mac80211.ko /vendor_dlkm/lib/modules/mac80211.ko; do
        if [ -f "$p" ]; then
            /system/bin/insmod "$p" 2>/dev/null || true
            [ -d /sys/module/mac80211 ] && return 0
        fi
    done
    return 1
}

# Extra kernel dependency of the S24 provider (its internal name is also kiwi_v2,
# which stock already depends on cnss2/cfg80211/cnss_*/... for).
ensure_ipa_fmwk() {
    [ -d /sys/module/ipa_fmwk ] && return 0
    for p in /vendor/lib/modules/ipa_fmwk.ko /vendor_dlkm/lib/modules/ipa_fmwk.ko; do
        if [ -f "$p" ]; then
            /system/bin/insmod "$p" 2>/dev/null || true
            [ -d /sys/module/ipa_fmwk ] && return 0
        fi
    done
    return 1
}

fail() {
    failure=$?
    trap - EXIT HUP INT TERM
    ckpt "FAIL rc=$failure"
    stop_kernel_capture
    # Android can terminate processes after sys.powerctl is no longer readable.
    # A completed activation must not disable the following normal boot.
    if [ "$activation_complete" = true ]; then exit "$failure"; fi
    if [ "$failure" != 0 ]; then
        touch "$MODDIR/disable"
        status "启动失败：$(phase_description)；已尝试恢复原厂 WLAN，模块已停用。" || true
        rollback_to_stock || true
        rm -f "$STATE/preferences" "$STATE/preferences.new"
        # Controlled failure: consume the attempt marker too, otherwise the next
        # armed boot would mistake this leftover for an uncontrolled crash and
        # trip CRASH_GUARD once more instead of retrying.
        rm -f "$STATE/attempted" "$MODDIR/arm"
        sync
    fi
    exit "$failure"
}
trap fail EXIT
on_signal() {
    if [ "$activation_complete" = true ]; then
        trap - EXIT HUP INT TERM
        exit 0
    fi
    exit 74
}
trap on_signal HUP INT TERM

[ "$(id -u)" = 0 ]
# Safety guards: boot authorization (one-shot arm file, or a previous success
# with AUTO_ENABLE_AFTER_SUCCESS=1) and a boot-scoped attempt marker written by
# post-fs-data.sh. Missing/old markers mean this boot must not touch WLAN.
is_armed || exit 0
[ ! -e "$MODDIR/disable" ] || exit 0
[ -f "$STATE/attempted" ] || exit 0
[ "$(cat "$STATE/attempted")" = "$BOOT" ] || exit 0

phase=WAIT_BOOT
ckpt WAIT_BOOT_BEGIN
wait_for_dependency 150 '等待系统启动完成…' '系统尚未启动完成，等待超时。' boot_ready
phase=CHECK_PLATFORM
check_platform
[ ! -d /sys/module/wonder ]
for iface in xos0 wonder0 wondertap0; do [ ! -d /sys/class/net/$iface ]; done
[ -x "$MODDIR/bin/xos_bridge" ]
[ -f "$MODDIR/kmod/$DRIVER_KO" ]
[ -f "$MODDIR/kmod/wonder.ko" ]
phase=WAIT_STOCK_WLAN
wait_for_dependency 60 '等待原厂 WLAN 驱动初始化…' '原厂 WLAN 驱动未完成初始化，等待超时。' stock_ready
phase=WAIT_SERVICE_MANAGER
wait_for_dependency 30 '等待系统服务响应…' '系统服务查询未成功，等待超时。' service_manager_ready
phase=CHECK_EXISTING_BINDER
if [ "$existing_xos" = true ]; then
    phase=EXISTING_BINDER
    false
fi
phase=WAIT_MISHARE_PACKAGE
wait_for_dependency 30 '等待读取小米互传信息…' '无法读取小米互传信息，等待超时。' package_available
phase=CHECK_MISHARE_VERSION
if ! printf '%s\n' "$package_dump" | awk -v minimum="$MISHARE_MIN_VERSION_CODE" -f "$MODDIR/check-version.awk"; then
    status '互传版本过低或无法读取，请更新小米互传。'
    false
fi
phase=RESOLVE_MISHARE_UID
mishare_uid=$(printf '%s\n' "$package_listing" | awk -v package="$PACKAGE" '
    NF == 2 && $1 == "package:" package && $2 ~ /^uid:[0-9]+$/ {
        sub(/^uid:/, "", $2); print $2
    }')
case "$mishare_uid" in ''|*[!0-9]*) false;; esac
# Match the existing frontend's numeric argument range, not one phone's UID.
[ "$mishare_uid" -ge 10000 ] && [ "$mishare_uid" -le 199999 ]
phase=NETWORK_FACTORY
permission=android.permission.NETWORK_FACTORY
# Installation owns the persistent grant. Boot only verifies it.
if ! printf '%s\n' "$package_dump" | grep -Fq "$permission: granted=true"; then
    status '系统授权缺失，请重新安装本模块。'
    false
fi

prepare_vht_rx_ini() {
    ini_source=$1
    ini_dir=$2
    ini=$ini_dir/WCNSS_qcom_cfg.ini
    temporary=$ini.pending

    rm -f "$ini" "$temporary" || return 1
    [ -r "$ini_source" ] || return 1
    mkdir -p "$ini_dir" || return 1
    ini_qca=$(dirname "$ini_dir")
    ini_wlan=$(dirname "$ini_qca")
    if ! awk '
        /^[[:space:]]*dp_rx_buffer_size[[:space:]]*=/ { next }
        /^[[:space:]]*END[[:space:]]*$/ && !written {
            print "dp_rx_buffer_size=4096"
            written=1
        }
        { print }
        END { if (!written) exit 1 }
    ' "$ini_source" >"$temporary" ||
        ! chmod 0755 "$ini_wlan" "$ini_qca" "$ini_dir" ||
        ! chmod 0644 "$temporary" ||
        ! chcon u:object_r:firmware_file:s0 "$ini_wlan" "$ini_qca" "$ini_dir" "$temporary" ||
        ! mv -f "$temporary" "$ini"; then
        rm -f "$temporary"
        return 1
    fi
}

XOS_AWDL_VHT_RX=0
if prepare_vht_rx_ini "/vendor/firmware/$INI_REL/WCNSS_qcom_cfg.ini" "$FIRMWARE_PATH/$INI_REL" ||
   prepare_vht_rx_ini "/vendor/etc/wifi/kiwi_v2/WCNSS_qcom_cfg.ini" "$FIRMWARE_PATH/$INI_REL"; then
    XOS_AWDL_VHT_RX=1
    printf 'WLAN INI: dp_rx_buffer_size=4096 (%s)\n' "$FIRMWARE_PATH/$INI_REL"
else
    printf 'WLAN INI: stock RX settings selected\n'
fi
export XOS_AWDL_VHT_RX

phase=WAIT_ANDROID_SETTINGS
wait_for_dependency 30 '等待读取 Wi-Fi 设置…' '无法读取 Wi-Fi 设置，等待超时。' preferences_available
phase=SNAPSHOT_PREFERENCES
printf 'saved_wifi=%s\nsaved_scan=%s\nsaved_hal=%s\nsaved_wpa=%s\n' \
    "$saved_wifi" "$saved_scan" "$saved_hal" "$saved_wpa" >"$STATE/preferences.new"
mv "$STATE/preferences.new" "$STATE/preferences"
settings_saved=true
# Re-assert the boot-scoped marker before the first risky action.
printf '%s\n' "$BOOT" >"$STATE/attempted"
sync

phase=QUIET_WLAN
start_kernel_capture
ckpt QUIET_BEGIN
status '正在接入原厂互传…'
ensure_ipa_fmwk
android /system/bin/am force-stop "$PACKAGE"
android /system/bin/cmd wifi set-scan-always-available disabled
android /system/bin/cmd wifi set-wifi-enabled disabled
ckpt STOP_SERVICES_BEGIN
/system/bin/stop "$WPA_SERVICE"
/system/bin/stop "$WIFI_HAL_SERVICE"
wait_service "$WPA_SERVICE" stopped
wait_service "$WIFI_HAL_SERVICE" stopped
sleep 2
ckpt SERVICES_STOPPED

# Verify stock driver is cleanly unloadable (internal module name is kiwi_v2).
[ "$(cat "/sys/module/$DRIVER_MODULE/initstate")" = live ]
[ "$(cat "/sys/module/$DRIVER_MODULE/refcnt")" = 0 ]
[ -z "$(ls "/sys/module/$DRIVER_MODULE/holders")" ]

phase=UNLOAD_STOCK
# Linux firmware_param_path_get() returns -EPERM when path is empty (count-1),
# so an empty stock path makes `cat` fail with EPERM; treat read failure as "".
orig_fw_path=$(cat /sys/module/firmware_class/parameters/path 2>/dev/null || true)
printf '%s' "$orig_fw_path" >"$STATE/original_fw_path"
ckpt RMMOD_BEGIN
/system/bin/rmmod "$DRIVER_MODULE"
ckpt RMMOD_DONE
original_retired=true
[ ! -d "/sys/module/$DRIVER_MODULE" ]

# Unloading stock kiwi_v2 powered down cnss/MHI, but cnss2 keeps fw_mem DMA
# buffers allocated (sized for the smaller stock amss20.bin). mhifix frees them
# and exits with -EAGAIN, so dmesg markers (not insmod rc) prove success.
phase=RELEASE_FW_MEM
if [ "${MHIFIX_ENABLE:-1}" = 1 ]; then
    ckpt MHIFIX_REPORT_BEGIN
    /system/bin/insmod "$MODDIR/kmod/mhifix.ko" mode=0 2>/dev/null || true
    dmesg | grep 'MIAIRDROP_MHIFIX_OK mode=report' >/dev/null || {
        dmesg | grep -E 'mhifix|MIAIRDROP' | tail -n 10 || true
        false
    }
    ckpt MHIFIX_FREE_BEGIN
    /system/bin/insmod "$MODDIR/kmod/mhifix.ko" mode=1 2>/dev/null || true
    dmesg | grep 'MIAIRDROP_MHIFIX_OK mode=freed' >/dev/null || {
        dmesg | grep -E 'mhifix|MIAIRDROP' | tail -n 10 || true
        false
    }
    ckpt MHIFIX_DONE
fi

phase=SELECT_FIRMWARE
ckpt FIRMWARE_SELECT_BEGIN
# The S24 provider only exposes the Wonder services (496/506/509) with the S24
# amss20.bin; stock amss20.bin lacks them. Switch at runtime only (never at boot),
# keeping comma-separated stock dirs as fallback for bdwlan*/regdb/bdf files.
[ -f "$MODDIR/firmware_sepolicy.rule" ]
"$KSUD" sepolicy apply "$MODDIR/firmware_sepolicy.rule"
fw_root=$FIRMWARE_PATH
if [ -n "${FW_OVERRIDE_FW_DIR:-}" ]; then
    fw_root=$FW_OVERRIDE_FW_DIR
    [ -f "$fw_root/$FW_SUBDIR/$FW_FILE" ]
    if [ -n "${FW_OVERRIDE_SHA256:-}" ]; then
        [ "$(sha256sum "$fw_root/$FW_SUBDIR/$FW_FILE" | cut -d ' ' -f 1)" = "$FW_OVERRIDE_SHA256" ]
    fi
else
    [ -f "$fw_root/$FW_SUBDIR/$FW_FILE" ]
    [ "$(sha256sum "$fw_root/$FW_SUBDIR/$FW_FILE" | cut -d ' ' -f 1)" = "$FW_SHA256" ]
fi
chcon -R u:object_r:firmware_file:s0 "$fw_root"
printf '%s,%s' "$fw_root" "$FW_SEARCH_DIRS" >/sys/module/firmware_class/parameters/path
ckpt FIRMWARE_SELECT_DONE

phase=LOAD_PROVIDER
ckpt INSMOD_PROVIDER_BEGIN
# DRIVER_PARAMS contains only whitespace-separated key=value tokens.
/system/bin/insmod "$MODDIR/kmod/$DRIVER_KO" $DRIVER_PARAMS
ckpt INSMOD_PROVIDER_DONE
[ "$(cat "/sys/module/$DRIVER_MODULE/initstate")" = live ]
[ "$(cat "/sys/module/$DRIVER_MODULE/parameters/$DRIVER_PARAM_CHECK")" = Y ]
count=0
while [ ! -d /sys/class/net/wlan0 ]; do
    count=$((count+1))
    [ "$count" -lt 30 ]
    sleep 1
done

phase=WAIT_ORDINARY_WLAN
ckpt HAL_START_BEGIN
# Restoring the global switch only queues a framework transition. IFF_UP is
# published after ndo_open completes its WMI/service setup. Loading Wonder
# before this can fail its real GET_CAP with EOPNOTSUPP, even after insmod=0.
/system/bin/start "$WIFI_HAL_SERVICE"
/system/bin/start "$WPA_SERVICE"
android /system/bin/cmd wifi set-wifi-enabled enabled
ckpt WIFI_ENABLED
count=0
while :; do
    flags=$(cat /sys/class/net/wlan0/flags 2>/dev/null || echo 0)
    if [ "$((flags & 1))" = 1 ]; then break; fi
    count=$((count+1))
    [ "$count" -lt 45 ]
    sleep 1
done

phase=LOAD_CONSUMER
ckpt MAC80211_ENSURE_BEGIN
ensure_mac80211
ckpt INSMOD_WONDER_BEGIN
# wonder.ko allocates contiguous memory via ieee80211_register_hw; after long
# uptime compaction may be needed (bounded to 3 attempts).
wtry=0
while :; do
    if /system/bin/insmod "$MODDIR/kmod/wonder.ko" $WONDER_PARAMS; then
        break
    fi
    wtry=$((wtry+1))
    [ "$wtry" -lt 3 ] || false
    sync
    echo 1 >/proc/sys/vm/drop_caches 2>/dev/null || true
    echo 1 >/proc/sys/vm/compact_memory 2>/dev/null || true
    sleep 2
done
ckpt INSMOD_WONDER_DONE
count=0
while [ ! -r /proc/sys/net/wonder/wonder_enable ]; do
    count=$((count+1))
    [ "$count" -lt 15 ]
    sleep 1
done
[ "$(cat /proc/sys/net/wonder/wonder_enable)" = 0 ]
ckpt WONDER_ENABLE_BEGIN
printf '1\n' >/proc/sys/net/wonder/wonder_enable
ckpt WONDER_ENABLED
[ "$(cat /proc/sys/net/wonder/wonder_enable)" = 1 ]

phase=PUBLISH_BINDER
ckpt BRIDGE_PROBE_BEGIN
"$MODDIR/bin/xos_bridge" --probe "$XOS_ENGINE"
ckpt BRIDGE_PROBE_DONE

phase=RESTORE_PREFERENCES
ckpt RESTORE_BEGIN
restore_preferences
ckpt RESTORE_DONE

phase=PUBLISH_BINDER
ckpt BRIDGE_SERVE_BEGIN
"$MODDIR/bin/xos_bridge" --serve "$XOS_ENGINE" "$mishare_uid" &
child=$!
count=0
while :; do
    kill -0 "$child"
    if check_xos_service; then break; else service_rc=$?; fi
    # rc=1 means "not published yet"; rc=2 is a transient service-check timeout
    # and must not abort an otherwise successful activation.
    if [ "$service_rc" != 1 ]; then printf 'service_check_retry rc=%s\n' "$service_rc"; fi
    count=$((count+1))
    [ "$count" -lt 12 ]
    sleep 1
done

rm -f "$STATE/preferences"
sync
phase=READY
activation_complete=true
# Successful activation: consume the attempt marker and any one-shot arm file.
# Keep state/last_success so later boots auto-enable when
# AUTO_ENABLE_AFTER_SUCCESS=1 (set it to 0 in custom.conf for strict one-shot).
rm -f "$STATE/attempted" "$MODDIR/arm"
printf '%s\n' "$BOOT" >"$STATE/last_success"
sync
ckpt READY_OK
stop_kernel_capture
status '已就绪：使用小米原厂「与 Apple 设备互传」。'

# Block in wait, rather than polling or respawning a possibly quarantined stack.
# During Android shutdown init owns process teardown; no WLAN unload is attempted.
if wait "$child"; then child_rc=0; else child_rc=$?; fi
if [ -n "$(getprop sys.powerctl)" ]; then
    trap - EXIT HUP INT TERM
    exit 0
fi
phase=BACKEND_EXITED
printf 'backend_exit=%s\n' "$child_rc"
# No same-boot restart or unload: native ownership may need recovery. A fresh
# normal boot starts from stock.
status '互传服务已退出；本次开机停止接入，请重启或停用模块。'
false
