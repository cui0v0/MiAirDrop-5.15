/* SPDX-License-Identifier: GPL-2.0-only */
/* Minimal stand-in for Qualcomm's vendor qcom-iommu-util.h (header not in GKI). */
#ifndef _QCOM_IOMMU_UTIL_COMPAT_H
#define _QCOM_IOMMU_UTIL_COMPAT_H
#include <linux/types.h>
#include <linux/iommu.h>
#define QCOM_IOMMU_MAPPING_CONF_S1_BYPASS (1U << 0)
#define QCOM_IOMMU_MAPPING_CONF_ATOMIC    (1U << 1)
#define QCOM_IOMMU_MAPPING_CONF_FAST      (1U << 2)
extern int qcom_iommu_get_mappings_configuration(struct iommu_domain *domain);
#endif
