#!/system/bin/sh
# 在全局挂载命名空间（init 所在的命名空间）中提取 qca_cld3_kiwi_v2.ko 及依赖模块，并导出符号 CRC 表。
# 输出默认写入 /data/local/tmp/miairdrop-driver，不做任何永久系统修改。
set -u

OUT=${1:-/data/local/tmp/miairdrop-driver}
mkdir -p "$OUT"
chmod 0755 "$OUT" 2>/dev/null || true

if [ "${IN_NS:-0}" != 1 ] && command -v nsenter >/dev/null 2>&1; then
    IN_NS=1
    export IN_NS
    exec nsenter -t 1 -m sh "$0" "$OUT"
fi
if [ "${IN_NS:-0}" != 1 ] && [ -x /system/bin/nsenter ]; then
    IN_NS=1
    export IN_NS
    exec /system/bin/nsenter -t 1 -m /system/bin/sh "$0" "$OUT"
fi

echo '== 从 modules.dep 提取 WLAN 相关 .ko 列表 =='
dep_file=/vendor/lib/modules/modules.dep
[ -f "$dep_file" ] || dep_file=/vendor_dlkm/lib/modules/modules.dep

targets=$(grep -i -E 'kiwi|cnss|wlan_firmware|mhi\.ko|pci-msm' "$dep_file" 2>/dev/null | tr ': ' '\n\n' | grep '\.ko$' | sort -u)
echo "$targets"

for path in $targets; do
    name=$(basename "$path")
    # 优先在原始路径找（例如 /vendor/lib/modules/xxx.ko），找不到再去 vendor_dlkm 同名目录找
    found=
    for cand in "$path" "/vendor_dlkm/lib/modules/$name" "/vendor/lib/modules/$name" "/odm/lib/modules/$name"; do
        if [ -f "$cand" ]; then
            found=$cand
            break
        fi
    done
    if [ -n "$found" ]; then
        cp "$found" "$OUT/$name" 2>/dev/null && chmod 0644 "$OUT/$name"
        v=$(strings "$found" 2>/dev/null | grep -m1 '^vermagic=' | cut -d= -f2-)
        echo "已复制 $found -> $name (vermagic=$v)"
    else
        echo "未找到 $path"
    fi
done

# 明确再按本名找一次 qca_cld3_kiwi_v2.ko
for cand in /vendor/lib/modules/qca_cld3_kiwi_v2.ko /vendor_dlkm/lib/modules/qca_cld3_kiwi_v2.ko; do
    if [ -f "$cand" ] && [ ! -f "$OUT/qca_cld3_kiwi_v2.ko" ]; then
        cp "$cand" "$OUT/qca_cld3_kiwi_v2.ko" && chmod 0644 "$OUT/qca_cld3_kiwi_v2.ko"
        echo "补充复制成功：$cand"
    fi
done

echo '== 导出 Module.symvers（若系统保留）=='
for f in /vendor/lib/modules/Module.symvers /vendor_dlkm/lib/modules/Module.symvers /odm/lib/modules/Module.symvers; do
    if [ -f "$f" ]; then
        cp "$f" "$OUT/Module.symvers" && chmod 0644 "$OUT/Module.symvers"
        wc -l "$OUT/Module.symvers"
        break
    fi
done
# 提取当前已加载内核模块列表及其 vermagic，方便核对内核 ABI
echo '== 导出各模块 __versions 段用的符号 CRC 由 Mac 端读取 .ko 生成 =='
chmod 0644 "$OUT"/* 2>/dev/null || true
ls -la "$OUT"
echo '完成。'
