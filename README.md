# MiAirDrop 5.15（小米 13 Ultra `ishtar` / SM8550 `kalama` / `kiwi_v2`）

本目录是 [MiAirDrop 6.6](https://github.com/ColdLemonTea/MiAirDrop-6.6)（基线 `wxxsfxyzm/MiAirDrop`）在 **5.15 内核**上的 KernelSU 适配，目标设备为**小米 13 Ultra（`ishtar`，2304FPN6DC）**。LSPosed 模块源码与上游保持 0 修改，直接沿用。

> **最高设计原则**：**保留未来小米「互联 / 小米互传」App 更新时的兼容性，不需要过多的二次适配。**
> 凡是小米 App 直接交互的契约（Wonder 内核 ABI、XOS Binder 服务、XOS Binder 命令/事件、`xos_bridge`、LSPosed）一律保持上游原样；硬件/内核差异与上游 wxx 速率补丁移植全部收敛到内核 provider 薄适配层、`profile.sh`、`config.sh` 与 `xos_engine` 速率配置。`xos_bridge` 仅在 `session.cpp` 增加 native start 失败后的自动清理恢复（Binder 协议/方法/状态字符串语义不变）；LSPosed 仍为 0 修改。`xos_engine` 的本地适配：创建 `xos0` 时关闭 IPv6 DAD、热点/异频 Wi-Fi 下的 AWDL 信道跳频检测、Wi-Fi 自动启用竞态下的 STA 关联等待与有限重试、以及按上游 wxx 878154c 移植的 5 GHz 默认 VHT80 NSS2 MCS9 速率掩码（`wnl_set_tx_rate_mask`、`debug.miairdrop.xos_mcs/xos_preamble/xos_gi`），不改任何小米 App 交互契约。

## 1. 最终架构

最终实现采用 **S24 官方驱动 + S24 官方 Wonder 固件 + 上游 `wonder` 消费者 + 上游 XOS 用户态**方案（不再使用早期设计中的 preinit 开机换固件）：

```text
小米互传 App（com.miui.mishare.connectivity，未来任意 >=5.4.4 版本）
        | AIDL Binder: com.domestic.xoscomm.IDomesticXOsComm/default
        v
xos_bridge（上游 + 失败启动自动清理恢复）──► xos_engine 内置 AWDL 引擎（上游 + 5.15 TAP DAD / 信道跳频 / 关联等待与重试 / wxx 速率掩码适配，builtin）
        | netlink（nl80211 vendor cmds）
        v
wonder.ko（上游 Wonder 消费者：仅在 wondertap_internal.h 按上游 wxx 878154c 将 WONDERTAP_RA_MAX_MCS 7→9，其余契约文件 100% 原样）
        | qca_s23_wonder_priv -> { ver=10 (1.6.5), ops=&wlan_drv_wondertap_ops }（11 个回调 ABI 已逐项核对一致）
        v
qca_cld3_kiwi_v2.ko（三星 S24 SM-S928B 官方 qcacld-3.0 源码 + ishtar 平台/速率适配，MODNAME=kiwi_v2）
        | cnss2（原厂 cnss2.ko 不动，仅通过外部 compat 头 ishtar_cnss_compat.h 衔接 5.15 符号差异）
        v
S24 官方固件 amss20.bin（S928BXXU6EZIF，SHA-256 37d409044902fb5e…）+ 原厂 kiwi 分区其余固件文件
```

### 为什么不在开机时换固件（取消 preinit）

- 本机已核实：S24 驱动内部模块名就是 `kiwi_v2`，与 ishtar 原厂驱动同名；模块在**运行时（`sys.boot_completed=1` 之后）热切换**：
  1. 开机阶段完全不写 `/sys/module/firmware_class/parameters/path`，因此**不依赖 KernelSU preinit（`0x20`）标志，也不怕开机换固件失败导致 Wi-Fi 无法启动**。
  2. 切换时先停 Wi-Fi / HAL / `wpa_supplicant`，`rmmod kiwi_v2`（触发 `cnss2` MHI 下电），再调用本机专用 `mhifix.ko` 释放 `cnss2` 在开机时为较小原厂固件分配的 `fw_mem` DMA 缓冲（否则 6.45 MB 的 S24 固件会因预留内存不足无法重新分配）。
  3. 运行时把 `firmware_class.path` 临时设为 `<模块固件目录>,<原厂固件目录列表>`（逗号分隔；`amss20.bin` 取模块目录的 S24 版本，`bdwlan*`/`regdb`/INI 回退读取原厂文件，原厂文件永不落盘覆盖），加载 S24 `kiwi_v2`（预先确保 `ipa_fmwk` 已加载，并传入 `prealloc_disabled=1 qdf_log_dump_at_kernel_enable=1 wonder_dual_sta=1`）→ 等普通 `wlan0` UP → 确保 `mac80211` 已加载 → 加载 `wonder.ko` → 写 `wonder_enable=1` → `xos_bridge --serve` 发布 Binder。

### 5.15 平台适配：`xos0` 关闭 IPv6 DAD 以支持被动接收

- 上游 LSPosed 模块按小米互传自身的可见性开关工作：当开关为「所有人」（`mishare_switch_status=2`）时，自动向 `MiShareService` 发送 `AIRDROP_FORCE_START_RECEIVE`，无需手动打开分享页。
- 小米互传启动接收后会立刻在 `xos0` 的 IPv6 link-local 地址上绑定 `AirDropServer`，并且只重试 3 次、每次约 200 ms。Android 5.15 内核对新建 TAP 接口默认启用 IPv6 DAD（约 1 s），地址在此期间处于 `tentative`，`bind()` 返回 `EADDRNOTAVAIL`，接收预启动因此失败并跳过 mDNS 注册，苹果设备无法被动发现。
- 修复：`xos_engine/android/io.c` 的 `open_tun()` 在 `TUNSETIFF` 之后、`IFF_UP` 之前向 `/proc/sys/net/ipv6/conf/<ifname>/{accept_dad,dad_transmits}` 写入 `0`，使 `xos0` link-local 地址立即可用。这只改变本地 TAP 接口的 IPv6 配置时机，不涉及任何小米 App 契约或协议；`tools/verify.py` 会校验该调用位于 `TUNSETIFF` 与 `IFF_UP` 之间。

### 5.15 平台适配：热点与异频 Wi-Fi 下的 AWDL 信道跳频

- 现象：手机未连接 Wi-Fi（Wi-Fi 开关开启、仅开热点）时开启热点，AirDrop 无法收发；5GHz 热点时 `wonder0` 启动失败。
- 根因 1（provider PCL）：已有 SoftAP 时，`policy_mgr_get_pcl()` 在 `PM_PASSTHRU_MODE` 下返回 `PM_MAX_PCL_TYPE`（无效 PCL），`policy_mgr_allow_concurrency` 报 `pcl is invalid` 并返回 `-EPERM`。适配：`apply-ishtar.sh` 仅当 `mode == PM_PASSTHRU_MODE && pcl == PM_MAX_PCL_TYPE` 时把 PCL 回退为 `PM_NONE`，允许 Wonder tap 与 SAP 共存。
- 根因 2（MCC / 跳频）：provider 对同一 MAC 上任意不同主频（即使同一 80MHz 块）按 MCC 处理；未启用 channel hopping 时报 `STA MCC, CH hopping disabled`（`-22`）。上游 `xos_engine/android/hopping.c` 只检查 `wlan0` 且冲突判断过窄，热点接口是 `wlan2`，也不会对 5GHz 异频热点启用跳频。修复：`find_wifi_iface()` 扫描所有 `wlan*`，`conflicts()` 将任何不同于 AWDL 5745 的 5/6GHz 主频视为冲突；热点（SAP）与异频 STA 场景自动启用 `wlan_hdd_wondertap_set_chan_sched` 跳频调度。`tools/verify.py` 的 `verify_hotspot_hopping()` 校验该实现。
- 验证：2.4GHz 热点、5GHz 热点（5745 / 5765 MHz）、普通 5GHz STA（5200 MHz）均 `wonder0` / `xos0` 在线、`AirDropServer` 在 `xos0` 绑定、`_airdrop._tcp` mDNS 注册成功并看到 AWDL 对端帧。
- 已知限制：若 **Wi-Fi 开关本身关闭** 再开热点，小米互传 App 自身在 `WifiConflictManager` / `AwdlManager` 中判定 `WiFi radio off` 并停止/推迟 XOS（第三方 LSPosed 模块同样会 defer）；保持 Wi-Fi 开关开启（无需连接任何网络）即可正常使用。该限制位于 App 层，按“LSPosed / 小米契约 0 修改”原则不在内核/引擎侧强行绕过。

### 传输速率适配（上游 wxx AST / 速率掩码补丁移植）

按上游 [wxx MiAirDrop](https://github.com/wxxsfxyzm/MiAirDrop) `878154c`（及 MiAirDrop 6.6 `wonder-peer-ast.patch`）思路移植：

- **远端 peer AST 发送（`wonder_ast_override`，bool，默认 `Y`）**：`apply-ishtar.sh` 在 `qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_tx.c` 增加 `dp_tx_wonder_peer_ast()`；对 Wonder passthrough vdev（`wlan_op_mode_passthru` + `htt_cmn_pkt_type_raw`）上的原始单播数据帧，按 addr1 查找已注册的远端 peer，在 `peer_map_lock` 下校验 `peer_id_to_obj_map` 后用该 peer 的 `ast_idx/ast_hash` 下发（代替 vdev self AST），让固件按该 peer 的速率/BLOCK-ACK 会话处理。对应只读计数参数 `wonder_ast_overrides`（0444，前 3 次打印 `Wonder TX via peer AST ...`）。同时在 `dp_peer.c` 调整 `dp_peer_find_add_id()` 参数与顺序：link peer 在 `dp_peer_find_id_to_obj_add()` 发布 `peer_id` 之前写入 `ast_hash/ast_idx`，避免 TX 查到刚映射但 AST 尚未写入的 peer。`echo N > /sys/module/kiwi_v2/parameters/wonder_ast_override` 可关闭（重启会话生效）。
- **速率自适应开关（`wonder_rate_adaptation`，bool，默认 `N`）**：与 wxx README 一致，默认关闭，发送固定 **VHT80 NSS2 MCS9**；置 `Y` 后由固件在 VHT MCS9 范围内自适应。`xos_engine/android/wonder_nl.c` 新增 `wnl_set_tx_rate_mask()`（`SET_TX_RATE_TEST`）；5 GHz 默认（`io_tx_mcs < 0`）在接口 UP 前发送 VHT80 NSS2 MCS9 速率掩码，`set_if_flags(IFF_UP)` 后再补发一次以覆盖驱动自身 ceiling。provider 在 `wlan_hdd_wondertap.c` 将速率分支改为 `if (!params->rate_adaptation_enable || !READ_ONCE(wonder_rate_adaptation))`：开关为 `N` 时即使 wonder 请求 RA 也走 `__wlan_hdd_wondertap_set_fixed_tx_rate()` 固定 VHT MCS9；为 `Y` 时走原生 `__wlan_hdd_wondertap_set_tx_rate_mask()`（`is_peer_create_enabled=true`，固件按 mask 自适应）。Wonder `wondertap_internal.h` 的 `WONDERTAP_RA_MAX_MCS` 由 7 改为 9；2.4 GHz 探测仍保持原有 HT20 NSS1 MCS0 固定配置。
- **调试属性（研究用，默认不设）**：`debug.miairdrop.xos_mcs` 指定固定 MCS（覆盖默认自适应/掩码路径）、`debug.miairdrop.xos_preamble`（`vht`/`he`）、`debug.miairdrop.xos_gi`（`0.4`/`0.8`）；`XosEngine` 启动日志形如 `start: channel 149, tx VHT adaptive, max MCS 9 GI 0.8, data`。
- **验证**：`tools/verify.py` 新增 `verify_wonder_rate_adaptation()` 与 provider 参数/AST 断言；provider `.modinfo` 含 `wonder_ast_override`、`wonder_ast_overrides`、`wonder_rate_adaptation`。

### 双 WLAN 加速兼容（单 STA / STA+STA）

- 小米「双 WLAN 加速」开启时，同一射频（`phy1`）上会同时存在两个非 MLO STA（如 `wlan0` 5 GHz + `wlan1` 2.4 GHz）。S24 官方 `wlan_hdd_wondertap.c` 的 `sta_cnt == 2 && policy_mgr_is_non_ml_sta_present()` 门禁会拒绝创建 Wonder tap（`STA+STA present, wonder tap is not allowed`），导致 `wondertap0` / `wonder0` 无法创建、XOS Binder 启动失败，双方互相发现不到。
- 适配方式：`apply-ishtar.sh` 在 provider 中注入可选模块参数 `wonder_dual_sta`（bool，默认 `0`），仅在**恰好两个非 MLO STA** 时放行；`>2` 个 STA 仍拒绝，后续 `policy_mgr` 并发检查、MCC + 跳频检查全部照常生效。`profile.sh` 的 `DRIVER_PARAMS` 传入 `wonder_dual_sta=1`，因此单 STA 场景完全不触发该门禁，双 WLAN 场景可正常建立 AWDL，无需用户关闭「双 WLAN 加速」。

### `CRASH_GUARD`、首次自动启用（`arm`）与成功后默认启用

- 正式包在安装阶段由 `customize.sh` 自动写入一次性 `arm` 标记，安装完成后直接重启即可自动启用 MiAirDrop，**无需手动执行 `su`**；安装日志不再提示手动输入 `su`。
- **首次完整成功（写入 `state/last_success`）后，后续每次开机默认自动启用 MiAirDrop，无需再 `arm`**（`AUTO_ENABLE_AFTER_SUCCESS=1`，可在 `$MODDIR/custom.conf` 中设为 `0` 恢复纯单次语义）。想长期回原厂 Wi-Fi 时，在 KernelSU 中停用/卸载模块，或 `touch /data/adb/modules/miairdrop/disable`；删除 `state/last_success` 可清除默认启用记录。
- `post-fs-data.sh` 仅在存在 `arm`（或 `state/last_success` 且默认启用开启）且不存在遗留 `state/attempted` 时写入 `state/attempted=<boot_id>`。
- 若激活途中发生内核崩溃 / 断电 / 硬重启，下一次开机 `post-fs-data.sh` 检测到遗留 `attempted` 会立即触发 **`CRASH_GUARD`**：自动写入 `disable`、清除 `arm` 和 `attempted`，使模块彻底停用，保证系统进入原厂 Wi-Fi，不会反复重启循环。
- 若控制器正常报错（非硬崩溃），`fail()` 会：
  1. 记录 `state/checkpoint` 与 `logs/kernel-live.log`（dmesg 在硬重启后可能丢失，故每秒落盘一份，限时 240 秒）；
  2. 卸载 `wonder` 与未就绪的候选驱动，恢复原来的 `firmware_class.path`，从 `/vendor/lib/modules/qca_cld3_kiwi_v2.ko` 重新 `insmod` 原厂驱动，恢复保存的 Wi-Fi 开关 / 扫描 / HAL 设置；
  3. 自动 `touch disable` 并清除 `attempted` 和 `arm`（受控失败不会触发二次 `CRASH_GUARD`）。
- 若完整跑通到 `READY`（Binder 服务已注册），会清除 `attempted` 与 `arm` 并记录 `state/last_success`：本次开机保持生效，且之后每次正常重启都会自动重新进入 MiAirDrop 状态（除非存在 `disable` 或已关闭 `AUTO_ENABLE_AFTER_SUCCESS`）。

## 2. 兼容未来小米 App 更新的具体约束

1. `kernel/wonder/` 中的小米契约文件（`wondertap.c`、`wondertap_abi.h`、`nl80211_ven_cmd.c`、`xiaomi_contract.h`、`wonder_ven_cmd.h` 等）与上游逐字节一致；仅 `wondertap_internal.h` 按上游 wxx `878154c` 将 `WONDERTAP_RA_MAX_MCS` 由 7 改为 9；`main.c` 只把 provider 获取改为读取 S24 导出的 `qca_s23_wonder_priv`；`mac80211.c`/`debugfs.c` 仅有 `LINUX_VERSION_CODE` 保护的 5.15 机械 API 回移。
2. `lsposed/` 与上游 **0 差异**（已用 `diff -rq` 验证）；`xos_bridge/` 仅在 `session.cpp` 增加 native start 失败后的自动 stop/stopped/finish_stop 清理并回到 `Idle`（未确认清理仍 `Quarantined`），Binder 接口与协议不变；`xos_engine/` 本地适配：`android/io.c` 的 `open_tun()` 中关闭 `xos0` 的 IPv6 DAD、`android/hopping.c` 的 `find_wifi_iface()` / `conflicts()` 以支持热点和异频 STA 下的信道跳频并在 Wi-Fi 启用后等待 STA 关联、`android/engine.c` 对 provider 的 `-EBUSY`/`-EINVAL`/`-EAGAIN` 启动拒绝最多重试 2 次、以及按 wxx `878154c` 移植的 5 GHz 默认 VHT80 NSS2 MCS9 速率掩码与 `debug.miairdrop.xos_mcs/preamble/gi`（`wonder_nl.c` 新增 `wnl_set_tx_rate_mask`），其余与上游一致。
3. S24 官方 provider 逻辑默认与上游一致；`kernel/ishtar/provider/apply-ishtar.sh` 额外注入的差异只有：`ishtar_cnss_compat.h`（外部兼容头）、导出 `qca_s23_wonder_priv` 交接变量、可选模块参数 `wonder_dual_sta`（默认 `0`，不传参时行为与 S24 原版等价；仅为双 WLAN 兼容放宽“恰好两个非 MLO STA”门禁）、`PM_PASSTHRU_MODE && pcl == PM_MAX_PCL_TYPE` 时 PCL 回退为 `PM_NONE`（SAP + Wonder tap 共存），以及按 wxx `878154c`/6.6 `wonder-peer-ast.patch` 移植的 `wonder_ast_override`（默认 `Y`）/`wonder_ast_overrides` 远端 peer AST 发送与 `dp_peer_find_add_id()` AST 先于 peer_id 发布顺序、`wonder_rate_adaptation`（默认 `N` = 固定 VHT MCS9，`Y` = 固件 RA）分支。
4. 版本检查**只设下限** `MISHARE_MIN_VERSION_CODE=50404`（小米互传 5.4.4），永不设上限；未来小米升级 App 后只要最低版本满足即可继续使用。
5. 集中配置位于 `config.sh`（模板 `module/config.sh.in`）与 `$MODDIR/custom.conf`（可选覆盖文件，模块覆盖安装不会覆盖 `custom.conf`）：
   - `PACKAGE`（默认 `com.miui.mishare.connectivity`）
   - `INSTANCE`（默认 `com.domestic.xoscomm.IDomesticXOsComm/default`）
   - `MISHARE_MIN_VERSION_CODE`（默认 `50404`）
   - `XOS_ENGINE`（默认 `'builtin'`；若未来上游切换到外部 XOS 引擎 `.so` 库，可改为该库绝对路径，`xos_bridge` 原生支持 `--probe <LIBRARY>` / `--serve <LIBRARY> <uid>` 动态 `dlopen`）
   - `KSUD`（自动识别 `/data/adb/ksud` 或 `/data/adb/ksu/bin/ksud`）
   - `MHIFIX_ENABLE`（默认 `1`）
   - `AUTO_ENABLE_AFTER_SUCCESS`（默认 `1`：首次成功写入 `state/last_success` 后，后续开机默认自动启用；设为 `0` 恢复每次必须手动 `arm`）
   - `WONDER_PARAMS`（默认 `runtime_stage=2 tx_enabled=1 physical_name=wondertap0`）
   - `DRIVER_PARAMS` / `DRIVER_PARAM_CHECK`（默认 `prealloc_disabled=1 qdf_log_dump_at_kernel_enable=1 wonder_dual_sta=1`，加载后校验 `prealloc_disabled=Y`；`wonder_dual_sta=1` 用于双 WLAN 兼容，单 STA 场景不触发相关门禁；另暴露 `/sys/module/kiwi_v2/parameters/wonder_ast_override`（默认 `Y`）、只读计数 `wonder_ast_overrides`、`wonder_rate_adaptation`（默认 `N` = 固定 VHT MCS9，`Y` = 固件 RA 最高 MCS9））
   - `FW_OVERRIDE_FW_DIR` / `FW_OVERRIDE_SHA256`（可选，临时切换固件目录）

## 3. 已产出的构建文件

| 产物 | 位置 | 说明 |
| --- | --- | --- |
| KernelSU 模块 ZIP | `out/MiAirDrop-2026.12.29.3.zip` | **发布版**（模块名 `MiAirDrop - Kernel5.15`，作者 `Simprole`）。在 `2026.12.29.2` 基础上修复 Wi-Fi 自动启用时 XOS 启动竞态：`hopping.c` 等待 STA 关联落定后再决定跳频、`engine.c` 对 provider 关联中/MCC 的瞬时拒绝做有限重试、`xos_bridge/session.cpp` 在 native start 失败后自动清理回 `Idle` 而非永久 quarantine；三个 `.ko` 与 LSPosed 模块不变。已通过 `tools/build.py --test-only`、`tools/verify.py` 并在 ishtar 真机复现验证：自动开启 Wi-Fi 路径达到 `RUNNING channel=149 evloop=up` 且 `hopping=0 (on)`、`wonder0`/`xos0`、`AirDropServer` 与 mDNS 正常，最坏时序日志出现 `waiting for Wi-Fi association before AWDL start` → `Wi-Fi 2462 MHz ready for AWDL start`。SHA-256 `c19f6f51a48909c42b933c4a3f0aa00319dce33ef2cfe2d190b31901965da5fa` |
| S24 WLAN provider | `out/kmods/qca_cld3_kiwi_v2.ko` | 内部名 `kiwi_v2`，约 28 MB（已 `llvm-strip --strip-debug`），依赖 `cnss2,ipa_fmwk,cfg80211,cnss_prealloc,cnss_nl,cnss_utils`；含 `wonder_dual_sta`、`wonder_ast_override`/`wonder_ast_overrides`、`wonder_rate_adaptation` 参数与 SAP+PASSTHRU PCL 回退、peer AST 顺序修复，SHA-256 `f4ef47709ccc0f9733d0895ea888ee93f1fe7259f437023b2d4e12fe539e0575` |
| Wonder 消费者 | `out/kmods/wonder.ko` | 内部名 `wonder`，依赖 `cfg80211,mac80211,kiwi_v2`，`WONDERTAP_RA_MAX_MCS` 已按 wxx `878154c` 改为 9，SHA-256 `0283f4d8dd732b1bc9ce57c09868880e727dd74cb0c5cee064aa0aaef0700940` |
| `cnss2` `fw_mem` 释放 | `out/kmods/mhifix.ko` | 内部名 `mhifix`，依赖 `cnss2`；一次性运行后返回 `-EAGAIN`（设计如此，脚本以 dmesg 标记 `MIAIRDROP_MHIFIX_OK mode=report/freed` 判成功），SHA-256 `8ff1f963bbacd87945529527fbf038624684038a5dd569b9995c0f11c7d3e895` |

> 发布说明与真机验证记录见 [RELEASE_NOTES.md](RELEASE_NOTES.md)；GitHub 推送、打标签与发包流程见 [RELEASE_PROCESS.md](RELEASE_PROCESS.md)。`2026.12.29.3` 在 `2026.12.29.2` 基础上修复了 Wi-Fi 自动启用导致 XOS 启动失败并永久 quarantine 的竞态（Mac/小米互相发现不到）；`2026.12.29.2` 在 `2026.12.28.2` 基础上增加了 wxx AST/速率掩码移植（`wonder_ast_override`、`wonder_rate_adaptation`、peer AST 顺序修复、Wonder `WONDERTAP_RA_MAX_MCS=9`、engine 速率掩码/调试属性）、模块名 `MiAirDrop - Kernel5.15` / 作者 `Simprole`，以及安装阶段自动授权首次启用（安装日志不再提示手动 `su`）；旧版本 `2026.12.29.2`、`2026.12.29.1`、`2026.12.28.2`、`2026.12.25.1` 与测试包 `2026.12.24.2` 不用于发布。

三个 `.ko` 均使用与本机内核 `5.15.197-android13-8-00017-g6a42d5ffa908-ab15936251` 完全相同的 clang `r450784e`（build 8508608）编译（LTO/CFI/MODVERSIONS 开启），针对从 `boot.img` 提取的 kallsyms + GKI `abi_gki_aarch64.xml` + 原厂模块导出符号组成的 **10,793 项严格 `Module.symvers`** 校验：**导入符号 0 缺失、0 CRC 不匹配**（provider 537 项、wonder 101 项、mhifix 17 项）。

> 结构体 ABI 注意事项（实测踩坑）：手机厂商模块 `/vendor/lib/modules/cfg80211.ko` 与 `mac80211.ko` 编译时都开启了 `CONFIG_NL80211_TESTMODE=y`（手机 `kernel.config` 里没有这一项），因此 `struct cfg80211_ops` 在偏移 440（`testmode_cmd`）后、`struct ieee80211_ops` 在偏移 400（`testmode_cmd`）后各多 16 字节。`tools/build_ishtar_kmods.py` 已为 provider 传入 `CONFIG_NL80211_TESTMODE=y` 及对应的 `-DCONFIG_NL80211_TESTMODE -DWLAN_NL80211_TESTMODE`，为 `wonder.ko` 传入 `-DCONFIG_NL80211_TESTMODE`，确保与手机 `cfg80211.ko`/`mac80211.ko` 的调用表偏移完全一致。

> 内核版本与符号 CRC 绑定：当前包严格匹配 `5.15.197-android13-8-00017-g6a42d5ffa908-ab15936251`（及同 GKI 配置、同 CRC 的小版本，因 `MODVERSIONS` 下内核 `same_magic()` 忽略 vermagic 的首段版本号）。若手机 OTA 升级内核导致符号 CRC 变化，用下面的脚本重新编译模块并重打包即可，无需改任何代码。

## 4. 重新构建（原生 macOS，无 Docker/Rosetta）

### 4.1 编译内核模块（首次约 5–15 分钟）

```sh
./tools/build-ishtar-kmods.sh \
  --boot-img /Users/cui0v0/Documents/编程/MiAirDrop-5.15/miairdrop-blobs/boot.img \
  --stock-ko-dir /Users/cui0v0/Documents/编程/MiAirDrop-5.15/miairdrop-driver \
  --out-dir "$PWD/out/kmods"
```

脚本自动完成：下载/解压匹配内核 commit 的 GKI 源码与 clang `r450784e`（仅首次），稀疏克隆三星 `bushman74/SM-S928B-Kernel` 的相关 WLAN 源码目录，应用 `kernel/ishtar/provider/apply-ishtar.sh`（幂等、保留 mtime），构建严格 `Module.symvers`，编译三个模块、`llvm-strip --strip-debug` 并逐项断言模块名、vermagic 尾部与符号 CRC。macOS 下的 `<elf.h>` 缺失与 hostprog 兼容问题已在 `kernel/ishtar/provider/macos-include` 及脚本内解决。参数说明可运行 `./tools/build-ishtar-kmods.sh --help` 查看。

### 4.2 打包 KernelSU ZIP（需 Android NDK `30.0.16138531`）

```sh
python3 -B tools/build.py --test-only
python3 -B tools/build.py \
  --kmods "$PWD/out/kmods" \
  --blobs /Users/cui0v0/Documents/编程/MiAirDrop-5.15/MiAirDrop-2026.12.21.8/firmware
python3 -B tools/verify.py out/MiAirDrop-2026.12.29.3.zip
```

固件默认直接复用 K70 Pro 适配目录中的 `37d409044902fb5e/kiwi/amss20.bin`（其它 `--blobs` 目录布局见 [blobs/README.md](blobs/README.md)）。`build.py` 会用 NDK 从本仓库源码交叉编译 `bin/xos_bridge`（`xos_bridge/` 含失败启动自动清理恢复（`session.cpp`），`xos_engine/` 含上述 `xos0` IPv6 DAD、信道跳频与 wxx 速率掩码/调试属性适配）。如果 NDK 不在默认 SDK 目录，可加 `--ndk /path/to/ndk`。

### 4.3 LSPosed 组件（可选，沿用上游）

LSPosed 模块负责在「所有人」可见开关下自动触发/停止 AirDrop 接收（被动接收，无需手动打开分享页），并在 AirDrop 传输期间尽量保持已连接的 5 GHz Wi-Fi；它可以完全沿用上游预编译 APK：

- 直接安装上游预编译 APK 即可（源码 0 修改）：例如上游 6.6 README 引用的 [MiAirDrop-5GHz-LSPosed-1.0.0.apk](https://github.com/wxxsfxyzm/MiAirDrop/releases/download/2026.12.04.13/MiAirDrop-5GHz-LSPosed-1.0.0.apk)，或 [wxxsfxyzm/MiAirDrop Releases](https://github.com/wxxsfxyzm/MiAirDrop/releases) 中的最新版本。
- 或使用本仓库 `lsposed/` 自行构建（`./gradlew :app:assembleRelease`）：`minSdk=35`，本机当前 Android 17（SDK 37）满足要求；在 LSPosed 管理器中启用后按模块说明勾选作用域并重启或强停目标 App 生效。

## 5. 安装与启用验证步骤

1. 确认已安装 **KernelSU**（支持运行时 `ksud sepolicy apply` 与模块脚本即可，**不要求 preinit**），当前内核版本为 `5.15.197-android13-8-00017-g6a42d5ffa908-ab15936251`（或符号 CRC 一致）。
2. 确认小米互传 `versionCode >= 50404`（本机已核实 5.5.2 / `50502`）。
3. 在 KernelSU 管理器中安装 `out/MiAirDrop-2026.12.29.3.zip`。安装脚本只检查平台（`kalama` + `kiwi_v2` + `ro.hardware=qcom`）、5.15 内核系列、小米互传最低版本和 `targetSdk`（动态生成 `sepolicy.rule`），并授予 `NETWORK_FACTORY` 权限；**安装阶段自动写入一次性 `arm`，重启后会自动启用（异常自动停用并回退原厂 Wi-Fi），无需手动 `su`**。
4. 正常重启一次，等待约 1–2 分钟完成自动启用。
5. 开机后查看：
   - 在 KernelSU 模块列表查看模块描述（`ksud module config set --temp override.description` 会实时刷新为当前阶段）；
   - 打开「小米互传 → 与 Apple 设备互传」，用 iPhone / Mac 搜索并互传测试；
   - 或读取状态：

     ```sh
     adb shell su -c "cat /data/adb/modules/miairdrop/state/checkpoint; ls /data/adb/modules/miairdrop/state"
     ```

6. 成功标志：`state/last_success` 存在、`arm` 与 `state/attempted` 已被自动清除，Binder 服务可查：

   ```sh
   adb shell su -c "service check com.domestic.xoscomm.IDomesticXOsComm/default"
   ```

   此后每次正常重启（无需 `arm`）都会默认自动启用 MiAirDrop；想临时/长期回原厂 Wi-Fi，可 `touch /data/adb/modules/miairdrop/disable` 或在 KernelSU 中停用模块并重启。

7. 若发生意外重启 / `CRASH_GUARD` 或启动失败：
   - 模块会自动停用（存在 `disable` 文件），下次开机会回到原厂驱动和原厂固件路径（受控失败本次内即尝试恢复原厂驱动）；
   - 把以下文件拉下来用于诊断（adb 连接时）：

     ```sh
     adb pull /data/adb/modules/miairdrop/logs ./miairdrop-logs
     adb pull /data/adb/modules/miairdrop/state ./miairdrop-state
     ```

   - 任何时候的手动恢复方法：在 KernelSU 中停用或卸载本模块并重启即可。磁盘上的原厂驱动、固件、INI 从未被修改。

## 6. 目录与未打包残留说明

- `module/profile.sh`：ishtar 硬件 / 固件 / vermagic 档案。
- `module/config.sh.in`：集中配置块与平台检查函数。
- `kernel/wonder/`：上游 Wonder 消费者（小米契约文件除 `wondertap_internal.h` 的 `WONDERTAP_RA_MAX_MCS` 7→9 外 0 修改）。
- `kernel/ishtar/provider/`：S24 provider 的 5.15 `cnss2` 外部兼容头、补丁脚本 `apply-ishtar.sh`、macOS `elf.h` 兼容头。
- `kernel/ishtar/mhifix/`：ishtar 专用 `cnss2` `fw_mem` 释放模块。
- `tools/build_ishtar_kmods.py` / `tools/build-ishtar-kmods.sh`：macOS 原生可复现内核模块构建。
- `tools/build.py` / `tools/verify.py`：模块打包、ELF/vermagic 与宿主机沙盒行为自检。
- **`module/preinit/`（历史残留，未打包）**：早期 preinit 方案的 `fw_select.c` 等文件仍留在工作区中（清理时沙箱权限策略拒绝 `rm -rf`，故未强制删除）。`build.py` 与 `verify.py` 均**不会读取或打包**它，对 ZIP 没有任何影响；如需清理可手动执行 `rm -rf module/preinit`。

## Credits and licenses

- [MiAirDrop](https://github.com/wxxsfxyzm/MiAirDrop) by wxxsfxyzm / [MiAirDrop-6.6](https://github.com/ColdLemonTea/MiAirDrop-6.6) by ColdLemonTea：上游模块、Wonder 消费端、AWDL/XOS 用户态与 LSPosed 组件。
- [s23-ultra-tweaks](https://github.com/dtechterminal/s23-ultra-tweaks)、[houji-airdrop](https://github.com/ha0xin/houji-airdrop)、K70 Pro 适配（`manet`）：S24 `kiwi_v2` 固件 + Wonder 方案与 `CRASH_GUARD` 安全护栏参考。
- 三星 `SM-S928B` 开源内核（`bushman74/SM-S928B-Kernel`）：S24 官方 `qcacld-3.0` 驱动源码。
- 用户态遵循 GPL-3.0，内核代码遵循其原始许可证。AirDrop 是 Apple Inc. 商标；本项目与小米、三星、Google、Apple 无官方关联。
