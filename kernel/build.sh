#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
set -eu

if [ "$#" -ne 2 ]; then
    echo 'Usage: kernel/build.sh WORKSPACE CLANG_BIN' >&2
    exit 2
fi

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
workspace=$(realpath "$1")
clang=$(realpath "$2")
kernel=$workspace/kernel
wlan=$workspace/wlan/qcacld-3.0
headers=$workspace/kernel-headers
wonder=$workspace/wonder
abi=$here/abi/dada
build_input=$here/wlan-profile
ipa=$here/headers/ipa
jobs=$(getconf _NPROCESSORS_ONLN)

if [ ! -f "$kernel/Makefile" ] || [ ! -f "$wlan/Makefile" ]; then
    echo 'Prepare the 6.6 workspace with kernel/setup.sh first.' >&2
    exit 2
fi
"$clang/clang" --version | grep '11368308'
mkdir -p "$headers" "$wonder" "$workspace/out-ko"
cp "$abi/config.boot" "$headers/.config"
cp "$here/wonder/Makefile" "$here"/wonder/*.c "$here"/wonder/*.h "$wonder/"

make_kernel() {
    make -C "$kernel" O="$headers" ARCH=arm64 LLVM="$clang/" LLVM_IAS=1 \
        LOCALVERSION=-gc4127a25dcf3 "$@"
}

make_kernel olddefconfig
make_kernel -j "$jobs" modules_prepare
test "$(make_kernel -s --no-print-directory kernelrelease)" = '6.6.118-4k-gc4127a25dcf3'
cp "$abi/kernel.exports.symvers" "$headers/Module.symvers"

common_flags='-DCONFIG_NL80211_TESTMODE=1 -DCONFIG_CFG80211_MODULE=1 -DCONFIG_MAC80211_MODULE=1'
make_kernel -j "$jobs" M="$wonder" CONFIG_ANDROID_WONDER=m \
    KBUILD_EXTRA_SYMBOLS="$abi/cfg80211.symvers $abi/mac80211.symvers" KCFLAGS="$common_flags" modules

symbols=
for name in cfg80211 cnss2 cnss_nl cnss_prealloc cnss_utils hwid ipam mac80211 \
    qcom_iommu_util qcom_va_minidump qmi_helpers rproc_qcom_common sched-walt; do
    symbols="$symbols $abi/$name.symvers"
done
flags="$common_flags -D__ANDROID_COMMON_KERNEL__ -DCONFIG_IPA3_MODULE=1 -DCONFIG_SCHED_WALT_MODULE=1"
flags="$flags -DCONFIG_ARM_SMMU_MODULE=1 -DCONFIG_QCOM_IOMMU_UTIL_MODULE=1 -DCONFIG_QCOM_RPROC_COMMON_MODULE=1"
flags="$flags -DCONFIG_QCOM_MINIDUMP_MODULE=1 -DCONFIG_QCOM_VA_MINIDUMP_MODULE=1 -DWALT_GET_CPU_TAKEN_SUPPORT"
flags="$flags -I$here/headers/vendor -include $build_input/module_config.h"
flags="$flags -include $wlan/configs/default_config.h -include $build_input/config_to_feature_guarded.h"

make_kernel -j "$jobs" M="$wlan" MODNAME=qca_cld3_peach_v2 CHIP_NAME=peach_v2 \
    CONFIG_QCA_CLD_WLAN=m CONFIG_WLAN_FEATURE_WONDER_PASSTHROUGH=y \
    CONFIG_QCA_WIFI_ISOC=0 CONFIG_QCA_WIFI_2_0=1 WLAN_ROOT="$wlan" \
    WLAN_COMMON_ROOT=cmn WLAN_COMMON_INC="$workspace/wlan/qca-wifi-host-cmn" \
    WLAN_FW_API="$workspace/wlan/fw-api" WLAN_PLATFORM_INC="$workspace/wlan/platform/inc" \
    CONFIG_QCA_CLD_WLAN_PROFILE=sun_gki_peach-v2 CONFIG_IPA_OUT_OF_TREE=y \
    DATA_IPA_INC="$ipa" DATA_IPA_UAPI_INC="$ipa/uapi" KBUILD_EXTRA_SYMBOLS="$symbols" \
    KCFLAGS="$flags" modules

cp "$wonder/wonder.ko" "$workspace/out-ko/wonder.ko"
"$clang/llvm-strip" --strip-debug -o "$workspace/out-ko/qca_cld3_peach_v2.ko" "$wlan/qca_cld3_peach_v2.ko"
sha256sum "$workspace/out-ko/wonder.ko" "$workspace/out-ko/qca_cld3_peach_v2.ko"
