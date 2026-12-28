#!/usr/bin/env bash
# Apply ishtar (kalama 5.15) compatibility edits to a private copy of S24 qcacld-3.0.
# Usage: apply-ishtar.sh <staging_dir_containing_qcacld-3.0>
# Idempotent, mtime-preserving, pure Python 3 (no GNU sed/perl dependency).
set -euo pipefail
STAGING="$1"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
python3 -I - "$STAGING/qcacld-3.0" "$HERE/ishtar_cnss_compat.h" <<'PY'
import pathlib
import re
import sys

q = pathlib.Path(sys.argv[1])
compat_src = pathlib.Path(sys.argv[2])

dst_compat = q / "core/pld/src/ishtar_cnss_compat.h"
if not dst_compat.exists() or dst_compat.read_bytes() != compat_src.read_bytes():
    dst_compat.write_bytes(compat_src.read_bytes())

edited = {}


def load(rel):
    if rel not in edited:
        edited[rel] = (q / rel).read_text(encoding="utf-8")
    return edited[rel]


def store(rel, new_text):
    edited[rel] = new_text


def sub(rel, old, new, required=True):
    text = load(rel)
    if old in text:
        store(rel, text.replace(old, new))
    elif required and new not in text:
        raise SystemExit(f"pattern not found in {rel}: {old[:80]!r}")


pcie = "core/pld/src/pld_pcie.c"
# 1. BUS_EVENT_PCI_LINK_RESUME_FAIL case block absent in ishtar cnss2.h
text = load(pcie)
text, n = re.subn(r"[ \t]*case BUS_EVENT_PCI_LINK_RESUME_FAIL:\n(?:.*\n){2}", "", text)
store(pcie, text)

# 2. cnss_wlan_driver fields absent in ishtar cnss2.h
text = load(pcie)
out = []
for line in text.splitlines(keepends=True):
    if ".set_therm_cdev_state = pld_pcie_set_thermal_state," in line:
        continue
    if ".collect_driver_dump = pld_pcie_collect_driver_dump," in line:
        continue
    out.append(line)
store(pcie, "".join(out))

# 3. Recovery reason enum: ishtar cnss2 only has DEFAULT/LINK_DOWN/RDDM/TIMEOUT
sub(pcie, "cnss_reason = CNSS_REASON_FW_ASSERTION_FAIL;", "cnss_reason = CNSS_REASON_DEFAULT;")

# 4. CFI: ishtar cnss2 update_status is void (*)(struct pci_dev *, uint32_t)
text2, n = re.subn(r"static void pld_pcie_uevent\(struct pci_dev \*pdev,\s*enum cnss_driver_status status\)",
                   "static void pld_pcie_uevent(struct pci_dev *pdev, uint32_t status)", load(pcie))
if n == 0 and "static void pld_pcie_uevent(struct pci_dev *pdev, uint32_t status)" not in text2:
    raise SystemExit("pld_pcie_uevent signature not found")
store(pcie, text2)

# 5. Export Wonder provider descriptor pointer for MiAirDrop wonder.ko
wt = "core/hdd/src/wlan_hdd_wondertap.c"
if "EXPORT_SYMBOL_GPL(qca_s23_wonder_priv)" not in load(wt):
    inc = "#include <wlan_hdd_wondertap.h>\n"
    assert inc in load(wt)
    store(wt, load(wt).replace(inc, inc + "const void *qca_s23_wonder_priv;\nEXPORT_SYMBOL_GPL(qca_s23_wonder_priv);\n", 1))

# 6. out-of-tree ipam.ko on ishtar 5.15 has no ipa_uc_*_rdyCB
sub("cmn/qdf/linux/src/i_qdf_ipa.h",
    "#if (LINUX_VERSION_CODE < KERNEL_VERSION(6, 1, 15))",
    "#if 0 /* ishtar out-of-tree ipam has no ipa_uc_*_rdyCB */")

# 8. Xiaomi "dual WLAN acceleration" keeps two non-ML STAs on one radio (wlan0 +
#    wlan1), which S24 refuses for Wonder tap ("STA+STA present"). Opt-in module
#    param (default 0 = byte-identical upstream behaviour) relaxes only the
#    "exactly two non-ML STAs" case; >2 STAs stay rejected and every later driver
#    check (concurrency, MCC + channel hopping) still applies.
if "wonder_dual_sta" not in load(wt):
    sub(wt, "#include <wma.h>\n", "#include <wma.h>\n#include <linux/moduleparam.h>\n")
    sub(wt, "static DEFINE_MUTEX(g_wt_ctx_mutex);\n",
        "static DEFINE_MUTEX(g_wt_ctx_mutex);\n\n"
        "/* ishtar: allow Wonder tap with exactly two non-ML STAs (Xiaomi dual WLAN). */\n"
        "static bool wonder_dual_sta;\n"
        "module_param(wonder_dual_sta, bool, 0644);\n")
    sub(wt,
        "\tif (sta_cnt > 2 ||\n"
        "\t    (sta_cnt == 2 && policy_mgr_is_non_ml_sta_present(hdd_ctx->psoc))) {\n",
        "\tif (sta_cnt > 2 ||\n"
        "\t    (sta_cnt == 2 && !wonder_dual_sta &&\n"
        "\t     policy_mgr_is_non_ml_sta_present(hdd_ctx->psoc))) {\n")

# 9. Android hotspot (SAP) with no STA: the second-connection PCL tables have
#    no SAP + PASSTHRU row (all PM_MAX_PCL_TYPE), so policy_mgr_get_pcl()
#    fails with "pcl is invalid" and wlan_hdd_start_wondertap_intf() rejects
#    the Wonder tap with -EPERM. Treat that unpopulated row as "no PCL
#    restriction" for PASSTHRU only; every later check (new home channel,
#    MCC + channel hopping, SAP concurrency) still applies.
pcl = "components/cmn_services/policy_mgr/src/wlan_policy_mgr_pcl.c"
if "ishtar: unpopulated SAP+PASSTHRU PCL" not in load(pcl):
    sub(pcl,
        "\t/* once the PCL enum is obtained find out the exact channel list with\n"
        "\t * help from sme_get_cfg_valid_channels\n"
        "\t */\n"
        "\tstatus = policy_mgr_get_channel_list(psoc, pcl, mode, pcl_channels,\n",
        "\t/* ishtar: unpopulated SAP+PASSTHRU PCL: allow Wonder tap with SAP */\n"
        "\tif (mode == PM_PASSTHRU_MODE && pcl == PM_MAX_PCL_TYPE)\n"
        "\t\tpcl = PM_NONE;\n"
        "\n"
        "\t/* once the PCL enum is obtained find out the exact channel list with\n"
        "\t * help from sme_get_cfg_valid_channels\n"
        "\t */\n"
        "\tstatus = policy_mgr_get_channel_list(psoc, pcl, mode, pcl_channels,\n")

for rel, new_text in edited.items():
    p = q / rel
    if p.read_text(encoding="utf-8") != new_text:
        p.write_text(new_text, encoding="utf-8")

# 7. Prevent git log/reflog build-tag lookups on a non-git staging tree
defcfg = q / "configs/pineapple_gki_kiwi-v2_defconfig"
if "CONFIG_BUILD_TAG=n" not in defcfg.read_text(encoding="utf-8"):
    with defcfg.open("a", encoding="utf-8") as f:
        f.write("\nCONFIG_BUILD_TAG=n\n")
PY
