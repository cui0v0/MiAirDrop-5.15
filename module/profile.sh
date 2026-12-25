# 设备档案：小米 13 Ultra（ishtar，SM8550/kalama 平台，kiwi_v2 无线芯片，5.15 内核）。
# config.sh 在开机脚本中读取本文件；tools/build.py 打包时原样放入 ZIP。
#
# 本文件保持固定的 KEY=value 单行格式（tools/build.py 静态解析），
# 运行时细节集中在 config.sh.in 的集中配置块中，便于后续维护与升级适配。

PROFILE_NAME=ishtar_kiwi_v2
PROFILE_SUMMARY='小米 13 Ultra（ishtar，SM8550/kalama，kiwi_v2，5.15 内核）'

# 平台门槛：按芯片平台与 WLAN 厂商匹配，不硬编码唯一 ro.product.device，
# 方便同平台（kalama + kiwi_v2）设备复用；需要严格限定机型时可自行追加 ro.product.device=...。
PLATFORM_PROPS='ro.board.platform=kalama ro.hardware.wlan.vendor=qcom ro.hardware.wlan.chip=kiwi_v2'

# 允许的内核系列（uname -r 前缀）。只校验 5.15 系列，不锁死精确小版本号。
KERNEL_SERIES=5.15
# 留空 = 不因小版本号不同拒绝运行；.ko 能否加载由 MODVERSIONS vermagic 后缀与符号 CRC 决定。
KERNEL_RELEASE=

# 原厂与替换后的 WLAN 驱动模块名（/sys/module/<名字>，/proc/modules 首列）。
# ishtar 原厂 qca_cld3_kiwi_v2.ko 的内部模块名就是 kiwi_v2（已核实）。
DRIVER_MODULE=kiwi_v2
# ZIP 内替换驱动的文件名（S24 qcacld-3.0 以 MODNAME=kiwi_v2 编译，文件名沿用 qca_cld3_kiwi_v2.ko）。
DRIVER_KO=qca_cld3_kiwi_v2.ko

# 加载替换驱动时传入的模块参数：只写编译产物 .modinfo 中实际存在的参数。
# wonder_dual_sta=1：小米「双 WLAN 加速」会在同一射频上保留两个非 MLO STA（wlan0+wlan1），
# S24 原生驱动此时拒绝 Wonder tap（"STA+STA present"）。该参数只放宽“恰好两个非 MLO STA”
# 这一种情况（>2 个 STA 仍拒绝，后续并发/MCC+跳频检查照常生效）；单 STA 场景完全不触发该门禁。
DRIVER_PARAMS='prealloc_disabled=1 qdf_log_dump_at_kernel_enable=1 wonder_dual_sta=1'
# 加载后必须读为 Y 的模块参数。
DRIVER_PARAM_CHECK=prealloc_disabled

# 固件目录：firmware/<FW_TOKEN>/<FW_SUBDIR>/<FW_FILE>。
# FW_TOKEN 取 S24 EZIF amss20.bin 的 SHA-256 前 16 位（37d409044902fb5e...）。
FW_TOKEN=37d409044902fb5e
# cnss2 通过 "kiwi/" 前缀请求固件（cnss_pci_add_fw_prefix_name），所以路径含 kiwi/ 子目录。
FW_SUBDIR=kiwi
FW_FILE=amss20.bin
# 可选的固件字符串版本标识（用于人工核对日志，默认不强制比对 dmesg 十六进制版本号）。
FW_BUILD_ID=1.0_V2.0_SILICONZ-1.149480.41.168922.74

# fw_class 运行时回退搜索目录（逗号分隔，固件模块目录排在最前）：
# 模块目录只提供 kiwi/amss20.bin，其余 bdwlan*/regdb/INI 文件从原厂固件分区读取，
# 原厂文件永不落盘覆盖。
FW_SEARCH_DIRS=/vendor/firmware_mnt/image,/vendor/firmware_mnt/image/kiwi,/vendor/firmware

# WLAN INI 相对路径：MODNAME=kiwi_v2 -> MULTI_IF_NAME="kiwi_v2" -> wlan/qca_cld/kiwi_v2/。
INI_REL=wlan/qca_cld/kiwi_v2

# 停启 Wi-Fi 时使用的 init 服务名。
WIFI_HAL_SERVICE=vendor.wifi_hal_legacy
WPA_SERVICE=wpa_supplicant

# vermagic 后缀：MODVERSIONS 下内核 same_magic() 忽略第一个空格前的内核版本号段，
# 只比对 'SMP preempt mod_unload modversions aarch64'（与原机内核配置一致）。
KERNEL_VERMAGIC='5.15.197-android13-8-00017-g6a42d5ffa908-ab15936251 SMP preempt mod_unload modversions aarch64'

# 所有字段均已在本机 prop / 采集 blob / 固件二进制中核实。
PROFILE_UNVERIFIED=''
