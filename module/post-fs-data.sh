#!/system/bin/sh
set -eu
umask 077
MODDIR=${0%/*}
cd "$MODDIR"
. ./config.sh
trap 'finish_boot_step POST_FS' EXIT
mkdir -p "$LOGDIR" "$STATE"
chmod 700 "$LOGDIR" "$STATE"
rm -f "$STATE/committed" "$STATE/boot_completed"
exec >>"$LOGDIR/post-fs-data.log" 2>&1
boot=$(cat /proc/sys/kernel/random/boot_id)
printf '\n=== boot %s ===\n' "$boot"
printf 'firmware_path=%s\n' "$(cat /sys/module/firmware_class/parameters/path 2>/dev/null || true)"
if [ -e "$MODDIR/disable" ]; then
    printf 'module disabled; skip\n'
    exit 0
fi
if [ -e "$STATE/attempted" ]; then
    previous=$(cat "$STATE/attempted" 2>/dev/null || printf 'unknown')
    printf 'CRASH_GUARD previous_attempt=%s current_boot=%s; disabling module\n' "$previous" "$boot"
    printf '<6>MIAIRDROP_CRASH_GUARD previous=%s current=%s\n' "$previous" "$boot" >/dev/kmsg || true
    touch "$MODDIR/disable"
    rm -f "$MODDIR/arm" "$STATE/attempted"
    sync
    exit 0
fi
if ! is_armed; then
    printf 'not armed; keeping stock WLAN and firmware\n'
    exit 0
fi
if [ ! -e "$MODDIR/arm" ]; then
    printf 'auto-enabled after previous success (last_success=%s)\n' "$(cat "$STATE/last_success" 2>/dev/null || true)"
fi
check_platform
[ -e /dev/.booting ]
[ "$(getprop sys.boot_completed)" != 1 ]
[ "$(readlink /proc/self/ns/mnt)" = "$(readlink /proc/1/ns/mnt)" ]
# Boot never changes firmware_class.path: only validate the staged firmware and
# arm this boot once. If reboot happens before controller clears attempted,
# CRASH_GUARD disables the module instead of retrying.
for directory in /data /data/adb /data/adb/modules "$MODDIR" "$FIRMWARE_PATH" "$FIRMWARE_PATH/$FW_SUBDIR"; do
    [ -d "$directory" ] && [ ! -L "$directory" ]
done
image=$FIRMWARE_PATH/$FW_SUBDIR/$FW_FILE
[ -f "$image" ] && [ ! -L "$image" ]
[ "$(sha256sum "$image" | cut -d ' ' -f 1)" = "$FW_SHA256" ]
chcon -R u:object_r:firmware_file:s0 "$FIRMWARE_PATH"
printf '%s\n' "$boot" >"$STATE/attempted"
printf '%s\n' "$boot" >"$STATE/armed_boot"
sync
printf '<6>MIAIRDROP_ARMED boot=%s\n' "$boot" >/dev/kmsg || true
