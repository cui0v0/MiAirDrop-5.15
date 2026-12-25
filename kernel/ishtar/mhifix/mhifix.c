// SPDX-License-Identifier: GPL-2.0-only
/*
 * One-shot helper for ishtar (Xiaomi 13 Ultra, kalama 5.15, PCI 17cb:1107) before
 * hot-swapping the Wi-Fi firmware with a different amss20.bin.
 *
 * Why needed on ishtar (verified against phone's real mhi.ko and cnss2.ko):
 *  1) cnss2 fw_mem DDR buffers: rmmod qca_cld3_kiwi_v2 only calls cnss_wlan_disable(CNSS_OFF).
 *     fw_mem DDR buffers allocated at boot stay allocated (va/pa non-NULL); they are only
 *     freed by cnss_pci_remove() on module unload of cnss2 itself. On the next firmware boot
 *     cnss_wlfw_request_mem_ind_cb() updates fw_mem[i].size/type, and cnss_pci_alloc_fw_mem()
 *     only allocates entries where !fw_mem[i].va. A larger new firmware would be told it owns
 *     more DDR than is mapped -> SMMU fault / panic.
 *  2) MHI BHIe tables (img_pre_alloc): cnss2 sets mhi_cntrl->img_pre_alloc = 1 (dmesg:
 *     "Notify MHI to use already allocated images", mhi_cntrl + 0x28c = 1). With
 *     img_pre_alloc != 0, mhi_free_bhie_table() is a no-op and mhi_alloc_bhie_table() skips
 *     allocation, so the boot-time FBC/RDDM tables are reused for the new (larger) amss20.bin.
 *     Same fix as S23: set img_pre_alloc = 0, free both tables, and NULL their pointers so
 *     mhi_prepare_for_power_up() reallocates them at their proper sizes.
 *
 * Layout offsets verified by disassembling /vendor/lib/modules/mhi.ko and cnss2.ko from ishtar
 * (NOT upstream <linux/mhi.h>, whose struct mhi_controller layout differs on this vendor kernel):
 *   struct mhi_device:    .mhi_cntrl = +0x10, .dev = +0x28
 *   struct mhi_controller:
 *     +0x00 cntrl_dev, +0x08 mhi_dev, +0x18 regs, +0x20 bhi, +0x28 bhie
 *     +0x60 rddm_size, +0x68 sbl_size, +0x70 seg_len, +0x78 reg_len
 *     +0x80 fbc_image (struct image_info *), +0x88 rddm_image (struct image_info *)
 *     +0x140 pm_mutex, +0x170 pm_lock, +0x17c pm_state (u32, MHI_PM_DISABLE = 1)
 *     +0x28c img_pre_alloc (bool), +0x28e fbc_download (bool)
 *   mhi_free_bhie_table() disassembly (mhi.ko +0xbc6c):
 *     skips if mhi_cntrl->img_pre_alloc != 0;
 *     ii = *pp; buf_array = ii->mhi_buf (*ii); n = ii->entries (*(u32 *)(ii + 0x10));
 *     for i in 0..n-1: dma_free_attrs(cntrl_dev, b[i].len (+0x18), b[i].buf (+0x00),
 *                                      b[i].dma_addr (+0x10), DMA_ATTR_FORCE_CONTIGUOUS);
 *     then kfree(buf_array), kfree(ii), *pp = NULL.
 *   struct cnss_fw_mem (cnss2.ko, 40 bytes):
 *     +0x00 size, +0x08 va, +0x10 pa, +0x18 valid(u8), +0x1c type(u32), +0x20 attrs(ulong)
 *     plat_priv + 0x6a0 = fw_mem_seg_len (u32), plat_priv + 0x6a8 = fw_mem[].
 *     fw_mem[i].type: 1 = DDR, 4 = ramdump (from cnss_wlfw_request_mem_ind_cb).
 *     cnss_pci_remove() frees each (size, va, pa, attrs) and clears size/va/pa/type, then seg_len.
 *
 * Safety:
 *   - Never touches memory unless PCI 17cb:1107, MHI child, back-pointer checks, and
 *     pm_state == MHI_PM_DISABLE all pass.
 *   - mode=0 (default): read-only report and validate (prints MIAIRDROP_MHIFIX_OK mode=report).
 *   - mode=1: free BHIe tables and fw_mem buffers (prints MIAIRDROP_MHIFIX_OK mode=freed).
 *   - Module init always returns -EAGAIN after doing its work (never resident).
 */
#include <linux/module.h>
#include <linux/kernel.h>
#include <linux/pci.h>
#include <linux/device.h>
#include <linux/dma-mapping.h>
#include <linux/slab.h>
#include <linux/string.h>
#include <linux/stddef.h>
#include <linux/errno.h>
#include <linux/delay.h>

#define ISHTAR_MHI_PM_DISABLE 0x1

/* struct mhi_device offsets (verified on ishtar mhi.ko) */
#define OFF_MHIDEV_CNTRL 0x10
#define OFF_MHIDEV_DEV   0x28

/* struct mhi_controller offsets (verified on ishtar mhi.ko, NOT linux/mhi.h) */
#define OFF_C_CNTRL_DEV     0x00
#define OFF_C_MHI_DEV       0x08
#define OFF_C_RDDM_SIZE     0x60
#define OFF_C_SBL_SIZE      0x68
#define OFF_C_SEG_LEN       0x70
#define OFF_C_FBC_IMAGE     0x80
#define OFF_C_RDDM_IMAGE    0x88
#define OFF_C_PM_STATE      0x17c
#define OFF_C_IMG_PRE_ALLOC 0x28c
#define OFF_C_FBC_DOWNLOAD  0x28e

/* cnss2 plat_priv / cnss_fw_mem offsets (verified on ishtar cnss2.ko) */
#define CNSS_FW_MEM_SEG_LEN_OFF 0x6a0
#define CNSS_FW_MEM_OFF         0x6a8
#define MAX_FW_SEGS             52 /* 0x820 / 0x28 per cnss_get_mem_segment_info bound */

struct ishtar_mhi_buf {
	void *buf;
	char *name;
	dma_addr_t dma_addr;
	size_t len;
};

/* struct image_info { struct mhi_buf_info *mhi_buf; void *bhi_vec; u32 entries; } */
struct ishtar_image_info {
	struct ishtar_mhi_buf *mhi_buf;
	void *bhi_vec;
	u32 entries;
};

struct ishtar_fw_mem {
	size_t size;
	void *va;
	phys_addr_t pa;
	u8 valid;
	u32 type;
	unsigned long attrs;
};

struct ishtar_cn_mem_segment {
	size_t size;
	void *va;
	phys_addr_t pa;
};

extern int cnss_get_mem_segment_info(int type, struct ishtar_cn_mem_segment *segment,
				     u32 segment_count);

static int mode;
module_param(mode, int, 0444);
MODULE_PARM_DESC(mode, "0=report only (default), 1=free MHI BHIe tables and cnss2 fw_mem buffers");

static unsigned long plat_env;
module_param(plat_env, ulong, 0444);
MODULE_PARM_DESC(plat_env, "Optional address of cnss2 plat_env symbol (from kallsyms); 0 = auto-decode");

static inline u32 r32(unsigned long base, unsigned long off)
{
	u32 v = 0;

	if (copy_from_kernel_nofault(&v, (const void *)(base + off), sizeof(v)))
		return 0xffffffffU;
	return v;
}

static inline u8 r8(unsigned long base, unsigned long off)
{
	u8 v = 0xff;

	if (copy_from_kernel_nofault(&v, (const void *)(base + off), sizeof(v)))
		return 0xff;
	return v;
}

static inline unsigned long r64(unsigned long base, unsigned long off)
{
	unsigned long v = 0;

	if (copy_from_kernel_nofault(&v, (const void *)(base + off), sizeof(v)))
		return 0;
	return v;
}

static inline void w8(unsigned long base, unsigned long off, u8 v)
{
	WRITE_ONCE(*(u8 *)(base + off), v);
}

static inline void w64(unsigned long base, unsigned long off, unsigned long v)
{
	WRITE_ONCE(*(unsigned long *)(base + off), v);
}

static int decode_adrp_ldr(unsigned long pc, unsigned long *target)
{
	const u32 *p;
	u32 adrp, ldr;
	s64 imm;
	int hops;

	for (hops = 0; hops < 4; hops++) {
		int sk;

		/* Skip HINT / PAC / BTI instructions (0xd503xxxx with low bits 0x1f,
		 * e.g. nop 0xd503201f, paciasp 0xd503233f, bti c 0xd503245f), advancing
		 * BOTH p and pc together so branch/immediate PC is exact. */
		p = (const u32 *)pc;
		for (sk = 0; sk < 8; sk++) {
			if ((p[sk] & 0xffff001fu) != 0xd503001fu)
				break;
			pc += 4;
		}
		p = (const u32 *)pc;
		adrp = p[0];
		if ((adrp & 0x9f000000) == 0x90000000) {
			ldr = p[1];
			/* LDR Xn, [Xm, #imm] or LDR Xn, [Xm] */
			if ((ldr & 0xffc00000) != 0xf9400000)
				return -EINVAL;
			if (((ldr >> 5) & 0x1f) != (adrp & 0x1f))
				return -EINVAL;
			imm = (s64)((adrp >> 5) & 0x7ffff) << 2 |
			      (s64)((adrp >> 29) & 0x3);
			imm = (imm << 43) >> 43; /* sign extend 21-bit */
			imm <<= 12;
			*target = (pc & ~0xfffUL) + imm + (((ldr >> 10) & 0xfff) * 8);
			return 0;
		}
		if ((adrp & 0xfc000000) == 0x14000000) { /* b <imm26> */
			s32 off = (s32)(adrp << 6) >> 4;
			pc = (unsigned long)((long)pc + (long)off);
			continue;
		}
		pr_err("mhifix: decode stopped at %px insn=%#x\n", (void *)pc, adrp);
		return -EINVAL;
	}
	return -EINVAL;
}

static int find_mhi_child(struct device *dev, void *data)
{
	return !strncmp(dev_name(dev), "mhi_", 4);
}

static size_t table_bytes(unsigned long ii_ptr)
{
	struct ishtar_image_info ii;
	struct ishtar_mhi_buf b;
	unsigned long bptr;
	size_t s = 0;
	u32 i;

	if (!ii_ptr || copy_from_kernel_nofault(&ii, (const void *)ii_ptr, sizeof(ii)))
		return 0;
	bptr = (unsigned long)ii.mhi_buf;
	if (!bptr)
		return 0;
	for (i = 0; i + 1 < ii.entries && i < 4096; i++) {
		if (copy_from_kernel_nofault(&b, (const void *)(bptr + i * sizeof(b)), sizeof(b)))
			break;
		s += b.len;
	}
	return s;
}

/* Mirror of mhi_free_bhie_table() with img_pre_alloc==0.
 * NOTE: mhi.ko loads dev from [mhi_cntrl + 0] (mhi_cntrl->cntrl_dev == &pdev->dev),
 * NOT mhi_cntrl itself. Passing mhi_cntrl as struct device * corrupts dma_to_phys
 * and frees reserved physical pages into the buddy allocator.
 */
static void free_table(unsigned long cntrl, unsigned long field_ptr)
{
	unsigned long dma_dev = r64(cntrl, OFF_C_CNTRL_DEV);
	unsigned long ii_ptr = r64(field_ptr, 0);
	unsigned long buf_array;
	struct ishtar_image_info ii;
	struct ishtar_mhi_buf b;
	u32 i, n, freed = 0;

	if (!dma_dev || !ii_ptr)
		return;
	if (copy_from_kernel_nofault(&ii, (const void *)ii_ptr, sizeof(ii))) {
		pr_err("mhifix: failed to read image_info at %px\n", (void *)ii_ptr);
		return;
	}
	n = ii.entries;
	if (n > 4096) {
		pr_err("mhifix: implausible bhie entries %u at %px, skipping\n", n, (void *)ii_ptr);
		return;
	}
	buf_array = (unsigned long)ii.mhi_buf;
	pr_info("mhifix: freeing bhie table at %px (dma_dev=%px entries=%u bufs=%px)\n",
		(void *)ii_ptr, (void *)dma_dev, n, (void *)buf_array);
	for (i = 0; buf_array && i < n; i++) {
		if (copy_from_kernel_nofault(&b, (const void *)(buf_array + i * sizeof(b)), sizeof(b)))
			break;
		if (b.len && b.buf) {
			dma_free_attrs((struct device *)dma_dev, b.len, b.buf, b.dma_addr,
				       DMA_ATTR_FORCE_CONTIGUOUS);
			freed++;
		}
	}
	kfree((void *)buf_array);
	kfree((void *)ii_ptr);
	w64(field_ptr, 0, 0);
	pr_info("mhifix: freed %u bhie buffers for table %px\n", freed, (void *)ii_ptr);
}

static int locate_fw_mem(unsigned long plat_priv, u32 *seg_len_out)
{
	unsigned long va[8], pa[8];
	size_t sz[8];
	u32 expected_n = 0, i;
	long found_off = -1;
	int hits = 0;
	long off;

	if (r32(plat_priv, CNSS_FW_MEM_SEG_LEN_OFF) > MAX_FW_SEGS) {
		pr_err("mhifix: plat_priv+%#x seg_len out of range (%#x)\n",
		       CNSS_FW_MEM_SEG_LEN_OFF, r32(plat_priv, CNSS_FW_MEM_SEG_LEN_OFF));
		return -EINVAL;
	}

	for (i = 0; i < 8; i++) {
		unsigned long base = plat_priv + CNSS_FW_MEM_OFF + i * sizeof(struct ishtar_fw_mem);

		sz[i] = r64(base, 0);
		va[i] = r64(base, 8);
		pa[i] = r64(base, 16);
		if (sz[i] || va[i] || pa[i])
			expected_n = i + 1;
	}
	if (expected_n < 1 || expected_n > 8) {
		pr_err("mhifix: unexpected active fw_mem count %u\n", expected_n);
		return -EINVAL;
	}

	/* Unique (fw_mem_seg_len, fw_mem[]) signature near CNSS_FW_MEM_OFF, then verify exact match. */
	for (off = CNSS_FW_MEM_OFF - 0x100; off <= CNSS_FW_MEM_OFF + 0x100; off += 8) {
		u32 cand_len = r32(plat_priv, off - 8);
		u32 k;

		if (cand_len != expected_n)
			continue;
		for (k = 0; k < cand_len; k++) {
			unsigned long base = plat_priv + off + k * sizeof(struct ishtar_fw_mem);

			if (r64(base, 0) != sz[k] || r64(base, 8) != va[k] || r64(base, 16) != pa[k])
				break;
		}
		if (k == cand_len) {
			hits++;
			found_off = off;
		}
	}
	if (hits != 1 || found_off != CNSS_FW_MEM_OFF) {
		pr_err("mhifix: fw_mem location check failed (hits=%d off=%ld)\n", hits, found_off);
		return -EINVAL;
	}

	*seg_len_out = expected_n;
	return 0;
}

static int __init ishtar_mhifix_init(void)
{
	struct pci_dev *pdev;
	struct device *child;
	unsigned long mdev, cntrl, plat_env_ptr = 0, plat_priv = 0;
	u32 pm_state = 0, seg_len = 0;
	unsigned long fw_off = CNSS_FW_MEM_OFF;
	u32 i;
	int tries;

	pr_info("mhifix(ishtar): starting mode=%d\n", mode);

	pdev = pci_get_device(0x17cb, 0x1107, NULL);
	if (!pdev) {
		pr_err("mhifix: no PCI 17cb:1107 found\n");
		return -ENODEV;
	}

	child = device_find_child(&pdev->dev, NULL, find_mhi_child);
	if (!child) {
		pr_err("mhifix: no mhi_ child device on 17cb:1107\n");
		pci_dev_put(pdev);
		return -ENODEV;
	}

	mdev = (unsigned long)child - OFF_MHIDEV_DEV;
	cntrl = r64(mdev, OFF_MHIDEV_CNTRL);
	if (!cntrl || r64(cntrl, OFF_C_MHI_DEV) != mdev ||
	    r64(cntrl, OFF_C_CNTRL_DEV) != (unsigned long)&pdev->dev) {
		pr_err("mhifix: mhi_controller layout back-pointer check failed (cntrl=%px)\n", (void *)cntrl);
		put_device(child);
		pci_dev_put(pdev);
		return -EINVAL;
	}

	pm_state = r32(cntrl, OFF_C_PM_STATE);
	for (tries = 0; pm_state != ISHTAR_MHI_PM_DISABLE && tries < 100; tries++) {
		msleep(20);
		pm_state = r32(cntrl, OFF_C_PM_STATE);
	}
	pr_info("mhifix: mhi dev=%s cntrl=%px pm_state=%#x img_pre_alloc=%u fbc_dl=%u fbc=%px(%zuB) rddm=%px(%zuB)\n",
		dev_name(child), (void *)cntrl, pm_state,
		r8(cntrl, OFF_C_IMG_PRE_ALLOC), r8(cntrl, OFF_C_FBC_DOWNLOAD),
		(void *)r64(cntrl, OFF_C_FBC_IMAGE),
		table_bytes(r64(cntrl, OFF_C_FBC_IMAGE)),
		(void *)r64(cntrl, OFF_C_RDDM_IMAGE),
		table_bytes(r64(cntrl, OFF_C_RDDM_IMAGE)));

	if (pm_state != ISHTAR_MHI_PM_DISABLE) {
		pr_err("mhifix: MHI not in MHI_PM_DISABLE (pm_state=%#x), refusing\n", pm_state);
		put_device(child);
		pci_dev_put(pdev);
		return -EBUSY;
	}

	if (plat_env) {
		plat_env_ptr = plat_env;
	} else if (decode_adrp_ldr((unsigned long)&cnss_get_mem_segment_info, &plat_env_ptr)) {
		pr_err("mhifix: failed to decode cnss_get_mem_segment_info prologue\n");
		put_device(child);
		pci_dev_put(pdev);
		return -EINVAL;
	}
	if (copy_from_kernel_nofault(&plat_priv, (void *)plat_env_ptr, sizeof(plat_priv)) || !plat_priv) {
		pr_err("mhifix: cannot read plat_priv from %px\n", (void *)plat_env_ptr);
		put_device(child);
		pci_dev_put(pdev);
		return -EINVAL;
	}
	pr_info("mhifix: plat_env=%px plat_priv=%px fw_mem_seg_len=%u\n",
		(void *)plat_env_ptr, (void *)plat_priv, r32(plat_priv, CNSS_FW_MEM_SEG_LEN_OFF));

	/* Cross-check plat_priv+0x6a8 entries against exported cnss_get_mem_segment_info(type=0). */
	{
		struct ishtar_cn_mem_segment segs[8];

		memset(segs, 0, sizeof(segs));
		if (cnss_get_mem_segment_info(0, segs, 8)) {
			pr_err("mhifix: cnss_get_mem_segment_info failed\n");
			put_device(child);
			pci_dev_put(pdev);
			return -EINVAL;
		}
		for (i = 0; i < 8; i++) {
			unsigned long base = plat_priv + CNSS_FW_MEM_OFF + i * sizeof(struct ishtar_fw_mem);

			if (r64(base, 0) != segs[i].size || r64(base, 8) != (unsigned long)segs[i].va ||
			    r64(base, 16) != (unsigned long)segs[i].pa) {
				pr_err("mhifix: fw_mem[%u] mismatch vs cnss_get_mem_segment_info\n", i);
				put_device(child);
				pci_dev_put(pdev);
				return -EINVAL;
			}
		}
	}

	if (locate_fw_mem(plat_priv, &seg_len)) {
		put_device(child);
		pci_dev_put(pdev);
		return -EINVAL;
	}

	for (i = 0; i < seg_len; i++) {
		unsigned long base = plat_priv + fw_off + i * sizeof(struct ishtar_fw_mem);
		size_t size = r64(base, 0);
		unsigned long va = r64(base, 8);
		phys_addr_t pa = r64(base, 16);

		pr_info("mhifix: fw_mem[%u] size=%#zx va=%px pa=%pa type=%u attrs=%#lx\n",
			i, size, (void *)va, &pa, r32(base, 0x1c), r64(base, 0x20));
	}

	if (mode != 1) {
		pr_info("mhifix: report-only (mode=%d), nothing freed\n", mode);
		pr_info("MIAIRDROP_MHIFIX_OK mode=report segments=%u\n", seg_len);
		put_device(child);
		pci_dev_put(pdev);
		return -EAGAIN;
	}

	/* 1. Free MHI pre-allocated BHIe tables and clear img_pre_alloc so next power-up reallocs. */
	if (r64(cntrl, OFF_C_CNTRL_DEV) != (unsigned long)&pdev->dev) {
		pr_err("mhifix: cntrl_dev changed, refusing BHIe free\n");
		put_device(child);
		pci_dev_put(pdev);
		return -EINVAL;
	}
	pr_info("mhifix: step 1: clearing img_pre_alloc and freeing BHIe tables via cntrl_dev=%px\n",
		(void *)r64(cntrl, OFF_C_CNTRL_DEV));
	w8(cntrl, OFF_C_IMG_PRE_ALLOC, 0);
	free_table(cntrl, cntrl + OFF_C_FBC_IMAGE);
	free_table(cntrl, cntrl + OFF_C_RDDM_IMAGE);
	pr_info("mhifix: BHIe tables freed and img_pre_alloc cleared; next power-up reallocates\n");
	pr_info("mhifix: step 2: freeing cnss2 fw_mem segments (%u)\n", seg_len);

	/* 2. Free ONLY cnss2 fw_mem DDR segments (type == 1), exactly like S23's mhifix.
	 * Keep .size and .type intact (QMI request_mem_ind_cb overwrites them and
	 * cnss_pci_alloc_fw_mem skips entries with va != NULL), keep fw_mem_seg_len,
	 * and NEVER touch type == 4 (ramdump): its va is a vmalloc-range pointer
	 * (attrs=0) that must not be passed to dma_direct_free as a page address.
	 */
	{
		u32 ddr_freed = 0;

		for (i = 0; i < seg_len; i++) {
			unsigned long base = plat_priv + fw_off + i * sizeof(struct ishtar_fw_mem);
			size_t size = r64(base, 0);
			unsigned long va = r64(base, 8);
			phys_addr_t pa = r64(base, 16);
			unsigned long attrs = r64(base, 0x20);
			u32 type = r32(base, 0x1c);

			if (type != 1 || !va || !size) {
				pr_info("mhifix: skipping fw_mem[%u] type=%u va=%px size=%#zx\n",
					i, type, (void *)va, size);
				continue;
			}
			dma_free_attrs(&pdev->dev, size, (void *)va, pa, attrs);
			w64(base, 0x08, 0);  /* va = NULL */
			w64(base, 0x10, 0);  /* pa = 0 */
			ddr_freed++;
			pr_info("mhifix: freed fw_mem DDR[%u] size=%#zx va=%px pa=%pa type=%u attrs=%#lx\n",
				i, size, (void *)va, &pa, type, attrs);
		}
		if (!ddr_freed) {
			pr_err("mhifix: no DDR fw_mem segment was freed, aborting\n");
			put_device(child);
			pci_dev_put(pdev);
			return -EINVAL;
		}
	}
	pr_info("mhifix: fw_mem DDR freed; next firmware boot reallocates via QMI at requested sizes\n");
	pr_info("MIAIRDROP_MHIFIX_OK mode=freed segments=%u\n", seg_len);

	put_device(child);
	pci_dev_put(pdev);
	return -EAGAIN;
}
module_init(ishtar_mhifix_init);

MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("ishtar 5.15 MHI BHIe table and cnss2 fw_mem release before Wi-Fi firmware hot-swap");
