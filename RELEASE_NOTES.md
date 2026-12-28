# MiAirDrop 5.15 — Release Notes

## 2026.12.29.3（versionCode `2026122903`）

本版聚合 **上一个 GitHub Tag/Release `2026.12.28.2` 之后到 `2026.12.29.3` 的全部改动**（包含未单独发布的 `2026.12.29.2` 中间版本），不是只列最后一个 `.3` 的增量。

### 功能更新

- **修复 Mac 与小米在同一局域网、双方「所有人」可见时仍互相发现不到**
  - 修复 Wi-Fi 自动开启时的 XOS 启动竞态：XOS 会等待 STA 关联落定后再决定信道跳频，并对驱动瞬时拒绝做有限重试；即使单次 native 启动仍失败，也会自动清理并回到可重试状态，不再进入永久 `Quarantined`，无需重启手机。
  - 覆盖原故障链：`FAILED channel=149 errno=5` → `AwdlManager Fail-closed` → `AirDropService ... START_FAILED`。
- **正式包安装后自动启用**
  - 安装完成直接重启即可自动启用 MiAirDrop，安装日志不再提示手动执行 `su -c "touch .../arm"`；激活失败或崩溃仍会自动停用并回退原厂 Wi-Fi。
  - 模块名更新为 `MiAirDrop - Kernel5.15`，作者更新为 `Simprole`，描述更新为“安装后重启自动启用，异常自动停用”。
- **传输速率相关改进**
  - 按上游 wxx `878154c` / MiAirDrop 6.6 `wonder-peer-ast.patch` 移植远端 peer AST 发送与速率掩码路径，改善 Mac ↔ 小米实际传输。
  - 新增 `wonder_ast_override`（默认 `Y`，开启远端 peer AST 发送）与 `wonder_rate_adaptation`（默认 `N`：固定 VHT80 NSS2 MCS9；设为 `Y`：由固件在 MCS9 范围内自适应）。
  - 真机传输参考：Mac 向小米发送 699.1 MB 文件约 23 秒（约 30 MB/s）；macOS 的 699.1 MB（十进制）在小米上显示约 667M（MiB），字节数一致。

### 真机验证（2026-12-29，小米 13 Ultra `ishtar`，小米互传 5.5.2 / 50502）

- `2026.12.29.3` 安装后重启自动启用到达 `READY`，XOS 初始 `STOPPED`；`python3 -B tools/build.py --test-only` PASS、`python3 -B tools/verify.py out/MiAirDrop-2026.12.29.3.zip` PASS。
- 复现原竞态（打开小米互传进程，Wi-Fi 关闭 → `mishare_switch_status=2` → `svc wifi enable`）：`MiAirDropCoex: AirDrop receiving on (everyone)` → `AwdlServiceClient: calling XOSService.startDomestXOsComm, chan=149` → `XosEngine` 以 `channel hopping: AWDL 5745 MHz shares the radio with Wi-Fi 5200 MHz`、`aggregation: ampdu=0 amsdu=0 ra=0 hopping=0 (on)` 启动 → `wonder0`/`xos0` UP、Binder 状态 `RUNNING channel=149 evloop=up`、`AirDropServer listener bound to xos0 port=40607`、`NsdAdvertiser` 注册 `_airdrop._tcp`、`mdns bridge: own AirDrop records ptr=1 srv=1 txt=1`，并收到 Mac AWDL 帧 `add peer 52:8f:f4:1b:b9:d4`。
- 复现最坏时序（`svc wifi enable` 与 `xos_bridge --runtime-test builtin 149 5` 同一条命令立即启动）：日志出现 `channel hopping: waiting for Wi-Fi association before AWDL start` → `channel hopping: Wi-Fi 2462 MHz ready for AWDL start` → `RUNNING channel=149 evloop=up`，5 秒后 `stop` 输出 `STOPPED` 且 `resource_gate_clear:true`，未进入 quarantine。
- 2026-12-29 真机确认 Mac → 小米 699.1 MB 文件传输约 23 秒，文件大小与内容字节数正常。

### 产物与校验

| 产物 | SHA-256 |
| --- | --- |
| `out/MiAirDrop-2026.12.29.3.zip` | `c19f6f51a48909c42b933c4a3f0aa00319dce33ef2cfe2d190b31901965da5fa` |
| `out/kmods/qca_cld3_kiwi_v2.ko`（S24 provider，内部名 `kiwi_v2`） | `f4ef47709ccc0f9733d0895ea888ee93f1fe7259f437023b2d4e12fe539e0575` |
| `out/kmods/wonder.ko`（Wonder 消费者） | `0283f4d8dd732b1bc9ce57c09868880e727dd74cb0c5cee064aa0aaef0700940` |
| `out/kmods/mhifix.ko`（`cnss2` `fw_mem` 释放） | `8ff1f963bbacd87945529527fbf038624684038a5dd569b9995c0f11c7d3e895` |
| `amss20.bin`（S24 `S928BXXU6EZIF`，6,447,168 字节） | `37d409044902fb5e4eb47aff5c543adb0dfd6a56e4e38ff723feb823bc8b522f` |

### 技术变更（实现细节）

相对上一个 GitHub Tag `2026.12.28.2`：

- **启动竞态恢复（xos_engine / xos_bridge）**
  - `xos_engine/android/hopping.c`：新增 `wifi_sta_up()`（`if_nameindex()` + `SIOCGIFFLAGS` 检查 `wlan*` 的 `IFF_UP`）。5 GHz AWDL 在 `wlan*` 已 UP 但尚未读到 STA 频率时，每 50 ms 轮询、最多等待 1.5 s 再决定 hopping；Wi-Fi 关闭或热点接口已有频率时不等待。拿到 STA 频率后正确设置 `CHANNEL_HOPPING=on`（5200 MHz vs AWDL 5745 MHz）。
  - `xos_engine/android/engine.c`：`awdl_init()` 对 `-EBUSY` / `-EINVAL` / `-EAGAIN` 做 2 次尝试、间隔 300 ms 的有限重试，每次重试重新进入 `io_state_init()` 并重新评估 STA 关联状态与 hopping；仍失败才返回错误。
  - `xos_bridge/session.cpp`：native start 返回非 0 时先执行 `backend_.stop()`、校验 `backend_.stopped()` 并调用 `finish_stop()`；清理确认成功则回到 `Idle`（`STOPPED`）并返回原 `EIO`，只有清理无法确认时才保留 `Quarantined`。Binder 接口/协议/状态字符串语义不变。`xos_bridge/test_session.cpp` 增加「失败自动清理回 Idle」与「清理未确认仍 Quarantined」用例。
  - `tools/verify.py`：新增 `verify_start_race_recovery()`。
- **速率与 AST（provider / wonder / engine，来自 2026.12.29.2）**
  - provider `qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_tx.c`：新增 `dp_tx_wonder_peer_ast()` 与模块参数 `wonder_ast_override`（bool，默认 `Y`）、只读计数 `wonder_ast_overrides`（0444，前 3 次打印 `Wonder TX via peer AST ...`）；Wonder passthrough vdev 原始单播数据帧按 addr1 查远端 peer，在 `peer_map_lock` 下校验后使用该 peer 的 `ast_idx/ast_hash`。
  - provider `qca-wifi-host-cmn/dp/wifi3.0/dp_peer.c`：`dp_peer_find_add_id()` 增加 `ast_hash` 参数；link peer 在 `dp_peer_find_id_to_obj_add()` 发布 `peer_id` 前写入 `ast_hash/ast_idx`。
  - provider `wlan_hdd_wondertap.c`：新增 `wonder_rate_adaptation`（bool，默认 `N`），`if (!params->rate_adaptation_enable || !READ_ONCE(wonder_rate_adaptation))` 时走 `__wlan_hdd_wondertap_set_fixed_tx_rate()` 固定 VHT80 NSS2 MCS9；为 `Y` 时走原生 `__wlan_hdd_wondertap_set_tx_rate_mask()`，固件在 MCS9 内自适应。
  - `wonder.ko`：`wondertap_internal.h` 的 `WONDERTAP_RA_MAX_MCS` 按 wxx `878154c` 由 7 改为 9。
  - `xos_engine/android/wonder_nl.c/h`：新增 `wnl_set_tx_rate_mask()`（`SET_TX_RATE_TEST`）；`io.c` 在 5 GHz 默认于接口 UP 前发送 VHT80 NSS2 MCS9 速率掩码、`set_if_flags(IFF_UP)` 后补发一次；`engine.c` 解析 `debug.miairdrop.xos_mcs`、`xos_preamble`（`vht`/`he`）、`xos_gi`（`0.4`/`0.8`），启动日志形如 `start: channel 149, tx VHT adaptive, max MCS 9 GI 0.8, data`。
  - `tools/verify.py`：新增 `verify_wonder_rate_adaptation()`，校验 provider 参数/AST 代码与 `WONDERTAP_RA_MAX_MCS 9`。
- **打包与配置**
  - `module/customize.sh`：安装阶段写入一次性 `arm`（清除旧 `disable`/`state/attempted`，保留 `CRASH_GUARD` 与失败回退），安装日志不再输出 `su -c` 提示。
  - `module/module.prop.in`：`name=MiAirDrop - Kernel5.15`、`author=Simprole`、描述更新。
  - `module/config.sh.in`：注释更新为安装自动授权语义；`tools/build.py`：`MODULE_VERSION='2026.12.29.3'`。
- **相对 `.28.2` 的二进制变化**：provider `qca_cld3_kiwi_v2.ko` 与 `wonder.ko` 更新（AST/速率补丁）；`mhifix.ko`、LSPosed 模块与 `xos_bridge` Binder 契约不变。

## 2026.12.29.2（versionCode `2026122902`；未单独发布，改动已汇总至 2026.12.29.3）

在 `2026.12.28.2` 基础上，修改 KernelSU 打包信息，并按上游 wxx `878154c` / MiAirDrop 6.6 `wonder-peer-ast.patch` 移植传输速率相关补丁；同时正式包安装阶段自动写入一次性 `arm`，安装日志不再提示手动 `su`。LSPosed 模块与 `xos_bridge` 仍保持上游 0 修改。

### 修改内容

- **KernelSU 打包信息**：`module/module.prop.in` 模块名改为 `MiAirDrop - Kernel5.15`，作者改为 `Simprole`，描述改为“安装后重启自动启用，异常自动停用”；`tools/verify.py` 同步校验。
- **正式包首次启用自动化**：`module/customize.sh` 移除安装日志中的 `su -c "touch .../arm" && reboot` 提示，改为安装阶段自动写入一次性 `arm`（清除旧 `disable`/`state/attempted`，保留 `CRASH_GUARD` 与失败回退）；重启后自动启用，失败或崩溃仍自动停用并回退原厂。`tools/verify.py` 校验安装日志不含 `su -c`/“手动启用”，且成功安装后 `arm` 存在且为空。
- **远端 peer AST 发送（provider，默认开启）**：
  - `qca-wifi-host-cmn/dp/wifi3.0/be/dp_be_tx.c`：新增 `dp_tx_wonder_peer_ast()` 与模块参数 `wonder_ast_override`（bool，默认 `Y`）、只读计数 `wonder_ast_overrides`（0444，前 3 次打印 `Wonder TX via peer AST ...`）。Wonder passthrough vdev 上的原始单播数据帧按 addr1 查找已注册远端 peer，经 `peer_map_lock` 校验后在 TX 描述符中使用该 peer 的 `ast_idx/ast_hash`（替代 vdev self AST）。
  - `qca-wifi-host-cmn/dp/wifi3.0/dp_peer.c`：`dp_peer_find_add_id()` 增加 `ast_hash` 参数；link peer 在 `dp_peer_find_id_to_obj_add()` 发布 `peer_id` 之前写入 `ast_hash/ast_idx`，避免 TX 查到已映射但 AST 尚未写入的 peer。
- **速率自适应开关（provider + wonder + engine）**：
  - provider `wlan_hdd_wondertap.c` 新增 `wonder_rate_adaptation`（bool，默认 `N`），速率分支改为 `if (!params->rate_adaptation_enable || !READ_ONCE(wonder_rate_adaptation))`：默认 `N` 时即使 wonder 请求 RA 也走固定 VHT80 NSS2 MCS9（`wonder_rate_adaptation=0: fixed TX rate nss:2 mcs:9`）；置 `Y` 时走原生 rate mask 分支（`wonder_rate_adaptation=1: firmware rate adaptation nss:2 max mcs:9`），由固件在 VHT MCS9 范围内自适应。
  - `wonder.ko`：`wondertap_internal.h` 的 `WONDERTAP_RA_MAX_MCS` 按 wxx `878154c` 由 7 改为 9。
  - `xos_engine`：`wonder_nl.c/h` 新增 `wnl_set_tx_rate_mask()`（`SET_TX_RATE_TEST`）；`io.c` 在 5 GHz 默认（`io_tx_mcs < 0`）于接口 UP 前发送 VHT80 NSS2 MCS9 速率掩码，并在 `set_if_flags(IFF_UP)` 后补发一次；`engine.c` 解析 `debug.miairdrop.xos_mcs`（默认自适应）、`debug.miairdrop.xos_preamble`（`vht`/`he`）、`debug.miairdrop.xos_gi`（`0.4`/`0.8`），启动日志形如 `start: channel 149, tx VHT adaptive, max MCS 9 GI 0.8, data`。2.4 GHz 探测仍保持 HT20 NSS1 MCS0 固定配置。
- **自检**：`tools/verify.py` 新增 `verify_wonder_rate_adaptation()`，并校验 module.prop 名称/作者、provider 新参数与 AST 代码、wonder `WONDERTAP_RA_MAX_MCS 9`。

### 真机验证（2026-12-29，小米 13 Ultra `ishtar`，小米互传 5.5.2 / 50502）

- 安装 `2026.12.29.2` 时日志显示 `安装完成，重启后将自动启用 MiAirDrop（安全护栏生效，异常会自动停用并恢复原厂 Wi-Fi）。`，不再包含手动 `su` 提示；`modules_update/miairdrop/arm` 自动生成。重启后 `arm` 被清除、`state/last_success` 更新，约 49 s 到达 `READY READY_OK`；`module.prop` 显示 `name=MiAirDrop - Kernel5.15`、`author=Simprole`、`version=2026.12.29.2`。
- 模块参数：`wonder_ast_override=Y`、`wonder_ast_overrides=0`（初始，0444）、`wonder_rate_adaptation=N`、`wonder_dual_sta=Y`。
- 默认 `N`：dmesg `wlan_hdd_wondertap_init: Fixed Tx rate preamble:2 bw:2 gi:0 nss:2 mcs:9`、`Rate mask ... max_mcs:9 rate_adaptation:1`、`__wlan_hdd_start_wondertap_intf: wonder_rate_adaptation=0: fixed TX rate nss:2 mcs:9`；engine 日志 `start: channel 149, tx VHT adaptive, max MCS 9 GI 0.8, data`。
- 切 `Y` 后重启会话：`__wlan_hdd_start_wondertap_intf: wonder_rate_adaptation=1: firmware rate adaptation nss:2 max mcs:9`、`wlan_hdd_wondertap_set_tx_rate_mask: set tx rate mask max params - preamble:2 bw:2 nss:2 mcs:9`，`wonder0` / `wondertap0` / `xos0` 均在线。
- AST 实测：向 Mac `awdl0` 已注册对端 `ce:e7:c1:e1:c9:26` 发起 `xos0` 流量后，`wonder_ast_overrides=2`，dmesg 出现 `Wonder TX via peer AST vdev 3 index 33 hash 1 self 24`（两次）。
- 最终恢复默认：重新 `N` 并正常重启，自动启用到达 `READY`；Wi-Fi 已连接 `TP-LINK_EA57`（ch11 / 2462 MHz），热点关闭，`mishare_switch_status=1`、`mishare_enabled=1`，LSPosed `com.miairdrop.plus.coex` enabled / `io.github.wxxsfxyzm.miairdrop.coex` disabled，`wonder_ast_overrides=0`、`wonder_rate_adaptation=N`，`no disable` / `no arm`。
- 仍需用户在真实 Mac/iPhone 互传大文件时确认实际吞吐改善（AST 计数与发送路径已由上述设备日志验证）。

### 产物与校验

| 产物 | SHA-256 |
| --- | --- |
| `out/MiAirDrop-2026.12.29.2.zip` | `c928bfc06d8b64453a08918b946b387a65058bf5498b567f1296ef2cc2039dfa` |
| `out/kmods/qca_cld3_kiwi_v2.ko`（S24 provider，内部名 `kiwi_v2`） | `f4ef47709ccc0f9733d0895ea888ee93f1fe7259f437023b2d4e12fe539e0575` |
| `out/kmods/wonder.ko`（Wonder 消费者） | `0283f4d8dd732b1bc9ce57c09868880e727dd74cb0c5cee064aa0aaef0700940` |
| `out/kmods/mhifix.ko`（`cnss2` `fw_mem` 释放） | `8ff1f963bbacd87945529527fbf038624684038a5dd569b9995c0f11c7d3e895` |
| `amss20.bin`（S24 `S928BXXU6EZIF`，6,447,168 字节） | `37d409044902fb5e4eb47aff5c543adb0dfd6a56e4e38ff723feb823bc8b522f` |

- provider 537 项导入符号、wonder 101 项导入符号均 0 缺失、0 CRC 不匹配；`python3 -B tools/build.py --test-only` → PASS；`python3 -B tools/verify.py out/MiAirDrop-2026.12.29.2.zip` → PASS。

## 2026.12.28.2（versionCode `2026122802`）

在 `2026.12.25.1` 基础上修复「未连接 Wi-Fi 开启系统热点后 AirDrop 无法收发」的问题，针对小米 13 Ultra（`ishtar`，5.15.197）。LSPosed 模块与 `xos_bridge` 仍保持上游 0 修改。

### 修复内容

- **热点 + Wonder tap 共存（provider PCL）**：已有 SoftAP 时，S24 `policy_mgr_get_pcl()` 在 `PM_PASSTHRU_MODE` 下返回 `PM_MAX_PCL_TYPE`，`policy_mgr_allow_concurrency` 报 `pcl is invalid` 并返回 `-EPERM`，导致 `wonder0` 无法创建。`kernel/ishtar/provider/apply-ishtar.sh` 仅在 `mode == PM_PASSTHRU_MODE && pcl == PM_MAX_PCL_TYPE` 时将 PCL 回退为 `PM_NONE`。
- **5GHz 热点/异频 Wi-Fi 信道跳频（`xos_engine/android/hopping.c`）**：provider 对同一 MAC 上任意不同主频（即使同一 80MHz 块）按 MCC 处理，未启用 channel hopping 时报 `STA MCC, CH hopping disabled`（`-22`），`wonder0` 启动失败；上游 `hopping.c` 只检查 `wlan0`，而热点接口是 `wlan2`。改为 `find_wifi_iface()` 扫描所有 `wlan*`，`conflicts()` 将任何不同于 AWDL 5745 的 5/6GHz 主频视为冲突，自动启用 provider 的跳频调度。

### 真机验证（2026-12-28，小米互传 5.5.2 / 50502）

- 2.4GHz 热点（ch11）+ Wi-Fi 开启未连接：`wonder0` / `xos0` 在线，`AirDropServer` 绑定 `xos0`，`NsdAdvertiser` 注册 `_airdrop._tcp`，`XosEngine` 输出 `mdns bridge: own AirDrop records ptr=1 srv=1`。
- 5GHz 热点强制 5765MHz（20MHz）+ Wi-Fi 开启未连接：无 `STA MCC` / `-22`，`wlan_hdd_wondertap_set_chan_sched` 持续 16 信道跳频调度，`wonder0` / `xos0` 在线，`AirDropServer` 绑定，mDNS 正常，并收到 AWDL 对端帧（`add peer`）。
- 5GHz 热点自动 5745MHz：正常启动（与 AWDL 同频无需跳频）。
- 普通 5GHz STA（`TP-LINK_5G_EA57`，ch40 / 5200MHz）+ Wi-Fi 已连接：`channel hopping: AWDL 5745 MHz shares the radio with Wi-Fi 5200 MHz`，跳频调度正常，AirDrop 接收与 mDNS 正常。
- 已知限制：若 Wi-Fi 开关本身完全关闭再开热点，小米互传 App 层（`WifiConflictManager` / `AwdlManager`）判定 `WiFi radio off` 并停止 XOS，第三方 LSPosed 模块也会 defer；此时保持 Wi-Fi 开关开启（无需连接任何网络）即可正常工作。

### 产物与校验

| 产物 | SHA-256 |
| --- | --- |
| `out/MiAirDrop-2026.12.28.2.zip` | `b4b3ec7cf90af1af319c705fb76c9448db811e2728ab6869a987eae074d1e327` |
| `out/kmods/qca_cld3_kiwi_v2.ko`（S24 provider，内部名 `kiwi_v2`） | `dbc226c96a1565f2f3f48e560ce9a05eaa790fe002022b47d9df6a46e35f6c32` |
| `out/kmods/wonder.ko`（Wonder 消费者） | `58e56a9c1a9c8830c30c6fe1f2a4697ee69469b8c58f63959c550627a6c746ba` |
| `out/kmods/mhifix.ko`（`cnss2` `fw_mem` 释放） | `8ff1f963bbacd87945529527fbf038624684038a5dd569b9995c0f11c7d3e895` |
| `amss20.bin`（S24 `S928BXXU6EZIF`，6,447,168 字节） | `37d409044902fb5e4eb47aff5c543adb0dfd6a56e4e38ff723feb823bc8b522f` |

- `python3 -B tools/verify.py out/MiAirDrop-2026.12.28.2.zip` → PASS；`python3 -B tools/build.py --test-only` → PASS。
- 该 ZIP 已在真机安装并保留 `state/last_success` 自动启用，启动约 60 s 到达 `READY READY_OK`。

## 2026.12.25.1（versionCode `2026122501`）

首个公开发布版：面向 **小米 13 Ultra（`ishtar`，2304FPN6DC）**、SM8550 `kalama`、`kiwi_v2` 的 **Android 13 / 5.15 内核** KernelSU 模块，将上游 MiAirDrop 6.6 的 AirDrop（AWDL + XOS）能力带到 5.15 机型。LSPosed 模块沿用上游，0 修改。

### 亮点

- **完整 AirDrop 互传（小米 ↔ Mac / iPhone）**：S24 官方 `qcacld-3.0` `kiwi_v2` 驱动 + S24 官方 Wonder 固件 `amss20.bin` + 上游 `wonder` 消费者 + 上游 `xos_bridge` / `xos_engine`（内置 AWDL 引擎）。
- **被动接收（无需手动触发分享）**：上游 LSPosed 模块在「所有人」可见开关（`mishare_switch_status=2`）下自动发送 `AIRDROP_FORCE_START_RECEIVE`。本版在 `xos_engine/android/io.c` 创建 `xos0` 时、接口 UP 之前关闭 IPv6 DAD（`accept_dad=0`、`dad_transmits=0`），解决 Android 5.15 下 `xos0` link-local 地址约 1 秒 `tentative` 导致 `AirDropServer` 3 次绑定重试均 `EADDRNOTAVAIL`、跳过 mDNS 注册与 AWDL 预启动的问题。修复后被动接收在 `xos0` 上成功绑定监听、注册 `_airdrop._tcp` 并响应苹果设备的 `POST /Discover`。
- **运行时热切换，不动开机固件路径**：开机阶段保持原厂 Wi-Fi；`sys.boot_completed=1` 后由模块停 Wi-Fi、`rmmod` 原厂驱动、用 `mhifix.ko` 释放 `cnss2` 预留的 `fw_mem`、加载 S24 驱动与 Wonder，再发布 XOS Binder。**不依赖 KernelSU preinit**，原厂驱动/固件/INI 文件永不修改。
- **双 WLAN 加速兼容（单 STA / STA+STA）**：小米「双 WLAN 加速」下同一射频同时存在两个非 MLO STA（`wlan0` 5 GHz + `wlan1` 2.4 GHz）时，S24 原生驱动会以 `STA+STA present, wonder tap is not allowed` 拒绝 Wonder tap。本版在 provider 适配层新增可选模块参数 `wonder_dual_sta`（默认 `0`，不传参时与 S24 原版行为一致），仅放宽“恰好两个非 MLO STA”这一种情况；`>2` 个 STA 仍拒绝，后续并发 / MCC + 跳频检查全部照常生效。**无需关闭「双 WLAN 加速」**，单 STA 场景不受影响。
- **安全护栏**：首次 `arm` 单次测试；`CRASH_GUARD` 在遗留 `attempted` 时自动 `disable` 回退原厂；受控失败自动恢复原厂驱动并保留实时内核日志。
- **成功后默认启用**：首次到达 `READY`（写入 `state/last_success`）后，后续每次开机自动启用，无需再手动 `arm`；可通过 `custom.conf` 的 `AUTO_ENABLE_AFTER_SUCCESS=0` 恢复纯单次语义。
- **面向未来小米 App 更新**：小米侧契约（Wonder 内核 ABI、XOS Binder 服务与命令/事件、`xos_bridge`、LSPosed）保持上游原样；`xos_engine` 仅有一处本地 TAP IPv6 DAD 平台适配，不涉及任何 App 协议；版本检查只有下限 `MISHARE_MIN_VERSION_CODE=50404`，无上限。

### 回退与安全

- 首次安装后模块默认休眠，重启仍为原厂 Wi-Fi，确认系统正常后手动启用一次：
  ```sh
  su -c "touch /data/adb/modules/miairdrop/arm" && reboot
  ```
- 想回到原厂 Wi-Fi：在 KernelSU 中停用/卸载模块，或
  ```sh
  su -c "touch /data/adb/modules/miairdrop/disable" && reboot
  ```
- 意外重启/失败时模块会自动写入 `disable`，下次开机回到原厂驱动与固件路径。

### 产物与校验

| 产物 | SHA-256 |
| --- | --- |
| `out/MiAirDrop-2026.12.25.1.zip` | `b7caf8abdef9e1782e0717a00968f222abf4bb5c8af4ad08b4d1d57b3b3f87db` |
| `out/kmods/qca_cld3_kiwi_v2.ko`（S24 provider，内部名 `kiwi_v2`） | `53a5526d4bdff22497670ff5790b38a5a4d1e745e9b27fae8cb34d86c91cf5d0` |
| `out/kmods/wonder.ko`（Wonder 消费者） | `58e56a9c1a9c8830c30c6fe1f2a4697ee69469b8c58f63959c550627a6c746ba` |
| `out/kmods/mhifix.ko`（`cnss2` `fw_mem` 释放） | `8ff1f963bbacd87945529527fbf038624684038a5dd569b9995c0f11c7d3e895` |
| `amss20.bin`（S24 `S928BXXU6EZIF`，6,447,168 字节） | `37d409044902fb5e4eb47aff5c543adb0dfd6a56e4e38ff723feb823bc8b522f` |

- 三个 `.ko` 使用与本机内核 `5.15.197-android13-8-00017-g6a42d5ffa908-ab15936251` 相同的 clang `r450784e` 编译；`MODVERSIONS` 严格符号校验：provider 537 项、wonder 101 项、mhifix 17 项，**0 缺失、0 CRC 不匹配**。
- `python3 -B tools/verify.py out/MiAirDrop-2026.12.25.1.zip` → PASS；`python3 -B tools/build.py --test-only` → PASS。

### 真机验证记录（2026-12-25）

- 测试机：小米 13 Ultra `ishtar`，内核 `5.15.197-android13-8-00017-g6a42d5ffa908-ab15936251`，KernelSU，SELinux Enforcing，小米互传 `versionCode 50502`（`5.5.2_20261215_1841`）。
- 默认自动启用：不创建 `arm`，保留 `state/last_success` 普通重启 → 约 48 s 到达 `READY READY_OK`，Binder `com.domestic.xoscomm.IDomesticXOsComm/default` 可查。
- 双 WLAN 状态：`wlan0` 5 GHz（TP-LINK_5G_EA57，ch40/5200 MHz）+ `wlan1` 2.4 GHz（TP-LINK_EA57，ch11/2462 MHz），模块参数 `prealloc_disabled=Y`、`wonder_dual_sta=Y`。
- `XOS_ENGINE_LOG=8 xos_bridge --runtime-test builtin 149 8`：
  - `start`: `errno:0`，`native_status:"RUNNING channel=149 evloop=up"`，`xos_ifindex:36`、`monitor_ifindex:34`、`raw_ifindex:35`；
  - 连续采样全程 `RUNNING`；`stop`: `errno:0`，`resource_gate_clear:true`；
  - `wonder0` / `wondertap0` / `xos0` 均已创建并 UP；
  - XosEngine 与 Mac `cui0v0的mac mini`（`5a:87:d6:8d:8f:1b`）完成真实 AWDL 帧交换：`send PSF/MIF`、`receive MIF`、mDNS 服务响应、`TX action 193, data 10`、`RX action 27`，停止后 `SET_STATION_INFO removed peer`。
- 用户真机确认：双 WLAN 加速开启时小米 ↔ Mac **双向发现与互传成功**。
- 被动接收验证（不打开分享页、只把可见性开关设为「所有人」）：
  - LSPosed 钩子正常安装：`MiAirDropCoex: installed hook=...`、`installed receive switch hooks=...`；开关切换后日志 `MiAirDropCoex: AirDrop receiving on (everyone)`；
  - 小米互传开始接收：`AirDropService: receive AWDL pre-start requested generation=1` → `XosEngine: start: channel 149` → `AwdlManager: XOS ready for AirDropReceive ... ch=149`；
  - `xos0` 在 `accept_dad=0`、`dad_transmits=0` 下立即以非 `tentative` 的 `fe80::.../64` UP；
  - `AirDropServer: Server listener bound to xos0 port=43337`（无 `EADDRNOTAVAIL` / `listener not bound` 报错）；
  - `AirDropService: receive AWDL pre-start ready generation=1`、`NsdAdvertiser: Registering NSD service on bound network: 106`、`serviceDiscovery: [MdnsAdvertiser.xos0] ... _airdrop._tcp ... port: 43337 ... model=xiaomi`，`XosEngine: mdns bridge: own AirDrop records ptr=1 srv=1 (port 43337) txt=1`；
  - Mac 端 `sharingd` 通过 `awdl0` 解析并连接该服务，手机端收到 `AirDropServer: request=null ... POST /Discover` 并返回 `200 bytes=597`；此前 Mac 端 AirDrop 出现设备并成功发起过 `Ask`（测试中由用户侧拒绝，仅验证可达性）。
- 发布 ZIP `2026.12.25.1` 在已验证的 `2026.12.24.3` 基础上仅增加 `xos_engine/android/io.c` 的 IPv6 DAD 修复并重新编译 `xos_bridge`；三个 `.ko`、固件与脚本未变。

### 兼容范围与已知限制

- 仅适用于 5.15 内核系列且符号 CRC 与上述内核一致的小米 13 Ultra / 同平台（`kalama` + `kiwi_v2`）设备；OTA 更新内核后需用 `tools/build-ishtar-kmods.sh` 重新构建。
- 小米互传 App 要求 `versionCode >= 50404`（已测试 `50501`）。
- `XOS_ENGINE` 默认 `builtin`；若上游未来改用外部 XOS `.so`，可在 `config.sh` 中改为该库绝对路径。
- LSPosed 模块可选，只用于 AirDrop 传输期间尽量保持 5 GHz Wi-Fi 连接，不影响基础功能。

### 安装速览

1. KernelSU 管理器刷入 `MiAirDrop-2026.12.25.1.zip`，重启（此时仍为原厂 Wi-Fi）。
2. 首次测试：`su -c "touch /data/adb/modules/miairdrop/arm" && reboot`，等待约 1–2 分钟到达 `READY`。
3. 在「小米互传 → 与 Apple 设备互传」中搜索并传输；被动接收需安装并启用 LSPosed 模块、作用域勾选小米互传，然后在控制中心/小米互传把可见性设为「所有人」（10 分钟窗口）即可被苹果设备发现。此后开机默认自动启用。

详细构建、架构与故障排查见 [README.md](README.md)。

### Credits and licenses

- [MiAirDrop](https://github.com/wxxsfxyzm/MiAirDrop) by wxxsfxyzm / [MiAirDrop-6.6](https://github.com/ColdLemonTea/MiAirDrop-6.6) by ColdLemonTea：上游模块、Wonder 消费端、AWDL/XOS 用户态与 LSPosed 组件。
- [s23-ultra-tweaks](https://github.com/dtechterminal/s23-ultra-tweaks)、[houji-airdrop](https://github.com/ha0xin/houji-airdrop)、K70 Pro 适配：S24 `kiwi_v2` 固件 + Wonder 方案与 `CRASH_GUARD` 安全护栏参考。
- 三星 `SM-S928B` 开源内核（`bushman74/SM-S928B-Kernel`）：S24 官方 `qcacld-3.0` 驱动源码。
- 用户态遵循 GPL-3.0，内核代码遵循其原始许可证。AirDrop 是 Apple Inc. 商标；本项目与小米、三星、Google、Apple 无官方关联。
