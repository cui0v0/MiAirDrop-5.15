/* SPDX-License-Identifier: GPL-2.0 */
#ifndef MIAIRDROP_XIAOMI_CONTRACT_H
#define MIAIRDROP_XIAOMI_CONTRACT_H

#define WONDER_XIAOMI_RUNTIME_VALIDATED 0

#ifdef __KERNEL__
#include <linux/errno.h>
#include <linux/types.h>
#else
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
typedef uint32_t u32;
#endif

/* Load-time scope only: 0 registration, 1 lifecycle with no packet I/O,
 * 2 explicitly requested data experiment. Defaults to 0 and is never persisted.
 */
extern unsigned int wonder_runtime_stage;
extern bool wonder_runtime_tx_enabled;
static inline bool xiaomi_wonder_start_allowed(void)
{
	return wonder_runtime_stage >= 1 && wonder_runtime_stage <= 2;
}
static inline bool xiaomi_wonder_data_allowed(void)
{
	return wonder_runtime_stage == 2;
}

static inline int xiaomi_wonder_normalize_cap(u32 raw, u32 *normalized)
{
	u32 nss = (raw >> 15) & 15;

	if (!nss || nss > 8)
		return -ERANGE;
	*normalized = (raw & ~(15U << 15)) | ((nss - 1) << 15);
	return 0;
}

#endif
