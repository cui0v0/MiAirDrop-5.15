#!/system/bin/sh
# 在设备上以 root 运行，只读，不改动任何文件：
#   adb push tools/device-probe.sh /data/local/tmp/
#   adb shell su -c 'sh /data/local/tmp/device-probe.sh'
# 打印 module/profile.sh 中 [待读] 字段的实测值。脚本自身不写 profile.sh。
set -u

PACKAGE=com.miui.mishare.connectivity
# 驱动模块名不一定以 qca 开头（实测日志前缀为 kiwi_v2），所以放宽匹配。
DRIVER_PATTERN='qca|wlan|kiwi|mango'
DT=/sys/firmware/devicetree/base
[ -d "$DT" ] || DT=/proc/device-tree

section() { printf '\n== %s ==\n' "$1"; }
prop() { getprop "$1" 2>/dev/null; }
first() { sed -n '1p'; }
vermagic_of() {
    value=$(modinfo -F vermagic "$1" 2>/dev/null | first)
    [ -n "$value" ] || value=$(strings "$1" 2>/dev/null | grep -m1 '^vermagic=' | cut -d= -f2-)
    [ -n "$value" ] || value=$(grep -a -m1 -o 'vermagic=[^[:cntrl:]]*' "$1" 2>/dev/null | cut -d= -f2-)
    printf '%s' "$value"
}

section '设备与内核'
for key in ro.product.device ro.product.model ro.board.platform ro.hardware.wlan.vendor \
    ro.hardware.wlan.chip ro.build.version.release ro.build.version.sdk ro.crypto.type ro.crypto.state; do
    printf '%s=%s\n' "$key" "$(prop "$key")"
done
printf 'uname -r=%s\n' "$(uname -r)"
printf 'uname -v=%s\n' "$(uname -v)"
printf '/proc/config.gz：%s\n' "$([ -r /proc/config.gz ] && printf '可读' || printf '不存在')"
if [ -r /proc/config.gz ]; then
    printf '关键内核配置：\n'
    (zcat /proc/config.gz 2>/dev/null || gunzip -c /proc/config.gz 2>/dev/null) \
        | grep -E '^CONFIG_(FW_LOADER|CNSS|QCA_CLD|MODVERSIONS|MODULE_SIG|KALLSYMS|LOCALVERSION)' | head -n 40
fi
printf 'cmdline 中的 firmware_class：%s\n' "$(tr ' ' '\n' </proc/cmdline 2>/dev/null | grep firmware_class)"
for byname in /dev/block/by-name /dev/block/platform/*/by-name; do
    [ -d "$byname" ] && ls -l "$byname"/*boot* "$byname"/vbmeta* 2>/dev/null
done

section 'KernelSU（preinit 需要 flags 的 0x20 位）'
if [ -x /data/adb/ksud ]; then
    /data/adb/ksud debug info 2>&1
else
    printf '未找到 /data/adb/ksud\n'
fi

section 'WLAN 驱动模块'
modules=$(cat /proc/modules 2>/dev/null)
candidates=$(printf '%s\n' "$modules" | awk '{ print $1 }' | grep -E "$DRIVER_PATTERN")
printf '已加载模块总数：%s\n' "$(printf '%s\n' "$modules" | grep -c .)"
printf '名字匹配 %s 的已加载模块：\n%s\n' "$DRIVER_PATTERN" "${candidates:-<无>}"
for module in $candidates; do
    printf '%s: initstate=%s refcnt=%s holders=[%s]\n  参数=%s\n' "$module" \
        "$(cat "/sys/module/$module/initstate" 2>/dev/null)" \
        "$(cat "/sys/module/$module/refcnt" 2>/dev/null)" \
        "$(ls "/sys/module/$module/holders" 2>/dev/null | tr '\n' ' ')" \
        "$(ls "/sys/module/$module/parameters" 2>/dev/null | tr '\n' ' ')"
done
printf 'wlan0 所属模块（仅供参考）：%s\n' "$(readlink /sys/class/net/wlan0/device/driver/module 2>/dev/null)"
printf '/sys/module 下名字匹配 %s 的目录（含内置驱动）：\n' "$DRIVER_PATTERN"
ls -d /sys/module/* 2>/dev/null | sed 's#.*/##' | grep -E "$DRIVER_PATTERN"
printf 'kallsyms 中 kiwi_v2 相关的符号（前 20 个）：\n'
grep 'kiwi_v2' /proc/kallsyms 2>/dev/null | head -n 20

section '驱动 .ko 与 vermagic'
for dir in /vendor/lib/modules /vendor_dlkm/lib/modules /odm/lib/modules /system/lib/modules /product/lib/modules; do
    [ -d "$dir" ] || continue
    printf '%s：%s 个 .ko\n' "$dir" "$(find "$dir" -name '*.ko' 2>/dev/null | wc -l)"
done
ko_list=$(find /vendor /vendor_dlkm /odm -name '*.ko' 2>/dev/null | grep -E 'kiwi|qca_cld|wlan\.ko')
if [ -n "$ko_list" ]; then
    for ko in $ko_list; do
        printf '%s\n  vermagic=%s\n' "$ko" "$(vermagic_of "$ko")"
    done
else
    printf '在 /vendor、/odm 下没有找到名字匹配 %s 的 .ko。\n' "$DRIVER_PATTERN"
    printf '若驱动是模块，它多半在 vendor_boot 分区的 ramdisk 里，需要导出 vendor_boot.img 才能取出。\n'
fi

section '固件路径'
fw_path=$(cat /sys/module/firmware_class/parameters/path 2>/dev/null)
printf '当前 /sys/module/firmware_class/parameters/path=[%s]\n' "$fw_path"
printf 'init.rc 中对 firmware_class 的写入（若在 preinit 之后写入，模块无法接管）：\n'
grep -rn 'firmware_class' /vendor/etc/init /odm/etc/init /system/etc/init 2>/dev/null
printf '设备树中启用固件前缀的属性（qcom,converged-dt / qcom,same-dt-multi-dev / qcom,multi-wlan-exchg）：\n'
find -L "$DT" -maxdepth 8 \( -name 'qcom,converged-dt' -o -name 'qcom,same-dt-multi-dev' \
    -o -name 'qcom,multi-wlan-exchg' \) 2>/dev/null
printf '设备树中 cnss/wlan 节点的 compatible：\n'
for node in $(find -L "$DT" -maxdepth 8 -type d \( -name '*cnss*' -o -name '*wlan*' -o -name '*wifi*' \) 2>/dev/null); do
    if [ -f "$node/compatible" ]; then
        printf '%s: %s\n' "$node" "$(tr '\0' ' ' <"$node/compatible" 2>/dev/null)"
    else
        printf '%s: (无 compatible 属性)\n' "$node"
    fi
done
printf '原厂固件文件：\n'
image=
seen=
roots=
for root in "$fw_path" /odm/firmware /vendor/firmware /vendor/firmware_mnt /system/etc/firmware \
    /product/firmware /vendor/etc/firmware; do
    [ -n "$root" ] && [ -d "$root" ] || continue
    case " $roots " in
        *" $root "*) continue ;;
    esac
    roots="$roots $root"
done
# Without an operand find would search the current directory.
[ -n "$roots" ] || roots=/nonexistent
for found in $(find $roots -type f \( -name 'amss20*' -o -name 'kiwi*.bin' \) 2>/dev/null); do
    case " $seen " in
        *" $found "*) continue ;;
    esac
    seen="$seen $found"
    printf '%s  %s\n' "$(sha256sum "$found" 2>/dev/null | cut -d ' ' -f 1)" "$found"
    [ -n "$image" ] || image=$found
done
[ -n "$image" ] || printf '在 %s 下没有找到 amss20*.bin 或 kiwi*.bin\n' "$roots"
printf 'WLAN INI 所在目录：\n'
ls -la /vendor/firmware/wlan/qca_cld /vendor/firmware/wlan/qca_cld/* 2>&1

section 'WLAN INI'
# 驱动按 wlan/qca_cld/<模块名>/WCNSS_qcom_cfg.ini 请求，优先按驱动模块名匹配。
ini=
if [ -f /vendor/firmware/wlan/qca_cld/kiwi_v2/WCNSS_qcom_cfg.ini ]; then
    ini=/vendor/firmware/wlan/qca_cld/kiwi_v2/WCNSS_qcom_cfg.ini
fi
[ -n "$ini" ] || ini=$(find /vendor/firmware /odm/firmware -path '*/wlan/qca_cld/*/WCNSS_qcom_cfg.ini' 2>/dev/null | first)
printf '%s -> %s\n' "${ini:-未找到 WCNSS_qcom_cfg.ini}" "$(readlink -f "$ini" 2>/dev/null)"
sha256sum /vendor/etc/wifi/kiwi_v2/WCNSS_qcom_cfg.ini /vendor/etc/wifi/kiwi/WCNSS_qcom_cfg.ini 2>/dev/null

section 'Wi-Fi 服务'
getprop | grep -E '^\[init\.svc\..*(wifi|wpa|supplicant)'
printf 'init.rc 中的服务定义：\n'
grep -rhn -E '^service .*(wifi|wpa)' /vendor/etc/init /odm/etc/init 2>/dev/null

section '小米互传'
dumpsys package "$PACKAGE" 2>/dev/null | grep -E 'versionCode|versionName|targetSdk|seinfo|userId='
printf '运行中进程的 SELinux 域：\n'
ps -AZ 2>/dev/null | grep "$PACKAGE"

section '内核日志（cnss 与固件相关）'
dmesg 2>/dev/null | grep -i -E 'amss20|firmware build version|direct-load|fw file|fw name|request.*firmware' | tail -n 30
printf -- '--- 驱动加载与 /data 挂载的先后（比较行首方括号里的时间）---\n'
dmesg 2>/dev/null | grep -E 'Loading driver|START LOADING|DRIVER LOADED|cnss2' | head -n 40
printf -- '--- 文件系统挂载 ---\n'
dmesg 2>/dev/null | grep -i -E 'f2fs|ext4' | head -n 20

section '结论（核对后手工写入 module/profile.sh）'
driver=kiwi_v2
printf 'DRIVER_MODULE=%s\n' "$driver"
printf 'KERNEL_RELEASE=%s\n' "$(uname -r)"
printf 'DRIVER_MODULE=%s\n' "${driver:-<未确定：只有唯一一个名字匹配 $DRIVER_PATTERN 的已加载模块时才能自动判定>}"
printf 'DRIVER_KO=%s\n' "${driver:+$driver.ko}"
vermagic=
if [ -n "$driver" ]; then
    ko=$(printf '%s\n' "$ko_list" | grep -E "/${driver}[.]ko\$" | first)
    [ -n "$ko" ] && vermagic=$(vermagic_of "$ko")
fi
printf 'KERNEL_VERMAGIC=%s\n' "${vermagic:-<未确定>}"
if [ -z "$fw_path" ]; then
    printf 'FW_STOCK_PATHS=<当前为空：init.rc 未写入，保持任意非空值即可>\n'
else
    printf 'FW_STOCK_PATHS=%s\n' "$fw_path"
fi
subdir=
if [ -n "$fw_path" ]; then
    case "$image" in
        "$fw_path"/*)
            relative=${image#"$fw_path"/}
            if [ "$relative" != "$image" ] && [ "${relative%/*}" != "$relative" ]; then
                subdir=${relative%/*}
            fi
            ;;
    esac
fi
printf 'FW_SUBDIR=%s\n' "$subdir"
if [ -n "$ini" ]; then
    relative=${ini#*/wlan/qca_cld/}
    printf 'INI_REL=wlan/qca_cld/%s\n' "${relative%/*}"
else
    printf 'INI_REL=<未找到>\n'
fi
printf 'WIFI_HAL_SERVICE / WPA_SERVICE=<从上面的 init.svc 与 init.rc 定义中判断>\n'
printf 'FW_BUILD_ID=<使用替换固件首次开机后，从 dmesg 的 "Firmware build version" 行读取>\n'
