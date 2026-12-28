/* SPDX-License-Identifier: ISC */
/*
 * Beamforming & MU-MIMO / OFDMA fixes for MT7996 WM firmware (build 20260721).
 *
 * 1. overlay_muru_mum_add_user:
 *    Fixes openwrt/mt76#1220 by handling EHT STAs (WM_MURU_CAP_EHT) without
 *    falling through into stock HE/VHT DL MU-MIMO enrollment.
 * 2. overlay_muru_mum_degroup:
 *    Clears sticky StaRecBf.fgSU_MU and MU-override ndp_rate when a STA or any
 *    remaining pool peer has no active MU-MIMO groups left (unless force-MU is
 *    active).
 * 3. overlay_muru_del_sta_rec:
 *    Decrements per-band he_sta_cnt and global he_ofdma_sta_cnt when deleting
 *    an EHT infrastructure STA, preventing permanent DL OFDMA starvation after
 *    64 EHT disconnects.
 */

#include "mt7996_wm_abi.h"

extern void __orig_muru_mum_add_user(uint32_t wcid, uint32_t bss_idx, uint32_t band);
extern void __orig_muru_mum_degroup(uint32_t wcid);

struct bf_muru_stats {
	uint32_t magic;
	uint32_t eht_add_isolated_cnt;
	uint32_t degroup_su_reset_cnt;
	uint32_t degroup_ndp_reset_cnt;
	uint32_t eht_del_counter_fix_cnt;
};

FW_USED volatile struct bf_muru_stats g_bf_muru_stats = {
	.magic = 0x42464D31u, /* "BFM1" */
};

static void bf_reset_su_mu_if_needed(uint32_t target, int32_t slot, uint8_t band)
{
	/* Re-verify membership right before HW update so a concurrent regroup
	 * or WCID reuse cannot have its new MU state cleared. */
	if (slot < 0) {
		if (wm_muru_mum_ctrl.wcid_to_slot[target] != WM_MURU_MUM_SLOT_INVALID)
			return;
	} else {
		uint32_t u = (uint32_t)slot;
		if ((wm_muru_mum_ctrl.user_bitmap & BIT(u)) == 0u ||
		    wm_muru_mum_ctrl.user_wcid_tbl[u] != (uint16_t)target ||
		    band >= MT7996_MAX_BANDS ||
		    wm_muru_mum_ctrl.user_group_cnt[u][band] != 0u)
			return;
	}

	const struct wm_starec *sr = wm_get_starec(target);
	if (sr == NULL || sr->valid == 0u || sr->bss_info == NULL)
		return;

	struct wm_starec_bf *bf = wm_get_starec_bf(target);
	if (bf == NULL || bf->pfmu_id >= MT7996_BF_MAX_PFMU_ID)
		return;

	if (bf->fg_su_mu != 0u) {
		wm_bf_set_su_mu(target, 0u);
		g_bf_muru_stats.degroup_su_reset_cnt++;
	}

	if (bf->ndp_rate == WM_BF_NDP_RATE_MU_OVERRIDE) {
		wm_bf_set_ndp_rate(target, 0u);
		g_bf_muru_stats.degroup_ndp_reset_cnt++;
	}
}

FW_USED void overlay_muru_mum_add_user(uint32_t wcid, uint32_t bss_idx, uint32_t band)
{
	struct wm_muru_sta *ms = wm_get_muru_sta(wcid);
	if (ms == NULL ||
	    (ms->flags_mode & WM_MURU_STA_FLAG_VALID) == 0u ||
	    ((ms->flags_mode >> 24) & 0x1fu) != WM_MURU_CAP_EHT) {
		__orig_muru_mum_add_user(wcid, bss_idx, band);
		return;
	}

	/* Clear any stale HE/VHT MU capability bits up front so even an early
	 * return on reassociation cannot leave an EHT STA eligible for HE MU. */
	ms->mum_cap &= (uint16_t)~(WM_MURU_MUM_CAP_VHT_DL |
				   WM_MURU_MUM_CAP_HE_DL |
				   WM_MURU_MUM_CAP_HE_UL);

	if (band >= MT7996_MAX_BANDS)
		return;

	const void *bss_cap = wm_muru_get_bss_mu_cap(wcid);
	const struct wm_muru_sta_mu_cap *sta_cap = wm_muru_get_sta_mu_cap(wcid, bss_idx);
	if (sta_cap == NULL || bss_cap == NULL)
		return;

	uint32_t max_ant = wm_get_band_cap(4u, band) & 0xffu;
	if (max_ant > 3u)
		max_ant = 4u;

	const struct wm_starec *sr = wm_get_starec(wcid);
	if (sr == NULL)
		return;

	uint8_t nss = 0u;
	if (wm_get_sta_nss(sr, &nss) == 0u)
		return;
	nss = (uint8_t)(nss + 1u);
	if ((uint32_t)nss >= max_ant)
		return;

	wm_muru_mum_ctrl.tmp_cap_bitmap = 0u;

	uint16_t cap_bits = 0u;
	bool has_dl = (sta_cap->dl_mu != 0u);
	bool has_ul = (sta_cap->ul_mu != 0u);

	if (has_dl)
		cap_bits |= WM_MURU_MUM_CAP_EHT_DL;
	if (has_ul)
		cap_bits |= WM_MURU_MUM_CAP_EHT_UL;

	wm_muru_mum_ctrl.tmp_cap_bitmap = cap_bits;

	if (band < MT7996_MAX_BANDS && wm_muru_db_ptr != NULL) {
		if (has_dl)
			wm_muru_db_ptr->band_cnts[band].dl_mu_cnt++;
		if (has_ul)
			wm_muru_db_ptr->band_cnts[band].ul_mu_cnt++;
	}

	/* Store isolated EHT-only bits so reassociation clears stale HE/VHT bits. */
	ms->mum_cap = cap_bits;
	g_bf_muru_stats.eht_add_isolated_cnt++;

	if (has_dl || has_ul) {
		if (wm_muru_mum_add_user_to_pool(wcid, band, &wm_muru_mum_ctrl) ==
		    WLAN_STATUS_SUCCESS) {
			if (wm_muru_mum_ctrl.user_cnt <= 7u) {
				wm_muru_mum_fsm(wcid, WM_MURU_MUM_FSM_GROUP);
			} else if (wm_muru_mum_timer_ctx_ptr != NULL) {
				wm_start_timer(wm_muru_mum_timer_ctx_ptr + 140u,
					       1u,
					       &wm_muru_mum_timer_cb,
					       WM_MURU_MUM_TIMER_MS);
			}
		}
	}
}

FW_USED void overlay_muru_mum_degroup(uint32_t wcid)
{
	__orig_muru_mum_degroup(wcid);

	if ((wm_bf_snd_flags & WM_BF_SND_FORCE_MU) != 0u)
		return;

	struct degroup_cand {
		uint16_t wcid;
		int8_t   slot;
		uint8_t  band;
	} cands[WM_MURU_MUM_MAX_USERS + 1u];
	uint32_t n_reset = 0u;

	uint32_t irq_flags = wm_irq_save();

	if (wcid < MT7996_MAX_BF_WCID &&
	    wm_muru_mum_ctrl.wcid_to_slot[wcid] == WM_MURU_MUM_SLOT_INVALID) {
		cands[n_reset].wcid = (uint16_t)wcid;
		cands[n_reset].slot = -1;
		cands[n_reset].band = 0xffu;
		n_reset++;
	}

	uint32_t bm = wm_muru_mum_ctrl.user_bitmap;
	for (uint32_t u = 0u; u < WM_MURU_MUM_MAX_USERS; u++) {
		if ((bm & BIT(u)) == 0u)
			continue;

		uint16_t peer_wcid = wm_muru_mum_ctrl.user_wcid_tbl[u];
		if (peer_wcid >= MT7996_MAX_BF_WCID || (uint32_t)peer_wcid == wcid)
			continue;

		uint8_t band = 0xffu;
		if (wm_muru_get_band_by_wcid(peer_wcid, &band) != WLAN_STATUS_SUCCESS ||
		    band >= MT7996_MAX_BANDS)
			continue;

		if (wm_muru_mum_ctrl.user_group_cnt[u][band] == 0u) {
			cands[n_reset].wcid = peer_wcid;
			cands[n_reset].slot = (int8_t)u;
			cands[n_reset].band = band;
			n_reset++;
		}
	}

	wm_irq_restore(irq_flags);

	for (uint32_t i = 0u; i < n_reset; i++)
		bf_reset_su_mu_if_needed(cands[i].wcid, cands[i].slot, cands[i].band);
}

FW_USED uint32_t overlay_muru_del_sta_rec(uint32_t wcid, uint32_t flag)
{
	bool should_dec = false;
	uint8_t band = 0xffu;

	/* Snapshot state before stock muruDelStaRec clears flags_mode and cap_mode. */
	if (wcid < MT7996_MAX_WCID) {
		const struct wm_starec *sr = wm_get_starec_raw(wcid);
		const struct wm_muru_sta *ms = wm_get_muru_sta(wcid);

		if (sr != NULL && ms != NULL) {
			uint32_t fm = ms->flags_mode;
			uint32_t cap_mode = (fm >> 24) & 0x1fu;

			if ((fm & WM_MURU_STA_FLAG_ADDED) != 0u &&
			    cap_mode == WM_MURU_CAP_EHT &&
			    sr->connection_type == WM_CONN_TYPE_INFRA_STA) {
				should_dec = true;
				/* Prefer stock muruDelStaRec (0xe0136206) lookup on ms->wlan_idx,
				 * falling back to snapshotted flags_mode[18:16] if teardown cleared
				 * the BSS link before deletion. */
				if (wm_muru_get_band_by_wcid(ms->wlan_idx, &band) !=
				    WLAN_STATUS_SUCCESS ||
				    band >= MT7996_MAX_BANDS) {
					band = (uint8_t)((fm >> 16) & 0x7u);
				}
			}
		}
	}

	/* Both hooked callsites target stock wm_muru_del_sta_rec directly. */
	uint32_t ret = wm_muru_del_sta_rec(wcid, flag);
	if (ret == WLAN_STATUS_SUCCESS && should_dec) {
		struct wm_muru_db *db = wm_muru_db_ptr;
		if (db != NULL && band < MT7996_MAX_BANDS &&
		    db->band_cnts[band].he_sta_cnt > 0u)
			db->band_cnts[band].he_sta_cnt--;

		struct wm_muru_ofdma_ctrl *ofdma = wm_muru_ofdma_ctrl_ptr;
		if (ofdma != NULL && ofdma->he_ofdma_sta_cnt > 0u)
			ofdma->he_ofdma_sta_cnt--;

		g_bf_muru_stats.eht_del_counter_fix_cnt++;
	}

	return ret;
}
