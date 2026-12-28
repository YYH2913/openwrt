/* SPDX-License-Identifier: ISC */
/*
 * Band-edge/PP DPD LUT restore fix for MT7996 WM firmware (build 20260721).
 *
 * Hooks the sole callsite (cs_band_edge_dpd_restore, 0xe00b6a10 in 0xe00b68e4)
 * to wm_dpd_lut_restore (0xe00c1718). Stock firmware has two defects on this path:
 * 1. It never sets the global calibration band index (WM_CAL_CTRL_CUR_BAND) to
 *    ch_cfg->band_idx before calling 0xe00c2b0c, so writes hit whichever band
 *    last ran channel-switch calibration (causing cross-band 5 GHz <-> 6 GHz
 *    DPD corruption).
 * 2. It returns right after 0xe00c2b0c (which points PA5/PA6 20/40/160/320 MHz
 *    at uncalibrated all-zero LUTs tbl 6/7 on XPA retail silicon) without
 *    calling wm_memdpd_lut_map (0xe00bdb50) to restore MemDPD tbl 5 mapping,
 *    unlike the normal channel-switch path (0xe00c100e).
 */

#include "mt7996_wm_abi.h"

extern void __orig_dpd_lut_restore(const struct wm_band_ch_cfg *ch_cfg);

struct dpd_restore_fix_stats {
	uint32_t magic;
	uint32_t calls;
	uint32_t band_mismatch_cnt;
	uint32_t memdpd_remap_cnt;
	uint32_t last_band;
	uint32_t last_prev_band;
};

FW_USED volatile struct dpd_restore_fix_stats g_dpd_restore_fix_stats = {
	.magic = 0x44504431u, /* "DPD1" */
};

FW_USED void overlay_dpd_lut_restore(const struct wm_band_ch_cfg *ch_cfg)
{
	if (ch_cfg == NULL)
		return;

	uint8_t band = ch_cfg->band_idx;
	if (band >= MT7996_MAX_BANDS) {
		__orig_dpd_lut_restore(ch_cfg);
		return;
	}

	uint32_t irq_flags = wm_irq_save();
	uint8_t saved_band = 0u;

	wm_cal_ctrl(WM_CAL_CTRL_CUR_BAND, WM_CAL_CTRL_GET, &saved_band, 0u);
	g_dpd_restore_fix_stats.calls++;
	g_dpd_restore_fix_stats.last_band = band;
	g_dpd_restore_fix_stats.last_prev_band = saved_band;
	if (saved_band != band) {
		g_dpd_restore_fix_stats.band_mismatch_cnt++;
		wm_cal_ctrl(WM_CAL_CTRL_CUR_BAND, WM_CAL_CTRL_SET, &band, 0u);
	}

	__orig_dpd_lut_restore(ch_cfg);
	wm_memdpd_lut_map(&wm_cal_ch_cfg_tbl[band]);
	g_dpd_restore_fix_stats.memdpd_remap_cnt++;

	if (saved_band != band)
		wm_cal_ctrl(WM_CAL_CTRL_CUR_BAND, WM_CAL_CTRL_SET, &saved_band, 0u);

	wm_irq_restore(irq_flags);
}
