/* SPDX-License-Identifier: ISC */
/*
 * MT7996 WA (Wi-Fi Offload / Data-path Accelerator) RV32IMAC (ilp32) firmware ABI for build 20260721.
 */

#ifndef MT7996_WA_ABI_H
#define MT7996_WA_ABI_H

#include "mt7996_fw_types.h"

/* Verified WA 20260721 GP base and memory geometry */
#define MT7996_WA_ENTRY_ADDR      0x10000000u
#define MT7996_WA_GP_BASE         0x10216800u
#define MT7996_WA_BSS_START       0x102050fcu
#define MT7996_WA_BSS_END         0x1025623cu

/* Verified WA RAM functions (resolved from profile symbols) */
extern void *wa_memset(void *dst, int val, size_t n);
extern void  wa_init(void);
extern void  wa_main(void);

#endif /* MT7996_WA_ABI_H */
