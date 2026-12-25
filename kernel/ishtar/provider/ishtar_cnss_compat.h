/* ishtar (kalama, Android 13 5.15 GKI) cnss2 compatibility for S24 qcacld-3.0.
 *
 * ishtar cnss2 exports the older cnss2.h API (same generation as S23). Functions
 * added after ishtar's cnss2.h are stubbed with the exact fallback semantics that
 * S24 pld_pcie.h itself uses for kernels < 5.15. The Wonder ops hand-off is
 * published through qca_s23_wonder_priv, which MiAirDrop's wonder.ko reads.
 */
#ifndef ISHTAR_CNSS_COMPAT_H
#define ISHTAR_CNSS_COMPAT_H

#include <linux/errno.h>
#include <linux/types.h>
#include <linux/device.h>
#include <linux/dma-mapping.h>
#include <linux/pci.h>
#include "cnss2.h" /* ishtar's guarded cnss2.h from WLAN_PLATFORM_INC */

/* Samsung HDM (Hypervisor Device Manager) does not exist on Xiaomi kernels. */
#ifndef NO_HDM_SUPPORT
#define NO_HDM_SUPPORT 1
#endif

extern const void *qca_s23_wonder_priv;

/* ---- time sync ---- */
static inline int cnss_update_time_sync_period(struct device *dev, uint32_t p)
{ return -EOPNOTSUPP; }
static inline int cnss_reset_time_sync_period(struct device *dev)
{ return -EOPNOTSUPP; }

/* ---- IOVA / audio / LPASS direct-link APIs (absent on ishtar cnss2) ---- */
static inline int cnss_pci_get_iova_info(struct device *dev, uint64_t *addr, uint64_t *size)
{ return -EINVAL; }
static inline int cnss_get_fw_lpass_shared_mem(struct device *dev, dma_addr_t *iova, size_t *size)
{ return -EINVAL; }
static inline bool cnss_ipa_wlan_shared_smmu_supported(struct device *dev) { return false; }
static inline bool cnss_get_audio_shared_iommu_group_cap(struct device *dev) { return false; }
static inline bool cnss_audio_is_direct_link_supported(struct device *dev) { return false; }
static inline int cnss_audio_smmu_map(struct device *dev, phys_addr_t paddr, dma_addr_t iova, size_t size)
{ return 0; }
static inline void cnss_audio_smmu_unmap(struct device *dev, dma_addr_t iova, size_t size) { }

/* ---- FW capabilities: CNSS_FW_CAP_DIRECT_LINK_SUPPORT not exposed by ishtar cnss2 ---- */
#ifndef CNSS_FW_CAP_DIRECT_LINK_SUPPORT
#define CNSS_FW_CAP_DIRECT_LINK_SUPPORT 0
#endif
static inline bool cnss_get_fw_cap(struct device *dev, int fw_cap) { return false; }

/* ---- TSF GPIO (only referenced for >= 6.1, stub for completeness) ---- */
static inline int cnss_get_wlan_tsf_gpio(struct device *dev) { return -EOPNOTSUPP; }

/* ---- Wi-Fi Calling mode / thermal cdev (not present in ishtar cnss2) ---- */
#define CNSS_WFC_MODE_OFF 0
#define CNSS_WFC_MODE_ON 1
struct ishtar_cnss_wfc_cfg { int mode; };
#define cnss_wfc_cfg ishtar_cnss_wfc_cfg
static inline int cnss_set_wfc_mode(struct device *dev, struct ishtar_cnss_wfc_cfg cfg)
{ (void)cfg; return -EOPNOTSUPP; }
static inline int cnss_thermal_cdev_register(struct device *dev, unsigned long max_state, int tcdev_id)
{ return 0; }
static inline void cnss_thermal_cdev_unregister(struct device *dev, int tcdev_id) { }
static inline int cnss_get_curr_therm_cdev_state(struct device *dev, unsigned long *state, int tcdev_id)
{ return -EOPNOTSUPP; }

/* ---- Samsung-only cnss sysfs (guarded by SEC_*, stubbed for safety) ---- */
static inline int cnss_sysfs_get_pwr_mode_for_rftestmode(void) { return 0; }
static inline int cnss_sysfs_get_pm_info(void) { return 0; }
static inline void cnss_sysfs_update_driver_status(int32_t s, void *v, void *sa) { }

/* ---- AFC / misc (guarded by CONFIG_AFC_SUPPORT etc., stubbed for safety) ---- */
static inline int cnss_reset_afcmem(struct device *dev, uint8_t slotid) { return -EOPNOTSUPP; }
static inline int cnss_send_buffer_to_afcmem(struct device *dev, const uint8_t *b, uint32_t len, uint8_t s)
{ return -EOPNOTSUPP; }

/* ---- Wonder provider -> consumer hand-off ---- */
static inline int cnss_set_vendor_wonder_priv_data(const void *priv_data)
{
	qca_s23_wonder_priv = priv_data;
	return 0;
}


/* ---- cfg80211 testmode helpers: inline in kernel <6.x when CONFIG_NL80211_TESTMODE=y,
 *     absent from ishtar's GKI config but underlying exports exist in cfg80211.ko ---- */
#include <net/cfg80211.h>
static inline struct sk_buff *ishtar_cfg80211_testmode_alloc_event_skb(struct wiphy *wiphy, int approxlen, gfp_t gfp)
{
	return __cfg80211_alloc_event_skb(wiphy, NULL, NL80211_CMD_TESTMODE,
					  NL80211_ATTR_TESTDATA, 0, -1, approxlen, gfp);
}
static inline void ishtar_cfg80211_testmode_event(struct sk_buff *skb, gfp_t gfp)
{
	__cfg80211_send_event_skb(skb, gfp);
}
#define cfg80211_testmode_alloc_event_skb ishtar_cfg80211_testmode_alloc_event_skb
#define cfg80211_testmode_event ishtar_cfg80211_testmode_event

#endif /* ISHTAR_CNSS_COMPAT_H */
