/* SPDX-License-Identifier: ISC */
/*
 * MT7996 UNI MCU command TLV definitions aligned with upstream Linux mt76
 * (mt7996/mcu.h & mt76_connac_mcu.h) and verified against WM 20260721.
 */

#ifndef MT7996_UNI_CMD_H
#define MT7996_UNI_CMD_H

#include "mt7996_fw_types.h"

/* Common UNI command IDs (MCU_UNI_CMD_*) */
#define MCU_UNI_CMD_STA_REC_UPDATE   0x25u
#define MCU_UNI_CMD_RRO              0x57u

/* Common 4-byte little-endian UNI TLV header */
struct fw_tlv_hdr {
	uint16_t tag;
	uint16_t len;
} FW_PACKED;

/* UNI_CMD_RRO sub-command tags (aligned with mt7996/mcu.h) */
enum fw_uni_rro_tag {
	UNI_RRO_DEL_ENTRY            = 0x01,
	UNI_RRO_SET_PLATFORM_TYPE    = 0x02,
	UNI_RRO_GET_BA_SESSION_TABLE = 0x03,
	UNI_RRO_SET_BYPASS_MODE      = 0x04,
	UNI_RRO_SET_TXFREE_PATH      = 0x05,
	UNI_RRO_DEL_BA_SESSION       = 0x06,
	UNI_RRO_SET_FLUSH_TIMEOUT    = 0x07,
};

struct fw_rro_flush_timeout_tlv {
	struct fw_tlv_hdr hdr;
	uint16_t flush_one; /* WM enforces flush_one <= 0x8000 */
	uint16_t flush_all; /* WM enforces flush_all >= flush_one */
	uint8_t  rsv[4];
} FW_PACKED;

/* STA_REC TLV tags verified in WM 20260721 unified starec_tbl */
enum fw_sta_rec_tag {
	STA_REC_BASIC        = 0x00,
	STA_REC_RA           = 0x01,
	STA_REC_RA_UPDATE    = 0x03,
	STA_REC_BF           = 0x04,
	STA_REC_AMSDU        = 0x05,
	STA_REC_BA           = 0x06,
	STA_REC_STATE        = 0x07,
	STA_REC_HT           = 0x09,
	STA_REC_VHT          = 0x0a,
	STA_REC_WTBL_PS      = 0x0d,
	STA_REC_HE           = 0x0e,
	STA_REC_HW_AMSDU     = 0x0f,
	STA_REC_KEY_V2       = 0x11,
	STA_REC_MURU         = 0x12,
	STA_REC_BFEE         = 0x14,
	STA_REC_PHY          = 0x15,
	STA_REC_HE_6G        = 0x17,
	STA_REC_HE_V2        = 0x19,
	STA_REC_MLD          = 0x20,
	STA_REC_EHT_MLD      = 0x21,
	STA_REC_EHT          = 0x22,
	STA_REC_MLD_OFF      = 0x23,
	STA_REC_EML_OP       = 0x29,
	STA_REC_MANUAL_PAUSE = 0x46,
	STA_REC_EXT_96       = 0x60,
};

struct fw_starec_manual_pause_tlv {
	struct fw_tlv_hdr hdr;
	uint8_t  pause_mode; /* offset +4, read via lbu in wm_starec_manual_pause */
	uint8_t  rsv[3];
} FW_PACKED;

#endif /* MT7996_UNI_CMD_H */
