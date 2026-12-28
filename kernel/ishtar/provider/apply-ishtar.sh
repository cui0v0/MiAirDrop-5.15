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

# 10. wxx 878154c / 6.6 wonder-peer-ast.patch: raw unicast data frames on the
#     Wonder passthrough vdev go out through the remote peer's AST entry so
#     firmware handles ACKs, aggregation and rate adaptation per peer.
be_tx = "cmn/dp/wifi3.0/be/dp_be_tx.c"
if "dp_tx_wonder_peer_ast" not in load(be_tx):
    sub(be_tx,
        '#include "cdp_txrx_cmn_struct.h"\n',
        "#include <linux/atomic.h>\n"
        "#include <linux/etherdevice.h>\n"
        "#include <linux/ieee80211.h>\n"
        "#include <linux/moduleparam.h>\n"
        "\n"
        '#include "cdp_txrx_cmn_struct.h"\n')
    ast_helper = """/*
 * ishtar: route raw unicast data frames on the Wonder passthrough vdev
 * through the registered remote peer's AST entry instead of the vdev self
 * entry (adapted from wxx 878154c / MiAirDrop 6.6 wonder-peer-ast.patch).
 */
static bool wonder_ast_override = true;
module_param(wonder_ast_override, bool, 0644);
MODULE_PARM_DESC(wonder_ast_override,
                 "Send Wonder raw unicast data via the remote peer AST entry");

static atomic_long_t wonder_ast_overrides = ATOMIC_LONG_INIT(0);

static int dp_wonder_ast_count_get(char *buffer,
                                   const struct kernel_param *param)
{
        return scnprintf(buffer, PAGE_SIZE, "%ld\\n",
                         atomic_long_read(param->arg));
}

static const struct kernel_param_ops dp_wonder_ast_count_ops = {
        .get = dp_wonder_ast_count_get,
};

module_param_cb(wonder_ast_overrides, &dp_wonder_ast_count_ops,
                &wonder_ast_overrides, 0444);
MODULE_PARM_DESC(wonder_ast_overrides,
                 "Wonder data frames submitted with a remote peer AST");

static bool dp_tx_wonder_peer_ast(struct dp_soc *soc, struct dp_vdev *vdev,
                                  qdf_nbuf_t nbuf, uint16_t *ast_idx,
                                  uint16_t *ast_hash)
{
        const struct ieee80211_hdr *header;
        struct dp_peer *peer;
        bool mapped = false;

        if (!nbuf ||
            qdf_nbuf_headlen(nbuf) < offsetof(struct ieee80211_hdr, addr4))
                return false;
        header = (const struct ieee80211_hdr *)qdf_nbuf_data(nbuf);
        if (!ieee80211_is_data(header->frame_control) ||
            is_multicast_ether_addr(header->addr1) ||
            ether_addr_equal(header->addr1, vdev->mac_addr.raw))
                return false;

        peer = dp_peer_find_hash_find(soc, (uint8_t *)header->addr1, 0,
                                     vdev->vdev_id, DP_MOD_ID_TX);
        if (!peer)
                return false;

        /* Only use a link peer whose AST was initialized before its ID. */
        qdf_spin_lock_bh(&soc->peer_map_lock);
        if (peer->vdev == vdev && peer->peer_id != HTT_INVALID_PEER &&
            peer->ast_idx != CDP_INVALID_PEER_AST_IDX &&
            soc->peer_id_to_obj_map[peer->peer_id] == peer) {
                *ast_idx = peer->ast_idx;
                *ast_hash = peer->ast_hash;
                mapped = true;
        }
        qdf_spin_unlock_bh(&soc->peer_map_lock);
        dp_peer_unref_delete(peer, DP_MOD_ID_TX);
        return mapped;
}
"""
    sub(be_tx,
        "QDF_STATUS\ndp_tx_hw_enqueue_be(struct dp_soc *soc, struct dp_vdev *vdev,\n",
        ast_helper +
        "\nQDF_STATUS\ndp_tx_hw_enqueue_be(struct dp_soc *soc, struct dp_vdev *vdev,\n")
    sub(be_tx,
        "\tuint16_t ast_hash = vdev->bss_ast_hash;\n"
        "\tuint32_t hp;\n",
        "\tuint16_t ast_hash = vdev->bss_ast_hash;\n"
        "\tbool use_wonder_peer_ast = false;\n"
        "\tuint32_t hp;\n")
    sub(be_tx,
        "\t\tdp_get_peer_from_tx_exc_meta(soc, (void *)cached_desc,\n"
        "\t\t\t\t\t     tx_exc_metadata,\n"
        "\t\t\t\t\t     &ast_idx, &ast_hash);\n"
        "\t}\n"
        "\n"
        "\thal_tx_desc_cached = (void *)cached_desc;\n",
        "\t\tdp_get_peer_from_tx_exc_meta(soc, (void *)cached_desc,\n"
        "\t\t\t\t\t     tx_exc_metadata,\n"
        "\t\t\t\t\t     &ast_idx, &ast_hash);\n"
        "\t}\n"
        "\n"
        "\tif (READ_ONCE(wonder_ast_override) && !tx_exc_metadata &&\n"
        "\t    vdev->opmode == wlan_op_mode_passthru &&\n"
        "\t    vdev->tx_encap_type == htt_cmn_pkt_type_raw)\n"
        "\t\tuse_wonder_peer_ast = dp_tx_wonder_peer_ast(soc, vdev,\n"
        "\t\t\t\t\t\t\t   tx_desc->nbuf,\n"
        "\t\t\t\t\t\t\t   &ast_idx, &ast_hash);\n"
        "\thal_tx_desc_cached = (void *)cached_desc;\n")
    sub(be_tx,
        "\thal_tx_desc = hal_srng_src_get_next(soc->hal_soc, hal_ring_hdl);\n"
        "\tif (qdf_unlikely(!hal_tx_desc)) {\n"
        "\t\tdp_verbose_debug(\"TCL ring full ring_id:%d\", ring_id);\n"
        "\t\tDP_STATS_INC(soc, tx.tcl_ring_full[ring_id], 1);\n"
        "\t\tDP_STATS_INC(vdev,\n"
        "\t\t\t     tx_i[msdu_info->xmit_type].dropped.enqueue_fail,\n"
        "\t\t\t     1);\n"
        "\t\tdp_sawf_tx_enqueue_fail_peer_stats(soc, tx_desc);\n"
        "\t\tgoto ring_access_fail;\n"
        "\t}\n"
        "\n"
        "\ttx_desc->flags |= DP_TX_DESC_FLAG_QUEUED_TX;\n",
        "\thal_tx_desc = hal_srng_src_get_next(soc->hal_soc, hal_ring_hdl);\n"
        "\tif (qdf_unlikely(!hal_tx_desc)) {\n"
        "\t\tdp_verbose_debug(\"TCL ring full ring_id:%d\", ring_id);\n"
        "\t\tDP_STATS_INC(soc, tx.tcl_ring_full[ring_id], 1);\n"
        "\t\tDP_STATS_INC(vdev,\n"
        "\t\t\t     tx_i[msdu_info->xmit_type].dropped.enqueue_fail,\n"
        "\t\t\t     1);\n"
        "\t\tdp_sawf_tx_enqueue_fail_peer_stats(soc, tx_desc);\n"
        "\t\tgoto ring_access_fail;\n"
        "\t}\n"
        "\n"
        "\tif (use_wonder_peer_ast &&\n"
        "\t    atomic_long_inc_return(&wonder_ast_overrides) <= 3)\n"
        "\t\tpr_info(\"Wonder TX via peer AST vdev %u index %u hash %u self %u\\n\",\n"
        "\t\t\tvdev->vdev_id, ast_idx, ast_hash, vdev->bss_ast_idx);\n"
        "\n"
        "\ttx_desc->flags |= DP_TX_DESC_FLAG_QUEUED_TX;\n")

# 11. wxx 878154c / 6.6 wonder-peer-ast.patch: set the link peer's AST
#     (ast_idx/ast_hash) before dp_peer_find_id_to_obj_add publishes its
#     peer_id, so a TX lookup can never observe a mapped peer with a stale AST.
peer = "cmn/dp/wifi3.0/dp_peer.c"
if "ast_hash: HW AST hash for link peers" not in load(peer):
    sub(peer,
        " * @hw_peer_id: HW ast index\n"
        " * @vdev_id: vdev_id\n"
        " * @peer_type: peer type (link or MLD)\n",
        " * @hw_peer_id: HW ast index\n"
        " * @ast_hash: HW AST hash for link peers\n"
        " * @vdev_id: vdev_id\n"
        " * @peer_type: peer type (link or MLD)\n")
    sub(peer,
        "static inline struct dp_peer *dp_peer_find_add_id(struct dp_soc *soc,\n"
        "\tuint8_t *peer_mac_addr, uint16_t peer_id, uint16_t hw_peer_id,\n"
        "\tuint8_t vdev_id, enum cdp_peer_type peer_type)\n",
        "static inline struct dp_peer *dp_peer_find_add_id(struct dp_soc *soc,\n"
        "\tuint8_t *peer_mac_addr, uint16_t peer_id, uint16_t hw_peer_id,\n"
        "\tuint16_t ast_hash, uint8_t vdev_id, enum cdp_peer_type peer_type)\n")
    sub(peer,
        "\t\t} else {\n"
        "\t\t\tdp_peer_unref_delete(peer, DP_MOD_ID_CONFIG);\n"
        "\t\t\tQDF_ASSERT(0);\n"
        "\t\t\treturn NULL;\n"
        "\t\t}\n"
        "\t\tdp_peer_find_id_to_obj_add(soc, peer, peer_id);\n",
        "\t\t} else {\n"
        "\t\t\tdp_peer_unref_delete(peer, DP_MOD_ID_CONFIG);\n"
        "\t\t\tQDF_ASSERT(0);\n"
        "\t\t\treturn NULL;\n"
        "\t\t}\n"
        "\t\t/* Initialize the link AST before making peer_id visible to TX. */\n"
        "\t\tif (peer_type == CDP_LINK_PEER_TYPE) {\n"
        "\t\t\tpeer->ast_hash = ast_hash;\n"
        "\t\t\tpeer->ast_idx = hw_peer_id;\n"
        "\t\t}\n"
        "\t\tdp_peer_find_id_to_obj_add(soc, peer, peer_id);\n")
    sub(peer,
        "\tpeer = dp_peer_find_add_id(soc, peer_mac_addr, ml_peer_id,\n"
        "\t\t\t\t   hw_peer_id, vdev_id, CDP_MLD_PEER_TYPE);\n",
        "\tpeer = dp_peer_find_add_id(soc, peer_mac_addr, ml_peer_id,\n"
        "\t\t\t\t   hw_peer_id, 0, vdev_id, CDP_MLD_PEER_TYPE);\n")
    sub(peer,
        "\t\tpeer = dp_peer_find_add_id(soc, peer_mac_addr, peer_id,\n"
        "\t\t\t\t\t   hw_peer_id, vdev_id,\n"
        "\t\t\t\t\t   CDP_LINK_PEER_TYPE);\n",
        "\t\tpeer = dp_peer_find_add_id(soc, peer_mac_addr, peer_id,\n"
        "\t\t\t\t\t   hw_peer_id, ast_hash, vdev_id,\n"
        "\t\t\t\t\t   CDP_LINK_PEER_TYPE);\n")
    sub(peer,
        "\t\tif (peer) {\n"
        "\t\t\t/* Updating ast_hash and ast_idx in peer level */\n"
        "\t\t\tpeer->ast_hash = ast_hash;\n"
        "\t\t\tpeer->ast_idx = hw_peer_id;\n"
        "\t\t\tvdev = peer->vdev;\n",
        "\t\tif (peer) {\n"
        "\t\t\tvdev = peer->vdev;\n")

# 12. wxx 878154c: expose wonder_rate_adaptation (default N = fixed VHT MCS 9
#     from the engine's rate mask; Y = firmware rate adaptation up to MCS 9).
if "wonder_rate_adaptation" not in load(wt):
    sub(wt,
        "static bool wonder_dual_sta;\n"
        "module_param(wonder_dual_sta, bool, 0644);\n",
        "static bool wonder_dual_sta;\n"
        "module_param(wonder_dual_sta, bool, 0644);\n"
        "\n"
        "/* ishtar: firmware rate adaptation is opt-in; default N keeps the\n"
        " * fixed VHT MCS from the engine rate mask, as wxx 878154c. */\n"
        "static bool wonder_rate_adaptation;\n"
        "module_param(wonder_rate_adaptation, bool, 0644);\n"
        "MODULE_PARM_DESC(wonder_rate_adaptation,\n"
        "\t\t \"Use firmware rate adaptation for Wonder sessions (default N: fixed rate)\");\n")
    sub(wt,
        "\tif (!params->rate_adaptation_enable) {\n"
        "\t\tret = __wlan_hdd_wondertap_set_fixed_tx_rate(adapter,\n"
        "\t\t\t\t\t\t\t     &params->tx_rate);\n"
        "\t\tif (ret)\n"
        "\t\t\tgoto delete_pe_session;\n",
        "\tif (!params->rate_adaptation_enable ||\n"
        "\t    !READ_ONCE(wonder_rate_adaptation)) {\n"
        "\t\tif (params->rate_adaptation_enable)\n"
        "\t\t\thdd_info(\"wonder_rate_adaptation=0: fixed TX rate nss:%d mcs:%d\",\n"
        "\t\t\t\t params->tx_rate.nss, params->tx_rate.mcs);\n"
        "\t\tret = __wlan_hdd_wondertap_set_fixed_tx_rate(adapter,\n"
        "\t\t\t\t\t\t\t     &params->tx_rate);\n"
        "\t\tif (ret)\n"
        "\t\t\tgoto delete_pe_session;\n")
    sub(wt,
        "\t} else {\n"
        "\t\tg_wt_ctx->is_peer_create_enabled = true;\n"
        "\t\t__wlan_hdd_wondertap_set_tx_rate_mask(adapter,\n"
        "\t\t\t\t\t\t      &params->tx_rate_mask);\n"
        "\t}\n",
        "\t} else {\n"
        "\t\thdd_info(\"wonder_rate_adaptation=1: firmware rate adaptation nss:%d max mcs:%d\",\n"
        "\t\t\t params->tx_rate_mask.max_nss, params->tx_rate_mask.max_mcs);\n"
        "\t\tg_wt_ctx->is_peer_create_enabled = true;\n"
        "\t\t__wlan_hdd_wondertap_set_tx_rate_mask(adapter,\n"
        "\t\t\t\t\t\t      &params->tx_rate_mask);\n"
        "\t}\n")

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
