#!/system/bin/sh
set -u
umask 077
MODDIR=${0%/*}
. "$MODDIR/config.sh"
mkdir -p "$LOGDIR" "$STATE" 2>/dev/null || true
exec >>"$LOGDIR/boot-completed.log" 2>&1
chmod 600 "$LOGDIR/boot-completed.log" 2>/dev/null || true
boot=$(cat /proc/sys/kernel/random/boot_id)
printf '\n=== boot %s ===\n' "$boot"
[ "$(getprop sys.boot_completed 2>/dev/null)" = 1 ] || { printf 'not boot completed\n'; exit 0; }
if [ -e "$STATE/attempted" ]; then
    printf 'armed attempt pending boot=%s\n' "$boot"
fi
printf '%s\n' "$boot" >"$STATE/boot_completed"
chmod 600 "$STATE/boot_completed" 2>/dev/null || true
if reply=$(cmd wifi status 2>&1); then rc=0; else rc=$?; fi
printf '%s\n' "$reply"
printf 'WIFI_STATUS_EXIT=%s\n' "$rc"
