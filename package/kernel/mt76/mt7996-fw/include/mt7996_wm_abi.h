/* SPDX-License-Identifier: ISC */
/*
 * MT7996 WM firmware ABI declarations for build 20260721 (RV32IMAC / ilp32).
 * All external function, pointer-slot, and RAM global symbols are resolved by
 * tools/rv32_linker.py from profiles/mt7996_20260721.json.
 */

#ifndef MT7996_WM_ABI_H
#define MT7996_WM_ABI_H

#include "mt7996_fw_types.h"
#include "mt7996_uni_cmd.h"

/* Verified WM 20260721 geometry & limits */
#define MT7996_MAX_WCID             1088u
#define MT7996_MAX_BANDS            3u
#define MT7996_MAX_BF_WCID          144u
#define MT7996_BF_MAX_PFMU_ID       48u
#define MT7996_STAREC_STRIDE        0xb0u
#define MT7996_STAREC_OMCTRL_OFF    0xa0u
#define MT7996_STAREC_OMCTRL_BIT    BIT(4)
#define MT7996_RRO_FLUSH_ONE_MAX    0x8000u

/* Connection & MURU capability constants */
#define WM_CONN_TYPE_INFRA_STA      33u

#define WM_MURU_CAP_VHT             4u
#define WM_MURU_CAP_HE              11u
#define WM_MURU_CAP_EHT             15u

#define WM_MURU_STA_FLAG_VALID      BIT(20)
#define WM_MURU_STA_FLAG_ADDED      BIT(21)

#define WM_MURU_MUM_CAP_VHT_DL      0x0001u
#define WM_MURU_MUM_CAP_HE_DL       0x0002u
#define WM_MURU_MUM_CAP_HE_UL       0x0008u
#define WM_MURU_MUM_CAP_EHT_DL      0x0020u
#define WM_MURU_MUM_CAP_EHT_UL      0x0080u

#define WM_MURU_MUM_MAX_USERS       8u
#define WM_MURU_MUM_SLOT_INVALID    0xffu
#define WM_MURU_MUM_FSM_GROUP       1u
#define WM_MURU_MUM_TIMER_MS        0x00000f9cu

/* Beamforming constants */
#define WM_BF_SND_FORCE_MU          0x10u
#define WM_BF_NDP_RATE_MU_OVERRIDE  9u
#define WM_BF_BW_160MHZ             3u
#define WM_CW_320MHZ                6u

/* RRO constants */
#define WM_HAL_STATUS_PENDING       4u
#define WM_HAL_FIELD_RRO_BA_BUSY    0x007f0020u
#define WM_RRO_MAX_PARTS            8u
#define WM_RRO_DELETE_POLL_RETRIES  6u
#define WM_RRO_DELETE_POLL_US       1000u
#define WM_RRO_STATUS_DEL           2u
#define WM_RRO_STATUS_FREE          3u

/* Preamble puncturing constants */
#define WM_PP_CTRL_DISABLE          0u
#define WM_PP_CTRL_FORCE_BITMAP     2u

/* Calibration & DPD constants */
#define WM_CAL_CTRL_CUR_BAND        25u
#define WM_CAL_CTRL_GET             0u
#define WM_CAL_CTRL_SET             1u

struct wm_band_ch_cfg {
	uint8_t pad0[21]; /* 0x00..0x14 */
	uint8_t band_idx; /* 0x15 */
	uint8_t pad1[10]; /* 0x16..0x1f */
};
FW_STATIC_ASSERT(sizeof(struct wm_band_ch_cfg) == 32,
		 "wm_band_ch_cfg size mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_band_ch_cfg, band_idx) == 0x15,
		 "wm_band_ch_cfg.band_idx offset mismatch");

struct wm_cal_ch_cfg {
	uint8_t pad0[4];  /* 0x00..0x03 */
	uint8_t bw;       /* 0x04 */
	uint8_t pad1[1];  /* 0x05 */
	uint8_t is_xpa;   /* 0x06 */
	uint8_t pad2[29]; /* 0x07..0x23 */
};
FW_STATIC_ASSERT(sizeof(struct wm_cal_ch_cfg) == 36,
		 "wm_cal_ch_cfg size mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_cal_ch_cfg, bw) == 0x04,
		 "wm_cal_ch_cfg.bw offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_cal_ch_cfg, is_xpa) == 0x06,
		 "wm_cal_ch_cfg.is_xpa offset mismatch");

/*
 * Verified WM 20260721 RAM structures.
 */
struct wm_bss_info {
	uint8_t pad0[56];
	uint8_t band_idx;
};
FW_STATIC_ASSERT(offsetof(struct wm_bss_info, band_idx) == 56,
		 "wm_bss_info.band_idx offset mismatch");

struct wm_starec {
	uint16_t            wlan_idx;        /* 0x00 */
	uint8_t             pad0[10];        /* 0x02 */
	struct wm_bss_info *bss_info;        /* 0x0c */
	uint32_t            connection_type; /* 0x10 */
	uint8_t             valid;           /* 0x14 */
	uint8_t             pad1[1];         /* 0x15 */
	uint16_t            wcid;            /* 0x16 */
	uint8_t             pad2[152];       /* 0x18..0xaf */
};
FW_STATIC_ASSERT(sizeof(struct wm_starec) == MT7996_STAREC_STRIDE,
		 "wm_starec size mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_starec, bss_info) == 0x0c,
		 "wm_starec.bss_info offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_starec, connection_type) == 0x10,
		 "wm_starec.connection_type offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_starec, valid) == 0x14,
		 "wm_starec.valid offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_starec, wcid) == 0x16,
		 "wm_starec.wcid offset mismatch");

struct wm_starec_bf {
	uint16_t pfmu_id;  /* 0x00 */
	uint8_t  fg_su_mu; /* 0x02 */
	uint8_t  pad0[3];  /* 0x03 */
	uint8_t  ndp_rate; /* 0x06 */
	uint8_t  pad1[37]; /* 0x07..0x2b */
};
FW_STATIC_ASSERT(sizeof(struct wm_starec_bf) == 44,
		 "wm_starec_bf size mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_starec_bf, fg_su_mu) == 0x02,
		 "wm_starec_bf.fg_su_mu offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_starec_bf, ndp_rate) == 0x06,
		 "wm_starec_bf.ndp_rate offset mismatch");

struct wm_starec_bf_payload {
	uint8_t pad0[9];  /* 0x00 */
	uint8_t nc;       /* 0x09 */
	uint8_t nr;       /* 0x0a */
	uint8_t bw;       /* 0x0b */
	uint8_t pad1[18]; /* 0x0c */
	uint8_t nr_gt80;  /* 0x1e */
	uint8_t nc_gt80;  /* 0x1f */
	uint8_t pad2[12]; /* 0x20..0x2b */
};
FW_STATIC_ASSERT(sizeof(struct wm_starec_bf_payload) == 44,
		 "wm_starec_bf_payload size mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_starec_bf_payload, nc) == 0x09,
		 "wm_starec_bf_payload.nc offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_starec_bf_payload, nr) == 0x0a,
		 "wm_starec_bf_payload.nr offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_starec_bf_payload, bw) == 0x0b,
		 "wm_starec_bf_payload.bw offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_starec_bf_payload, nr_gt80) == 0x1e,
		 "wm_starec_bf_payload.nr_gt80 offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_starec_bf_payload, nc_gt80) == 0x1f,
		 "wm_starec_bf_payload.nc_gt80 offset mismatch");

struct wm_muru_sta_mu_cap {
	uint8_t pad0[2]; /* 0x00 */
	uint8_t dl_mu;   /* 0x02 */
	uint8_t ul_mu;   /* 0x03 */
};
FW_STATIC_ASSERT(offsetof(struct wm_muru_sta_mu_cap, dl_mu) == 0x02,
		 "wm_muru_sta_mu_cap.dl_mu offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_muru_sta_mu_cap, ul_mu) == 0x03,
		 "wm_muru_sta_mu_cap.ul_mu offset mismatch");

struct wm_muru_sta {
	uint8_t  pad0[8];    /* 0x00 */
	uint16_t wlan_idx;   /* 0x08 */
	uint16_t sta_idx;    /* 0x0a */
	uint8_t  pad1[20];   /* 0x0c */
	uint32_t flags_mode; /* 0x20: [28:24]=cap_mode, [21]=added, [20]=valid, [18:16]=band */
	uint8_t  pad2[128];  /* 0x24 */
	uint16_t mum_cap;    /* 0xa4 */
	uint8_t  pad3[2];    /* 0xa6 */
};
FW_STATIC_ASSERT(offsetof(struct wm_muru_sta, wlan_idx) == 8,
		 "wm_muru_sta.wlan_idx offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_muru_sta, sta_idx) == 10,
		 "wm_muru_sta.sta_idx offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_muru_sta, flags_mode) == 32,
		 "wm_muru_sta.flags_mode offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_muru_sta, mum_cap) == 164,
		 "wm_muru_sta.mum_cap offset mismatch");

struct wm_muru_band_cnts {
	uint8_t  pad0[32];       /* 0x00 */
	uint16_t legacy_sta_cnt; /* 0x20 (db + 0x0e82) */
	uint16_t ht_sta_cnt;     /* 0x22 (db + 0x0e84) */
	uint16_t vht_sta_cnt;    /* 0x24 (db + 0x0e86) */
	uint16_t vht_mu_cnt;     /* 0x26 (db + 0x0e88) */
	uint16_t he_sta_cnt;     /* 0x28 (db + 0x0e8a) */
	uint16_t dl_mu_cnt;      /* 0x2a (db + 0x0e8c) */
	uint16_t ul_mu_cnt;      /* 0x2c (db + 0x0e8e) */
	uint8_t  pad1[4];        /* 0x2e */
	uint16_t total_sta_cnt;  /* 0x32 (db + 0x0e94) */
	uint8_t  pad2[18];       /* 0x34..0x45 */
} FW_PACKED FW_ALIGNED(2);
FW_STATIC_ASSERT(sizeof(struct wm_muru_band_cnts) == 70,
		 "wm_muru_band_cnts size mismatch");

struct wm_muru_db {
	uint8_t                   pad0[0x0e62];
	struct wm_muru_band_cnts  band_cnts[MT7996_MAX_BANDS];
	struct wm_muru_sta       *muru_sta[MT7996_MAX_WCID];
};
FW_STATIC_ASSERT(offsetof(struct wm_muru_db, band_cnts) == 0x0e62,
		 "wm_muru_db.band_cnts offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_muru_db, band_cnts[0].he_sta_cnt) == 0x0e8a,
		 "wm_muru_db.band_cnts[0].he_sta_cnt offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_muru_db, band_cnts[0].dl_mu_cnt) == 0x0e8c,
		 "wm_muru_db.band_cnts[0].dl_mu_cnt offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_muru_db, band_cnts[0].ul_mu_cnt) == 0x0e8e,
		 "wm_muru_db.band_cnts[0].ul_mu_cnt offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_muru_db, muru_sta) == 0x0f34,
		 "wm_muru_db.muru_sta offset mismatch");

struct wm_muru_ofdma_ctrl {
	uint8_t          pad0[46];         /* 0x00 */
	volatile uint8_t he_ofdma_sta_cnt; /* 0x2e */
};
FW_STATIC_ASSERT(offsetof(struct wm_muru_ofdma_ctrl, he_ofdma_sta_cnt) == 0x2e,
		 "wm_muru_ofdma_ctrl.he_ofdma_sta_cnt offset mismatch");

struct wm_muru_mum_ctrl {
	uint8_t           pad0[12];                                               /* 0x000 */
	volatile uint8_t  user_cnt;                                               /* 0x00c */
	uint8_t           pad1[1];                                                /* 0x00d */
	volatile uint16_t tmp_cap_bitmap;                                         /* 0x00e */
	uint8_t           pad2[756];                                              /* 0x010 */
	volatile uint32_t user_bitmap;                                            /* 0x304 */
	uint8_t           pad3[1016];                                             /* 0x308 */
	volatile uint16_t user_wcid_tbl[WM_MURU_MUM_MAX_USERS];                   /* 0x700 */
	volatile uint8_t  wcid_to_slot[MT7996_MAX_WCID];                          /* 0x710 */
	volatile uint16_t user_group_cnt[WM_MURU_MUM_MAX_USERS][MT7996_MAX_BANDS]; /* 0xb50 */
};
FW_STATIC_ASSERT(offsetof(struct wm_muru_mum_ctrl, user_cnt) == 0x00c,
		 "wm_muru_mum_ctrl.user_cnt offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_muru_mum_ctrl, tmp_cap_bitmap) == 0x00e,
		 "wm_muru_mum_ctrl.tmp_cap_bitmap offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_muru_mum_ctrl, user_bitmap) == 0x304,
		 "wm_muru_mum_ctrl.user_bitmap offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_muru_mum_ctrl, user_wcid_tbl) == 0x700,
		 "wm_muru_mum_ctrl.user_wcid_tbl offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_muru_mum_ctrl, wcid_to_slot) == 0x710,
		 "wm_muru_mum_ctrl.wcid_to_slot offset mismatch");
FW_STATIC_ASSERT(offsetof(struct wm_muru_mum_ctrl, user_group_cnt) == 0xb50,
		 "wm_muru_mum_ctrl.user_group_cnt offset mismatch");

/*
 * Masked silicon ROM & HAL jump-table pointer slots (resolved from profile).
 * Each symbol address holds a 32-bit function pointer populated at boot.
 */
typedef void     (wm_rom_udelay_fn)(uint32_t usec);
typedef uint32_t (wm_rom_get_tick_fn)(void);
typedef void    *(wm_rom_memset_fn)(void *dst, int val, size_t n);
typedef void     (wm_rom_irq_save_fn)(uint32_t *out_flags);
typedef void     (wm_rom_irq_restore_fn)(uint32_t flags);
typedef uint32_t (wm_rom_rro_disconnect_ba_fn)(uint16_t mld_id, uint8_t part_id, uint8_t tid);
typedef void     (wm_hal_get_field_fn)(uint32_t field_id, uint8_t *out_val);

extern wm_rom_udelay_fn            * const wm_rom_udelay_ptr;
extern wm_rom_get_tick_fn          * const wm_rom_get_tick_ptr;
extern wm_rom_memset_fn            * const wm_rom_memset_ptr;
extern wm_rom_irq_save_fn          * const wm_rom_irq_save_ptr;
extern wm_rom_irq_restore_fn       * const wm_rom_irq_restore_ptr;
extern wm_rom_rro_disconnect_ba_fn * const wm_rom_rro_disconnect_ba_ptr;
extern wm_hal_get_field_fn         * const wm_hal_get_field_ptr;

static inline void wm_udelay(uint32_t usec)
{
	wm_rom_udelay_ptr(usec);
}

static inline uint32_t wm_get_tick(void)
{
	return wm_rom_get_tick_ptr();
}

static inline void *wm_memset(void *dst, int val, size_t n)
{
	return wm_rom_memset_ptr(dst, val, n);
}

static inline uint32_t wm_irq_save(void)
{
	uint32_t flags = 0;

	wm_rom_irq_save_ptr(&flags);
	return flags;
}

static inline void wm_irq_restore(uint32_t flags)
{
	wm_rom_irq_restore_ptr(flags);
}

static inline uint32_t wm_rro_disconnect_ba_hw(uint16_t mld_id, uint8_t part_id, uint8_t tid)
{
	return wm_rom_rro_disconnect_ba_ptr(mld_id, part_id, tid);
}

static inline void wm_hal_get_field(uint32_t field_id, uint8_t *out_val)
{
	wm_hal_get_field_ptr(field_id, out_val);
}

/*
 * Verified WM RAM functions & globals (resolved from profile symbols).
 */

/* Core */
extern void              wm_log_set_level(uint32_t module_id, uint32_t level);
extern void              wm_log_printf(const char *fmt, ...);
extern struct wm_starec *wm_get_starec_raw(uint32_t wcid);
extern struct wm_starec *wm_get_starec(uint32_t wcid);
extern uint32_t          wm_get_band_cap(uint32_t cap_id, uint32_t band_idx);
extern uint32_t          wm_get_sta_nss(const struct wm_starec *starec, uint8_t *out_nss);
extern uint32_t          wm_start_timer(void *timer, uint32_t flag, const void *cb, uint32_t timeout_ms);
extern void              wm_dbg_log_code(uint32_t code, uint32_t val);

/* BF */
extern struct wm_starec_bf *wm_get_starec_bf(uint32_t wcid);
extern void                 wm_bf_set_su_mu(uint32_t wcid, uint32_t fg_su_mu);
extern uint32_t             wm_bf_set_ndp_rate(uint32_t wcid, uint32_t ndp_rate);
extern uint32_t             wm_bf_adjust_bw_gt80_nr_nc(const struct wm_starec *starec,
						       struct wm_starec_bf_payload *payload);
extern volatile uint8_t     wm_bf_snd_flags;

/* MURU */
extern uint8_t                   *wm_muru_get_bss_mu_cap(uint32_t wcid);
extern struct wm_muru_sta_mu_cap *wm_muru_get_sta_mu_cap(uint32_t wcid, uint32_t bss_idx);
extern uint32_t                   wm_muru_get_band_by_wcid(uint32_t wcid, uint8_t *out_band);
extern void                       wm_muru_mum_add_user(uint32_t wcid, uint32_t bss_idx, uint32_t band_idx);
extern uint32_t                   wm_muru_mum_add_user_to_pool(uint32_t wcid, uint32_t band_idx,
							       struct wm_muru_mum_ctrl *ctrl);
extern void                       wm_muru_mum_fsm(uint32_t wcid, uint32_t event);
extern void                       wm_muru_mum_degroup(uint32_t wcid);
extern uint32_t                   wm_muru_del_sta_rec(uint32_t wcid, uint32_t fg_force);

extern struct wm_muru_db         *wm_muru_db_ptr;
extern struct wm_muru_ofdma_ctrl *wm_muru_ofdma_ctrl_ptr;
extern uint8_t                   *wm_muru_mum_timer_ctx_ptr;
extern const char                 wm_muru_mum_timer_cb[];
extern struct wm_muru_mum_ctrl    wm_muru_mum_ctrl;

static inline struct wm_muru_sta *wm_get_muru_sta(uint32_t wcid)
{
	if (wcid >= MT7996_MAX_WCID || wm_muru_db_ptr == NULL)
		return NULL;
	return wm_muru_db_ptr->muru_sta[wcid];
}

/* RRO */
extern uint32_t         wm_rro_del_entry_core(uint16_t mld_id, uint8_t tid);
extern uint32_t         wm_rro_delete_ba_all(uint16_t mld_id);
extern uint32_t         wm_rro_del_ba_session(uint16_t ba_idx);
extern uint32_t         wm_rro_set_flush_timeout(uint16_t flush_one, uint16_t flush_all);
extern uint32_t         wm_rro_set_platform_type(uint32_t type);
extern uint32_t         wm_rro_set_bypass_mode(uint32_t bypass_mode, uint32_t mode_flag);
extern uint32_t         wm_rro_set_txfree_path(uint32_t path);
extern void             wm_rro_report_del_ba(void);

extern volatile uint8_t wm_rro_tid_tbl[];
extern volatile uint8_t wm_rro_status_tbl[];
extern volatile uint8_t wm_rro_dbg_log_en;
extern const char       wm_rro_str_disc_fail[];
extern const char       wm_rro_str_timeout[];
extern const char       wm_rro_str_set_del[];
extern const char       wm_rro_str_del_ba_all[];

/* PP */
extern uint32_t wm_pp_set_en_ctrl(uint32_t band_idx, uint32_t is_cmd,
				  uint32_t ctrl_mode, uint32_t pp_bitmap);

/* Calibration & DPD */
extern uint32_t wm_cal_ctrl(uint32_t cmd, uint32_t is_set, void *arg, uint32_t flags);
extern void     wm_dpd_lut_restore(const struct wm_band_ch_cfg *ch_cfg);
extern void     wm_memdpd_lut_map(const struct wm_cal_ch_cfg *cal_cfg);
extern const struct wm_cal_ch_cfg wm_cal_ch_cfg_tbl[MT7996_MAX_BANDS];

/* STA_REC C-table handler ABI (starec_tbl) */
typedef uint32_t (*wm_starec_handler_t)(
	uint32_t wcid,
	uint32_t bss_idx,
	const void *tlv,
	uint32_t fg_is_remove
);

extern struct wm_starec wm_starec_array_base[MT7996_MAX_WCID];

extern uint32_t wm_starec_update_ra(
	uint32_t wcid,
	uint32_t bss_idx,
	const void *tlv,
	uint32_t fg_is_remove
);

extern uint32_t wm_starec_update_bf(
	uint32_t wcid,
	uint32_t bss_idx,
	const void *tlv,
	uint32_t fg_is_remove
);

extern uint32_t wm_starec_update_muru(
	uint32_t wcid,
	uint32_t bss_idx,
	const void *tlv,
	uint32_t fg_is_remove
);

extern uint32_t wm_starec_update_state(
	uint32_t wcid,
	uint32_t bss_idx,
	const void *tlv,
	uint32_t fg_is_remove
);

extern uint32_t wm_starec_manual_pause(
	uint32_t wcid,
	uint32_t bss_idx,
	const struct fw_starec_manual_pause_tlv *tlv,
	uint32_t fg_is_remove
);

extern uint32_t wm_starec_ignore_omctrl(
	uint32_t wcid,
	uint32_t bss_idx,
	const void *tlv,
	uint32_t fg_is_remove
);

static inline volatile uint8_t *wm_starec_entry(uint32_t wcid)
{
	return (volatile uint8_t *)&wm_starec_array_base[wcid];
}

#endif /* MT7996_WM_ABI_H */
