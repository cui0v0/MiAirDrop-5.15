# Qualcomm 6.6 kernel modules

Build on Linux with Git, curl, tar, make, bc, bison, flex, and the usual Android kernel build dependencies (including libelf and OpenSSL development headers). Use [AOSP Clang r510928](https://android.googlesource.com/platform/prebuilts/clang/host/linux-x86/+/921f6da692b1ffc96a0daa7e741373f0089d40b0/clang-r510928/), Android build 11368308.

```sh
kernel/setup.sh /path/to/workspace
kernel/build.sh /path/to/workspace /path/to/clang-r510928/bin
```

Use Linux paths without spaces for Kbuild. `setup.sh` prepares the pinned Android common 6.6.118 tree and applies the [patch series](patches/series) to MiCode's `dada-v-oss` WLAN tree. It also accepts a local common-kernel archive and WLAN checkout as its second and third arguments. Gitiles can regenerate its compressed archive for the same commit, so the script logs the archive SHA-256 for direct downloads and checks supplied local archives against known hashes. [Pinned revisions and archive hashes](sources.conf)

The build uses the 4 KiB `dada` config and kernel/vendor symbol CRC lists in `abi/dada/`. For a different device ABI, validate its kernel configuration, exported symbol CRCs and firmware interfaces before loading a rebuilt module.

The compatibility headers in `headers/vendor/` are drawn from [MiCode/Xiaomi_Kernel_OpenSource](https://github.com/MiCode/Xiaomi_Kernel_OpenSource/tree/afb5a488a44e7e980b2ef7b4c145703cfcb7aac5). The IPA headers are drawn from [CodeLinaro dataipa](https://git.codelinaro.org/clo/la/platform/vendor/opensource/dataipa/-/tree/14a9075d7d297fc49700724dab7c2a8bd2ebb005). The WLAN profile uses the `sun_gki_peach-v2` configuration and its generated feature definitions. The WLAN patches retain the notices of the files they modify.

`build.sh` writes `wonder.ko` and `qca_cld3_peach_v2.ko` to `out-ko/` under the workspace. The following SHA-256 values identify the files used for the tested release package. Rebuilt kernel modules may differ in build metadata.

| File | Release SHA-256 |
| --- | --- |
| `wonder.ko` | `7b153bfec18f27ae180f9bd9d912d7ac4db06061755cedb287f688eec91d0b71` |
| `qca_cld3_peach_v2.ko` | `a578b6f1484f1cb9cc819eda27aec9fb1222d40d5e2548aa52121a919c14af7e` |
| MiAirDrop 6.6 `2026.12.18.3` ZIP | `775478631c33f3ae155134d0902aad2ca405474864a7422bdf8235b13bced041` |

A clean checkout reproduces the listed ZIP with the listed modules, the checked firmware input, and NDK `30.0.16138531`.
