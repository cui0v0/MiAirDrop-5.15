#!/system/bin/sh
set -eu
MODDIR=${0%/*}
umask 077
. "$MODDIR/config.sh"
mkdir -p "$LOGDIR" "$STATE" 2>/dev/null || true
# Dormant by default. Only an authorized boot (one-shot arm file, or a previous
# successful activation with AUTO_ENABLE_AFTER_SUCCESS=1) with a current attempt
# marker may start the controller.
[ ! -e "$MODDIR/disable" ] || exit 0
is_armed || exit 0
boot=$(cat /proc/sys/kernel/random/boot_id)
[ -f "$STATE/attempted" ] || exit 0
[ "$(cat "$STATE/attempted")" = "$boot" ] || exit 0
/data/adb/ksu/bin/busybox nohup /data/adb/ksu/bin/busybox sh \
    "$MODDIR/controller.sh" </dev/null >>"$LOGDIR/controller.log" 2>&1 &
