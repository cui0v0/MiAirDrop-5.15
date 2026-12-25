# 固件输入说明

本模块在运行时（`sys.boot_completed=1` 之后）把 S24（三星 Galaxy S24 Ultra，`SM-S928B`，`kalama` + `kiwi_v2`）官方
`S928BXXU6EZIF` 基带中的 `amss20.bin` 作为 Wonder/Wondertap 固件加载，用逗号分隔的
`FW_SEARCH_DIRS`（原厂 `/vendor/firmware_mnt/image` 等）作为其余 `bdwlan*`/`regdb`/INI 文件的回退目录。
**模块永不在磁盘上覆盖或替换原厂固件，也永不在开机阶段（preinit / post-fs-data）修改 `firmware_class.path`。**

默认固件（K70 Pro 适配版与 houji 实测验证的同一份 `37d409…` `amss20.bin`，`wonder` 契约版本 `1.6.5` / `10`）：

- 大小：6,447,168 字节
- SHA-256：`37d409044902fb5e4eb47aff5c543adb0dfd6a56e4e38ff723feb823bc8b522f`（前 16 位即 `profile.sh` 的 `FW_TOKEN`）
- 本地现成来源：仓库外同级目录 `MiAirDrop-2026.12.21.8/firmware/37d409044902fb5e/kiwi/amss20.bin`（可直接传给 `--blobs`）

打包时 `tools/build.py --blobs <目录>` 支持以下任一布局（自动按 `FW_TOKEN` 前缀校验 SHA-256）：

1. `<目录>/firmware/37d409044902fb5e/kiwi/amss20.bin`（标准布局，包内路径即 `firmware/37d409044902fb5e/kiwi/amss20.bin`）
2. `<目录>/37d409044902fb5e/kiwi/amss20.bin` 或直接 `<目录>/kiwi/amss20.bin` 所在上层目录（如 K70 的 `firmware/` 目录）
3. `<目录>/amss20.bin`（平铺单文件目录）

`tools/build.py` 会把固件的完整 SHA-256 写入包内 `config.sh` 的 `FW_SHA256`，启动前和加载前各校验一次。
如需临时测试其它固件版本而不重打包，可在设备 `/data/adb/modules/miairdrop/custom.conf` 中设置：

```sh
FW_OVERRIDE_FW_DIR=/data/local/tmp/my-fw   # 该目录下需有 kiwi/amss20.bin
FW_OVERRIDE_SHA256=<64位十六进制sha256>     # 可选，强烈建议填写
```

注意：`FW_OVERRIDE_FW_DIR` 所在目录必须可带 `u:object_r:firmware_file:s0` 标签（controller 会执行 `chcon`），
且同级回退依赖 `FW_SEARCH_DIRS` 里的原厂目录。
