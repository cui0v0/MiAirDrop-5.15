#!/usr/bin/env bash
# Native macOS (Apple Silicon) / Linux build entry for ishtar 5.15 modules:
#   qca_cld3_kiwi_v2.ko (S24 provider, module name kiwi_v2)
#   wonder.ko           (Xiaomi Wonder consumer)
#   mhifix.ko           (cnss2 fw_mem DDR release helper)
#
# Requires (macOS, via Homebrew): make coreutils flex bison bc openssl@3 gnu-sed,
# Xcode Command Line Tools (clang/clang++ host tools), curl, python3, git.
#
# Example:
#   tools/build-ishtar-kmods.sh \
#       --boot-img ../miairdrop-blobs/boot.img \
#       --work-dir ~/mad5-build \
#       --stock-ko-dir ../miairdrop-driver \
#       --s24-tree ~/mad5-build/s24-src/tree
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 -B "$SCRIPT_DIR/build_ishtar_kmods.py" "$@"
