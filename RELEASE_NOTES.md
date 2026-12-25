# MiAirDrop 5.15 — Release Notes

## 2026.12.25.1（versionCode `2026122501`）

首个公开发布版：面向 **小米 13 Ultra（`ishtar`，2304FPN6DC）**、SM8550 `kalama`、`kiwi_v2` 的 **Android 13 / 5.15 内核** KernelSU 模块，将上游 MiAirDrop 6.6 的 AirDrop（AWDL + XOS）能力带到 5.15 机型。LSPosed 模块沿用上游，0 修改。

### 亮点

- **完整 AirDrop 互传（小米 ↔ Mac / iPhone）**：S24 官方 `qcacld-3.0` `kiwi_v2` 驱动 + S24 官方 Wonder 固件 `amss20.bin` + 上游 `wonder` 消费者 + 上游 `xos_bridge` / `xos_engine`（内置 AWDL 引擎）。
- **运行时热切换，不动开机固件路径**：开机阶段保持原厂 Wi-Fi；`sys.boot_completed=1` 后由模块停 Wi-Fi、`rmmod` 原厂驱动、用 `mhifix.ko` 释放 `cnss2` 预留的 `fw_mem`、加载 S24 驱动与 Wonder，再发布 XOS Binder。**不依赖 KernelSU preinit**，原厂驱动/固件/INI 文件永不修改。
- **双 WLAN 加速兼容（单 STA / STA+STA）**：小米「双 WLAN 加速」下同一射频同时存在两个非 MLO STA（`wlan0` 5 GHz + `wlan1` 2.4 GHz）时，S24 原生驱动会以 `STA+STA present, wonder tap is not allowed` 拒绝 Wonder tap。本版在 provider 适配层新增可选模块参数 `wonder_dual_sta`（默认 `0`，不传参时与 S24 原版行为一致），仅放宽“恰好两个非 MLO STA”这一种情况；`>2` 个 STA 仍拒绝，后续并发 / MCC + 跳频检查全部照常生效。**无需关闭「双 WLAN 加速」**，单 STA 场景不受影响。
- **安全护栏**：首次 `arm` 单次测试；`CRASH_GUARD` 在遗留 `attempted` 时自动 `disable` 回退原厂；受控失败自动恢复原厂驱动并保留实时内核日志。
- **成功后默认启用**：首次到达 `READY`（写入 `state/last_success`）后，后续每次开机自动启用，无需再手动 `arm`；可通过 `custom.conf` 的 `AUTO_ENABLE_AFTER_SUCCESS=0` 恢复纯单次语义。
- **面向未来小米 App 更新**：小米侧契约（Wonder 内核 ABI、XOS Binder 服务、`xos_bridge` / `xos_engine`、LSPosed）保持上游原样；版本检查只有下限 `MISHARE_MIN_VERSION_CODE=50404`，无上限。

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
| `out/MiAirDrop-2026.12.25.1.zip` | `a80edc67e9d26183fbf92f21cf0679b46cc80cb432623e9fc26e86819d335e50` |
| `out/kmods/qca_cld3_kiwi_v2.ko`（S24 provider，内部名 `kiwi_v2`） | `53a5526d4bdff22497670ff5790b38a5a4d1e745e9b27fae8cb34d86c91cf5d0` |
| `out/kmods/wonder.ko`（Wonder 消费者） | `58e56a9c1a9c8830c30c6fe1f2a4697ee69469b8c58f63959c550627a6c746ba` |
| `out/kmods/mhifix.ko`（`cnss2` `fw_mem` 释放） | `8ff1f963bbacd87945529527fbf038624684038a5dd569b9995c0f11c7d3e895` |
| `amss20.bin`（S24 `S928BXXU6EZIF`，6,447,168 字节） | `37d409044902fb5e4eb47aff5c543adb0dfd6a56e4e38ff723feb823bc8b522f` |

- 三个 `.ko` 使用与本机内核 `5.15.197-android13-8-00017-g6a42d5ffa908-ab15936251` 相同的 clang `r450784e` 编译；`MODVERSIONS` 严格符号校验：provider 537 项、wonder 101 项、mhifix 17 项，**0 缺失、0 CRC 不匹配**。
- `python3 -B tools/verify.py out/MiAirDrop-2026.12.25.1.zip` → PASS；`python3 -B tools/build.py --test-only` → PASS。

### 真机验证记录（2026-12-25）

- 测试机：小米 13 Ultra `ishtar`，内核 `5.15.197-android13-8-00017-g6a42d5ffa908-ab15936251`，KernelSU，SELinux Enforcing，小米互传 `versionCode 50501`。
- 默认自动启用：不创建 `arm`，保留 `state/last_success` 普通重启 → 约 48 s 到达 `READY READY_OK`，Binder `com.domestic.xoscomm.IDomesticXOsComm/default` 可查。
- 双 WLAN 状态：`wlan0` 5 GHz（TP-LINK_5G_EA57，ch40/5200 MHz）+ `wlan1` 2.4 GHz（TP-LINK_EA57，ch11/2462 MHz），模块参数 `prealloc_disabled=Y`、`wonder_dual_sta=Y`。
- `XOS_ENGINE_LOG=8 xos_bridge --runtime-test builtin 149 8`：
  - `start`: `errno:0`，`native_status:"RUNNING channel=149 evloop=up"`，`xos_ifindex:36`、`monitor_ifindex:34`、`raw_ifindex:35`；
  - 连续采样全程 `RUNNING`；`stop`: `errno:0`，`resource_gate_clear:true`；
  - `wonder0` / `wondertap0` / `xos0` 均已创建并 UP；
  - XosEngine 与 Mac `cui0v0的mac mini`（`5a:87:d6:8d:8f:1b`）完成真实 AWDL 帧交换：`send PSF/MIF`、`receive MIF`、mDNS 服务响应、`TX action 193, data 10`、`RX action 27`，停止后 `SET_STATION_INFO removed peer`。
- 用户真机确认：双 WLAN 加速开启时小米 ↔ Mac **双向发现与互传成功**。
- 发布 ZIP `2026.12.25.1` 与上机测试的 `2026.12.24.3` 逐条目比对：仅 `module.prop` 的 `version` / `versionCode` 不同，其余文件（驱动、固件、`xos_bridge`、脚本）完全一致。

### 兼容范围与已知限制

- 仅适用于 5.15 内核系列且符号 CRC 与上述内核一致的小米 13 Ultra / 同平台（`kalama` + `kiwi_v2`）设备；OTA 更新内核后需用 `tools/build-ishtar-kmods.sh` 重新构建。
- 小米互传 App 要求 `versionCode >= 50404`（已测试 `50501`）。
- `XOS_ENGINE` 默认 `builtin`；若上游未来改用外部 XOS `.so`，可在 `config.sh` 中改为该库绝对路径。
- LSPosed 模块可选，只用于 AirDrop 传输期间尽量保持 5 GHz Wi-Fi 连接，不影响基础功能。

### 安装速览

1. KernelSU 管理器刷入 `MiAirDrop-2026.12.25.1.zip`，重启（此时仍为原厂 Wi-Fi）。
2. 首次测试：`su -c "touch /data/adb/modules/miairdrop/arm" && reboot`，等待约 1–2 分钟到达 `READY`。
3. 在「小米互传 → 与 Apple 设备互传」中搜索并传输；此后开机默认自动启用。

详细构建、架构与故障排查见 [README.md](README.md)。

### Credits and licenses

- [MiAirDrop](https://github.com/wxxsfxyzm/MiAirDrop) by wxxsfxyzm / [MiAirDrop-6.6](https://github.com/ColdLemonTea/MiAirDrop-6.6) by ColdLemonTea：上游模块、Wonder 消费端、AWDL/XOS 用户态与 LSPosed 组件。
- [s23-ultra-tweaks](https://github.com/dtechterminal/s23-ultra-tweaks)、[houji-airdrop](https://github.com/ha0xin/houji-airdrop)、K70 Pro 适配：S24 `kiwi_v2` 固件 + Wonder 方案与 `CRASH_GUARD` 安全护栏参考。
- 三星 `SM-S928B` 开源内核（`bushman74/SM-S928B-Kernel`）：S24 官方 `qcacld-3.0` 驱动源码。
- 用户态遵循 GPL-3.0，内核代码遵循其原始许可证。AirDrop 是 Apple Inc. 商标；本项目与小米、三星、Google、Apple 无官方关联。
