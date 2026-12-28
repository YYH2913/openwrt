/* SPDX-License-Identifier: ISC */
/*
 * Freestanding primitive types, compiler attributes, and status codes
 * for MT7996 RV32IMAC (ilp32) firmware overlays.
 */

#ifndef MT7996_FW_TYPES_H
#define MT7996_FW_TYPES_H

typedef __INT8_TYPE__   int8_t;
typedef __UINT8_TYPE__  uint8_t;
typedef __INT16_TYPE__  int16_t;
typedef __UINT16_TYPE__ uint16_t;
typedef __INT32_TYPE__  int32_t;
typedef __UINT32_TYPE__ uint32_t;
typedef __UINTPTR_TYPE__ uintptr_t;
typedef __SIZE_TYPE__   size_t;
typedef _Bool           bool;

#define true  1
#define false 0
#define NULL  ((void *)0)

#ifndef offsetof
#define offsetof(type, member) __builtin_offsetof(type, member)
#endif

#define FW_STATIC_ASSERT(cond, msg) _Static_assert(cond, msg)

#define FW_PACKED       __attribute__((packed))
#define FW_ALIGNED(n)   __attribute__((aligned(n)))
#define FW_USED         __attribute__((used))
#define FW_NOINLINE     __attribute__((noinline))
#define FW_SECTION(s)   __attribute__((section(s)))

#define BIT(n)          (1u << (n))
#define ARRAY_SIZE(a)   (sizeof(a) / sizeof((a)[0]))

/* Standard Connac3 WM command status codes (empirically verified in 20260721). */
#define WLAN_STATUS_SUCCESS        0x00000000u
#define WLAN_STATUS_INVALID_PARAM  0x00010003u
#define WLAN_STATUS_FAILURE        0xc0000001u

#endif /* MT7996_FW_TYPES_H */
