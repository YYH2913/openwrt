# MT7996 Firmware Binary Adaptation & C-Overlay Framework

Modular binary adaptation and freestanding RV32IMAC (`ilp32`, matching AndesCore N45) C-overlay build framework for MediaTek MT7996 (`mt7996_wm.bin` / `mt7996_wa.bin`, build `20260721`), integrated directly into OpenWrt `package/kernel/mt76` and verified on Gemtek XR1710G (`airoha/an7581` + `MT7996`) hardware.

## Architecture

```text
mt7996-fw/
├── profiles/
│   └── mt7996_20260721.json   # Verified SHA-256, arenas, protected BSS/copy ranges, dispatch tables, symbols
├── tools/
│   ├── container.py           # Connac3 RAM & ROM-patch unpack/repack (AES-128-CBC, exact PDA MISR 0x10921111, CRC32)
│   ├── andes_v5.py            # Complete RV32IMAC + AndesCore V5 (0x5b, 0x0b/0x2b GP-rel, 0x9xxx push/popret) decoder/encoder
│   ├── rv32_linker.py         # Freestanding `clang --target=riscv32 -march=rv32imac -mabi=ilp32` driver + pure-Python ELF32-RISCV static linker
│   ├── patcher.py             # Declarative patch engine (table_hook, callsite_hook, func_hook, data_patch) + safety guards
│   └── mt7996_fw.py           # Unified CLI (info, unpack, repack, disasm, verify-isa, parity-check, build)
├── include/                   # Freestanding RV32IMAC C headers aligned with mt76 & verified WM/WA 20260721 ABIs
│   ├── mt7996_fw_types.h
│   ├── mt7996_uni_cmd.h
│   ├── mt7996_wm_abi.h
│   └── mt7996_wa_abi.h
├── overlays/                  # Production zero-raw-hex C overlays
│   ├── bf_muru/               # EHT MU-MIMO isolation (#1220), post-degroup SU/NDP reset, EHT muruDelStaRec counter fix
│   ├── rro_ba_fix/            # _whRroDeleteBaAll PENDING busy-poll + timeout/error handling (primary & secondary callsites)
│   ├── pp_ctrl_guard/         # Clamps UNI_CMD_PP_EN_CTRL FORCE_BITMAP with empty bitmap to DISABLE
│   └── dpd_restore_fix/       # Sets WM_CAL_CTRL_CUR_BAND and re-applies MemDPD LUT mapping (0xe00bdb50) in 0xe00c1718
└── tests/
    └── test_suite.py          # Automated parity, PDA MISR (61/61), ISA, llvm-objdump, linking, and safety tests
```

## Production WM Overlays

All production overlays are freestanding RV32IMAC (`ilp32`) C modules compiled with `-Wall -Wextra -Werror`, zero compiler runtime helpers (`memcpy`/`memset`), and zero hardcoded hex addresses (all firmware symbols and data structures come from `include/mt7996_wm_abi.h` and `profiles/mt7996_20260721.json`).

- **`bf_muru`** (4 `callsite_hook`s, telemetry `g_bf_muru_stats` / `"BFM1"`):
  - `overlay_muru_mum_add_user`: fixes `openwrt/mt76#1220` by isolating EHT STAs (`WM_MURU_CAP_EHT`) from stock HE/VHT DL MU-MIMO fallthrough.
  - `overlay_muru_mum_degroup`: resets sticky `StaRecBf.fgSU_MU` and MU-override `ndp_rate` when a STA or remaining pool peer no longer belongs to any MU group (preserving force-MU mode).
  - `overlay_muru_del_sta_rec`: decrements per-band `he_sta_cnt` and global `he_ofdma_sta_cnt` on EHT infrastructure STA deletion to prevent DL OFDMA exhaustion after 64 disconnects.
- **`rro_ba_fix`** (2 `callsite_hook`s, telemetry `g_rro_ba_fix_stats` / `"RRO2"`):
  - `overlay_rro_delete_ba_all`: replaces stock `_whRroDeleteBaAll` at primary and secondary callsites, polling `WM_HAL_FIELD_RRO_BA_BUSY` on `WM_HAL_STATUS_PENDING` (aborting cleanly on timeout without marking DEL, and continuing across partitions on partition-local HAL errors).
- **`pp_ctrl_guard`** (1 `callsite_hook`, telemetry `g_pp_ctrl_guard_stats` / `"PPC1"`):
  - `overlay_pp_set_en_ctrl`: clamps `WM_PP_CTRL_FORCE_BITMAP` with a zero puncture bitmap to `WM_PP_CTRL_DISABLE`.
- **`dpd_restore_fix`** (1 `callsite_hook`, telemetry `g_dpd_restore_fix_stats` / `"DPD1"`):
  - `overlay_dpd_lut_restore`: wraps `wm_dpd_lut_restore` (`0xe00c1718`) under IRQ save/restore to set `WM_CAL_CTRL_CUR_BAND` (`0xe02450a0`) to `ch_cfg->band_idx` (preventing cross-band 5 GHz/6 GHz DPD corruption) and re-apply `wm_memdpd_lut_map` (`0xe00bdb50`) to restore calibrated MemDPD `tbl 5` mapping after `0xe00c2b0c`.

## Hardware PDA Checksum (Connac3 `PDA_CC_VAL`)

Each encrypted region (`feature_set & 0x01`) is AES-128-CBC encrypted (all-zero key/IV, reset per region) followed by an unencrypted 16-byte hardware PDA footer (`00*12 + 4B LE`).

As verified against MT7996 masked silicon ROM (`0x008264d0`) and live hardware register `PDA_CC_VAL` (`0x54000814`), the hardware PDA engine computes a **32-bit right-shift Fibonacci MISR** clocked once per 32-bit little-endian word across `ciphertext || 00*12` with feedback mask **`0x10921111`** (bits 28, 23, 20, 17, 12, 8, 4, 0), and enforces `PDA_CC_VAL == 0` after the final 4-byte footer word is XORed in.

`container.py` computes this checksum deterministically offline (verified **61/61 regions** bit-exact across `mt7996_*`, `mt7992_*`, and `mt7990_*` WM/WA/DSP binaries) — modified encrypted regions boot directly on retail MT7996 hardware with zero manual capture steps.

## Build Modes & OpenWrt Integration

Configured under `Kernel modules -> Wireless Drivers -> kmod-mt7996-firmware`:

- `CONFIG_MT7996_FW_BYPASS_ADAPT` (default `n`): skip the pipeline and copy upstream binaries directly.
- `CONFIG_MT7996_FW_WM_OVERLAYS` (default `"bf_muru,rro_ba_fix,pp_ctrl_guard,dpd_restore_fix"`): comma-separated WM overlays. Setting an empty string verifies and emits **100% bit-exact stock parity** `mt7996_wm.bin`.
- `CONFIG_MT7996_FW_WA_OVERLAYS` (default `""`): comma-separated WA overlays. Empty string emits **100% bit-exact stock parity** `mt7996_wa.bin`.

Firmware adaptation runs once during `Build/Compile` via `python3 -B` (avoiding `__pycache__` pollution in the source tree), tracked by `STAMP_BUILT_DEPENDS` over `mt7996-fw` inputs so edits trigger deterministic rebuilds, while package `install` stages simply copy the already-built artifacts race-free.

## Quick Commands

```bash
# Run full automated test suite
python3 -B package/kernel/mt76/mt7996-fw/tests/test_suite.py

# Inspect container headers, regions, and PDA MISR verification
python3 -B package/kernel/mt76/mt7996-fw/tools/mt7996_fw.py info <path/to/mt7996_wm.bin>

# Build hardware-bootable WM firmware with the default production C overlays
python3 -B package/kernel/mt76/mt7996-fw/tools/mt7996_fw.py build \
  --input <path/to/mt7996_wm.bin> \
  --output /tmp/mt7996_wm_patched.bin \
  --profile package/kernel/mt76/mt7996-fw/profiles/mt7996_20260721.json \
  --target wm \
  --overlay-root package/kernel/mt76/mt7996-fw/overlays \
  --include-dir package/kernel/mt76/mt7996-fw/include \
  --overlays bf_muru,rro_ba_fix,pp_ctrl_guard,dpd_restore_fix
```
