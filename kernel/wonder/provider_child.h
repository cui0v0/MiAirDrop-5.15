/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef MIAIRDROP15_PROVIDER_CHILD_H
#define MIAIRDROP15_PROVIDER_CHILD_H
#include <linux/types.h>

#define MIAIRDROP15_PROVIDER_NAME "miairdrop15-wonder-provider"
struct device;
struct wondertap_ops;

/* Xiaomi version-10 descriptor, owned by the WLAN provider. */
struct miairdrop15_wonder_provider {
	u32 version;
	const struct wondertap_ops *ops;
};

/* Same object is passed to component_bind_all and component_unbind_all. */
struct miairdrop15_wonder_binding {
	struct device *device;
	const struct miairdrop15_wonder_provider *provider;
};
#endif
