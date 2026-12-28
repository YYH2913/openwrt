/* SPDX-License-Identifier: ISC */
/*
 * Preamble Puncturing (PP) enable-control guard for MT7996 WM firmware
 * (build 20260721).
 *
 * Hooks the UNI_CMD_PP_EN_CTRL callsite to wm_pp_set_en_ctrl. Clamps
 * WM_PP_CTRL_FORCE_BITMAP with an empty (zero) puncture bitmap to
 * WM_PP_CTRL_DISABLE before forwarding to stock firmware.
 */

#include "mt7996_wm_abi.h"

extern uint32_t __orig_pp_set_en_ctrl(
	uint32_t band,
	uint32_t src,
	uint32_t pp_ctrl,
	uint32_t bitmap
);

struct pp_ctrl_guard_stats {
	uint32_t magic;
	uint32_t calls;
	uint32_t clamped_cnt;
	uint32_t last_band;
	uint32_t last_ctrl;
	uint32_t last_bitmap;
};

FW_USED volatile struct pp_ctrl_guard_stats g_pp_ctrl_guard_stats = {
	.magic = 0x50504331u, /* "PPC1" */
};

FW_USED uint32_t overlay_pp_set_en_ctrl(
	uint32_t band,
	uint32_t src,
	uint32_t pp_ctrl,
	uint32_t bitmap)
{
	g_pp_ctrl_guard_stats.calls++;
	g_pp_ctrl_guard_stats.last_band = band;
	g_pp_ctrl_guard_stats.last_ctrl = pp_ctrl;
	g_pp_ctrl_guard_stats.last_bitmap = bitmap;

	if (pp_ctrl == WM_PP_CTRL_FORCE_BITMAP && bitmap == 0u) {
		pp_ctrl = WM_PP_CTRL_DISABLE;
		g_pp_ctrl_guard_stats.clamped_cnt++;
	}

	return __orig_pp_set_en_ctrl(band, src, pp_ctrl, bitmap);
}
