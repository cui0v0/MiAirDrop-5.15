#!/system/bin/sh
# 极速采集脚本（5 秒左右完成，不做任何全盘 find，不会被执行器超时杀掉）。
# 只读系统分区，只写输出目录。
#
# 在电脑上执行（注意：不要加 &>/dev/null 或 exit）：
#   adb push tools/collect-blobs.sh /data/local/tmp/collect-blobs.sh
#   adb shell su -c 'sh /data/local/tmp/collect-blobs.sh'
#   adb pull /data/local/tmp/miairdrop-blobs ./
set -u

OUT=${1:-/data/local/tmp/miairdrop-blobs}
mkdir -p "$OUT" 2>/dev/null || OUT=/sdcard/Download/miairdrop-blobs
mkdir -p "$OUT"
chmod 0755 "$OUT" 2>/dev/null || true

if [ -d /data/adb/modules ]; then
    # 若运行在 KernelSU/Magisk 的 mount namespace 隔离下，尽量恢复全局挂载视图，
    # 以便看到 /vendor_dlkm 里真正存放的 .ko。
    nsenter -t 1 -m true 2>/dev/null || true
fi

SUMMARY="$OUT/SUMMARY.txt"
exec >"$SUMMARY" 2>&1

echo '== 1. 复制原厂固件与 INI =='
for f in \
    /vendor/firmware_mnt/image/kiwi/amss20.bin \
    /vendor/etc/wifi/kiwi_v2/WCNSS_qcom_cfg.ini \
    /vendor/firmware/wlan/qca_cld/kiwi_v2/WCNSS_qcom_cfg.ini; do
    if [ -f "$f" ]; then
        name=$(basename "$f")
        cp -L "$f" "$OUT/$name" 2>/dev/null || cp "$f" "$OUT/$name"
        ls -la "$OUT/$name"
        sha256sum "$OUT/$name" 2>/dev/null
    else
        echo "缺少 $f"
    fi
done
ls -la /vendor/firmware_mnt/image/kiwi/ 2>/dev/null || true

echo '== 2. 只读 dd 导出当前槽位启动分区 =='
slot=$(getprop ro.boot.slot_suffix)
[ -n "$slot" ] || slot=_a
for part in boot vendor_boot init_boot; do
    node="/dev/block/by-name/${part}${slot}"
    if [ ! -e "$node" ]; then
        node="/dev/block/by-name/$part"
    fi
    if [ -e "$node" ]; then
        echo "dd $node -> $OUT/${part}.img"
        dd if="$node" of="$OUT/${part}.img" bs=4194304 2>/dev/null
        ls -la "$OUT/${part}.img"
        sha256sum "$OUT/${part}.img" 2>/dev/null
    else
        echo "未找到节点 $node"
    fi
done

echo '== 3. 在 vendor_dlkm / 全局命名空间直接点名路径找 kiwi_v2.ko =='
# 不做 find，只查固定目录列表，立即返回。
ko=
for dir in \
    /vendor_dlkm/lib/modules \
    /vendor_dlkm/lib/modules/$(uname -r) \
    /vendor/lib/modules \
    /vendor/lib/modules/$(uname -r) \
    /odm/lib/modules \
    /lib/modules; do
    if [ -f "$dir/kiwi_v2.ko" ]; then
        ko="$dir/kiwi_v2.ko"
        break
    fi
done
# 也试一次 init 进程的挂载命名空间（绕过 su 的 mount isolation）
if [ -z "$ko" ] && command -v nsenter >/dev/null 2>&1; then
    ko=$(nsenter -t 1 -m -- ls /vendor_dlkm/lib/modules/kiwi_v2.ko 2>/dev/null || true)
fi

if [ -n "$ko" ] && [ -f "$ko" ]; then
    cp "$ko" "$OUT/kiwi_v2.ko"
    chmod 0644 "$OUT/kiwi_v2.ko"
    echo "找到并复制 $ko"
    strings "$ko" 2>/dev/null | grep -m1 '^vermagic=' || true
else
    echo '固定路径未找到 kiwi_v2.ko；请从上面导出的 vendor_boot.img 解包获取（脚本外处理）。'
fi

echo '== 4. 关键内核编译信息 =='
if [ -r /proc/config.gz ]; then
    zcat /proc/config.gz >"$OUT/kernel.config" 2>/dev/null || true
    cp /proc/config.gz "$OUT/config.gz" 2>/dev/null || true
fi
getprop ro.build.version.incremental 2>/dev/null
getprop ro.vendor.build.fingerprint 2>/dev/null
uname -a

chmod 0644 "$OUT"/* 2>/dev/null || true
echo "完成。输出目录：$OUT"
