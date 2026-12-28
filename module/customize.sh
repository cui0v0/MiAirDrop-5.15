#!/system/bin/sh
[ "$KSU" = true ] || abort '本模块仅支持 KernelSU'
# The installer only defines MODPATH; runtime scripts derive MODDIR from $0.
MODDIR=$MODPATH
. "$MODPATH/config.sh"
check_platform || abort '平台或内核不符合要求。'
/system/bin/dumpsys package "$PACKAGE" 2>/dev/null | awk -v minimum="$MISHARE_MIN_VERSION_CODE" -f "$MODPATH/check-version.awk" || abort '请安装小米互传 5.4.4 或更新版本。'
# The module name comes from the profile; stop here when it does not match the device.
# /proc/modules only lists loadable modules, so a built-in driver is rejected here.
if [ ! -d "/sys/module/$DRIVER_MODULE" ] || ! grep -q "^$DRIVER_MODULE " /proc/modules; then
    printf '已加载的候选模块：%s\n' \
        "$(grep -E 'qca|wlan|kiwi|mango' /proc/modules 2>/dev/null | cut -d ' ' -f 1 | tr '\n' ' ')" >&2
    abort "未找到可卸载的 WLAN 驱动模块 ${DRIVER_MODULE}，请确认 profile.sh。"
fi
# The service is registered in the default context, so the app's own domain needs
# service_manager find. The platform_app_<targetSdk> type is vendor-defined and
# absent on some policies; KernelSU skips rules that reference unknown types.
mishare_target_sdk=$(/system/bin/dumpsys package "$PACKAGE" 2>/dev/null | awk '
    $1 == "Packages:" { installed=1; next }
    $1 == "Hidden" && $2 == "system" && $3 == "packages:" { exit }
    installed {
        for (i = 1; i <= NF; i++) {
            if ($i ~ /^targetSdk(Version)?=[0-9]+$/) {
                sub(/^[^=]+=/, "", $i)
                print $i
                exit
            }
        }
    }')
case "$mishare_target_sdk" in
    ''|*[!0-9]*)
        # Fallback: scan the whole dump (ignoring section headers) in case the
        # package section header name differs on future HyperOS versions.
        mishare_target_sdk=$(/system/bin/dumpsys package "$PACKAGE" 2>/dev/null | awk '
            $1 == "Hidden" && $2 == "system" && $3 == "packages:" { exit }
            {
                for (i = 1; i <= NF; i++) {
                    if ($i ~ /^targetSdk(Version)?=[0-9]+$/) {
                        sub(/^[^=]+=/, "", $i)
                        print $i
                        exit
                    }
                }
            }')
        ;;
esac
case "$mishare_target_sdk" in
    ''|*[!0-9]*) abort '无法读取小米互传的 targetSdk（dumpsys package 中未找到 targetSdk 字段）。' ;;
esac
{
    printf 'allow platform_app default_android_service service_manager find\n'
    printf 'allow platform_app_%s default_android_service service_manager find\n' "$mishare_target_sdk"
    cat "$MODPATH/firmware_sepolicy.rule"
} >"$MODPATH/sepolicy.rule" || abort '无法写入 sepolicy.rule。'
"$KSUD" sepolicy apply "$MODPATH/firmware_sepolicy.rule" 2>/dev/null || true
set_perm_recursive "$MODPATH" 0 0 0755 0644
for script in post-fs-data.sh boot-completed.sh service.sh controller.sh; do
    set_perm "$MODPATH/$script" 0 0 0755
done
set_perm "$MODPATH/bin/xos_bridge" 0 0 0755
mkdir -p "$STATE"
set_perm_recursive "$MODPATH/state" 0 0 0700 0600
set_perm_recursive "$MODPATH/firmware" 0 0 0755 0644 u:object_r:firmware_file:s0
/system/bin/pm grant "$PACKAGE" android.permission.NETWORK_FACTORY || abort '无法授予小米互传所需权限。'
# Official packages arm the first boot during install; no manual su is needed.
# Successful activation consumes arm and records state/last_success, while a
# controlled failure or crash still rolls back / triggers CRASH_GUARD.
rm -f "$MODPATH/disable" "$MODPATH/arm" "$STATE/attempted"
printf '' >"$MODPATH/arm" || abort '无法写入首次启用标记。'
set_perm "$MODPATH/arm" 0 0 0644
ui_print '安装完成，重启后将自动启用 MiAirDrop（安全护栏生效，异常会自动停用并恢复原厂 Wi-Fi）。'
