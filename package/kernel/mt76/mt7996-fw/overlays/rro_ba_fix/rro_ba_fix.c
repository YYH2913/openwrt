/* SPDX-License-Identifier: ISC */
/*
 * RRO BA-all teardown fix for MT7996 WM firmware (build 20260721).
 *
 * Replaces stock _whRroDeleteBaAll at both primary and secondary callsites to
 * match _whRroDeleteBa's WM_HAL_STATUS_PENDING hardware busy-poll loop:
 * - On PENDING: polls RRO BA busy status up to WM_RRO_DELETE_POLL_RETRIES;
 *   on timeout, stops immediately without marking the partition DEL.
 * - On other non-zero HAL errors: records failure, leaves that partition's
 *   status unchanged, and continues cleaning remaining partitions.
 */

#include "mt7996_wm_abi.h"

struct rro_ba_fix_stats {
	uint32_t magic;
	uint32_t calls;
	uint32_t sessions_deleted;
	uint32_t pending_ok_cnt;
	uint32_t timeout_cnt;
	uint32_t error_cnt;
};

FW_USED volatile struct rro_ba_fix_stats g_rro_ba_fix_stats = {
	.magic = 0x52524F32u, /* "RRO2" */
};

FW_USED uint32_t overlay_rro_delete_ba_all(uint16_t mld_id)
{
	uint32_t tbl_base = ((uint32_t)mld_id & 0x7fu) << 3;
	uint8_t upper_tag = (uint8_t)(((uint32_t)mld_id >> 3) & 0x70u);
	uint32_t ret = WLAN_STATUS_SUCCESS;

	g_rro_ba_fix_stats.calls++;

	for (uint8_t part_id = 0u; part_id < WM_RRO_MAX_PARTS; part_id++) {
		uint32_t slot = tbl_base + part_id;
		uint8_t entry = wm_rro_tid_tbl[slot];

		if ((entry & 0xf0u) != upper_tag)
			continue;

		uint8_t tid = entry & 0x0fu;
		uint32_t hal_st = wm_rro_disconnect_ba_hw(mld_id, part_id, tid);

		if (hal_st == WM_HAL_STATUS_PENDING) {
			uint8_t busy = 0u;
			bool done = false;

			for (uint32_t retry = 0u; retry < WM_RRO_DELETE_POLL_RETRIES; retry++) {
				wm_hal_get_field(WM_HAL_FIELD_RRO_BA_BUSY, &busy);
				if (busy == 0u) {
					done = true;
					break;
				}
				wm_udelay(WM_RRO_DELETE_POLL_US);
			}
			if (!done) {
				/* Final sample after the last delay interval so completion
				 * during the 6th millisecond does not false-timeout. */
				wm_hal_get_field(WM_HAL_FIELD_RRO_BA_BUSY, &busy);
				if (busy == 0u)
					done = true;
			}

			if (!done) {
				/* Hardware transaction may still be in flight: stop immediately
				 * without marking status DEL, matching _whRroDeleteBa timeout path. */
				g_rro_ba_fix_stats.timeout_cnt++;
				wm_log_set_level(6u, 1u);
				wm_log_printf(wm_rro_str_timeout,
					      (uint32_t)mld_id, (uint32_t)tid, tbl_base,
					      (uint32_t)part_id, hal_st);
				return WLAN_STATUS_FAILURE;
			}
			g_rro_ba_fix_stats.pending_ok_cnt++;
		} else if (hal_st != WLAN_STATUS_SUCCESS) {
			ret = WLAN_STATUS_FAILURE;
			g_rro_ba_fix_stats.error_cnt++;
			if (wm_rro_dbg_log_en != 0u) {
				wm_log_set_level(6u, 1u);
				wm_log_printf(wm_rro_str_disc_fail,
					      (uint32_t)mld_id, (uint32_t)tid, tbl_base,
					      (uint32_t)part_id);
			}
			continue;
		}

		g_rro_ba_fix_stats.sessions_deleted++;

		uint8_t st = wm_rro_status_tbl[slot];
		if ((uint8_t)(st - WM_RRO_STATUS_DEL) > 1u) {
			wm_rro_status_tbl[slot] = WM_RRO_STATUS_DEL;
			wm_rro_report_del_ba();
		}

		if (wm_rro_dbg_log_en != 0u) {
			wm_log_set_level(6u, 1u);
			wm_log_printf(wm_rro_str_set_del, wm_rro_str_del_ba_all,
				      (uint32_t)mld_id, (uint32_t)tid, tbl_base,
				      (uint32_t)part_id);
		}
	}

	return ret;
}
