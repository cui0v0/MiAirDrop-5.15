// SPDX-License-Identifier: GPL-2.0-only
#include <linux/err.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/platform_device.h>
#include <linux/slab.h>
#include <linux/sysctl.h>
#include <net/net_namespace.h>
#include "core.h"
#include "mac80211.h"

/* Published by the S24 Wondertap WLAN provider (qca_cld3_kiwi_v2.ko) once its
 * HDD probe registers Wondertap ops. Struct layout matches struct
 * miairdrop15_wonder_provider: u32 version at 0, ops pointer at 8 (16 bytes). */
extern const void *qca_s23_wonder_priv;

struct xiaomi_wonder_provider_desc {
	u32 version;
	const struct wondertap_ops *ops;
};

struct xiaomi_wonder {
	struct wonder_data *wonder;
	struct mutex lock;
	struct ctl_table table[1];
	struct ctl_table_header *sysctl;
	int enabled;
};

static struct xiaomi_wonder xiaomi_wonder_ctx;
unsigned int wonder_runtime_stage;
bool wonder_runtime_tx_enabled;
module_param_named(runtime_stage, wonder_runtime_stage, uint, 0444);
MODULE_PARM_DESC(runtime_stage, "0 registration only; 1 lifecycle only; 2 data experiment");
module_param_named(tx_enabled, wonder_runtime_tx_enabled, bool, 0444);
MODULE_PARM_DESC(tx_enabled, "Explicit packet transmission experiment; default disabled");
module_param(physical_name, charp, 0444);

static int xiaomi_wonder_enable(struct ctl_table *table, int write,
			       void *buffer, size_t *lenp, loff_t *ppos)
{
	struct xiaomi_wonder *ctx = container_of(table->data,
					       struct xiaomi_wonder, enabled);
	struct ctl_table local = *table;
	int value;
	int ret;

	mutex_lock(&ctx->lock);
	value = ctx->wonder && READ_ONCE(ctx->wonder->provider_ready) ? ctx->enabled : 0;
	local.data = &value;
	ret = proc_dointvec_minmax(&local, write, buffer, lenp, ppos);
	if (!ret && write) {
		if (value && (!ctx->wonder || !READ_ONCE(ctx->wonder->provider_ready)))
			ret = -ENODEV;
		else if (value && !xiaomi_wonder_data_allowed())
			ret = -EOPNOTSUPP;
		else
			ctx->enabled = value;
	}
	mutex_unlock(&ctx->lock);
	return ret;
}

static bool xiaomi_wonder_ops_complete(const struct wondertap_ops *ops)
{
	return ops && ops->init && ops->deinit && ops->set_freq &&
		ops->set_filter && ops->set_fixed_tx_rate && ops->set_tx_rate_mask &&
		ops->get_capabilities && ops->channel_schedule_request &&
		ops->get_mac_tsf && ops->get_channel_status_report && ops->set_station_info;
}

static int __init xiaomi_wonder_init(void)
{
	struct xiaomi_wonder *ctx = &xiaomi_wonder_ctx;
	const struct xiaomi_wonder_provider_desc *provider;
	struct wonder_data *wonder;
	int ret;

	if (wonder_runtime_stage > 2 ||
	    (wonder_runtime_tx_enabled && wonder_runtime_stage != 2))
		return -EINVAL;
	BUILD_BUG_ON(offsetof(struct xiaomi_wonder_provider_desc, ops) != 8);
	BUILD_BUG_ON(sizeof(struct xiaomi_wonder_provider_desc) != 16);
	BUILD_BUG_ON(sizeof(struct wondertap_ops) != 11 * sizeof(void *));
	BUILD_BUG_ON(sizeof(struct wondertap_capability) != 12);
	BUILD_BUG_ON(sizeof(struct wondertap_init_params) != 56);

	mutex_init(&ctx->lock);
	ctx->enabled = 0;
	ctx->wonder = NULL;
	ctx->table[0] = (struct ctl_table) {
		.procname = "wonder_enable", .data = &ctx->enabled,
		.maxlen = sizeof(ctx->enabled), .mode = 0644,
		.proc_handler = xiaomi_wonder_enable,
		.extra1 = SYSCTL_ZERO, .extra2 = SYSCTL_ONE,
	};
	ctx->sysctl = register_net_sysctl(&init_net, "net/wonder", ctx->table);
	if (!ctx->sysctl)
		return -ENOMEM;

	provider = (const struct xiaomi_wonder_provider_desc *)READ_ONCE(qca_s23_wonder_priv);
	if (!provider || provider->version != WONDER_VERSION_XIAOMI_1_6_5 ||
	    !xiaomi_wonder_ops_complete(provider->ops)) {
		pr_err("wonder: S24 Wondertap provider unavailable or incompatible (ptr=%px)\n",
		       provider);
		ret = -EPROTONOSUPPORT;
		goto err_sysctl;
	}

	wonder = wonder_mac80211_init(provider->ops, provider->version);
	if (IS_ERR(wonder)) {
		ret = PTR_ERR(wonder);
		goto err_sysctl;
	}
	mutex_lock(&ctx->lock);
	ctx->wonder = wonder;
	ctx->enabled = 0;
	mutex_unlock(&ctx->lock);
	return 0;

err_sysctl:
	unregister_net_sysctl_table(ctx->sysctl);
	return ret;
}

static void __exit xiaomi_wonder_exit(void)
{
	struct xiaomi_wonder *ctx = &xiaomi_wonder_ctx;
	struct wonder_data *wonder;

	mutex_lock(&ctx->lock);
	wonder = ctx->wonder;
	ctx->enabled = 0;
	ctx->wonder = NULL;
	if (wonder)
		WRITE_ONCE(wonder->provider_ready, false);
	mutex_unlock(&ctx->lock);
	unregister_net_sysctl_table(ctx->sysctl);
	if (wonder)
		wonder_mac80211_exit(wonder);
}

module_init(xiaomi_wonder_init);
module_exit(xiaomi_wonder_exit);
MODULE_DESCRIPTION("Xiaomi15 component Wonder consumer, offline candidate");
MODULE_LICENSE("GPL");
