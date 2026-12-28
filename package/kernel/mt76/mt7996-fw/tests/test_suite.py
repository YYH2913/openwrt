#!/usr/bin/env python3
"""End-to-end verification suite for the MT7996 firmware adaptation framework."""

from __future__ import annotations

import glob
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

FW_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = FW_ROOT / "tools"
PROFILE_PATH = FW_ROOT / "profiles" / "mt7996_20260721.json"
INCLUDE_DIR = FW_ROOT / "include"
OVERLAYS_DIR = FW_ROOT / "overlays"
CLI = TOOLS_DIR / "mt7996_fw.py"

sys.path.insert(0, str(TOOLS_DIR))

import andes_v5
import container
import patcher
import rv32_linker


def _locate_stock_fw_dir() -> Path:
    env = os.environ.get("MT7996_STOCK_FW_DIR")
    if env:
        p = Path(env)
        if (p / "mt7996_wm.bin").is_file():
            return p
    openwrt_root = FW_ROOT.parents[3]
    matches = sorted(
        glob.glob(str(openwrt_root / "build_dir" / "target-*" / "linux-*" / "mt76-*" / "firmware" / "mt7996"))
    )
    if matches:
        return Path(matches[-1])
    raise RuntimeError(
        "Could not locate stock firmware/mt7996 directory; set MT7996_STOCK_FW_DIR"
    )


STOCK_FW_DIR = _locate_stock_fw_dir()
PROFILE = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))


class TestContainerAndPda(unittest.TestCase):
    def test_bit_exact_roundtrip_all_images(self) -> None:
        for fname in ("mt7996_wm.bin", "mt7996_wa.bin", "mt7996_dsp.bin"):
            fw = container.RamFirmware.from_file(STOCK_FW_DIR / fname)
            out, rep = fw.to_bytes()
            self.assertTrue(rep["bit_exact_with_source"], f"{fname} repack mismatch")
            self.assertEqual(rep["modified_regions"], [])
            self.assertEqual(out, (STOCK_FW_DIR / fname).read_bytes())

        rp_path = STOCK_FW_DIR / "mt7996_rom_patch.bin"
        rp = container.RomPatchFirmware.from_file(rp_path)
        self.assertEqual(rp.to_bytes(), rp_path.read_bytes())

    def test_pda_misr_matches_all_connac3_images(self) -> None:
        checked = 0
        for p in sorted(STOCK_FW_DIR.glob("*.bin")):
            if "eeprom" in p.name or "rom_patch" in p.name:
                continue
            fw = container.RamFirmware.from_file(p)
            for r in fw.regions:
                if r.encrypted:
                    self.assertTrue(
                        r.verify_pda_footer(),
                        f"{p.name}:r{r.index} PDA MISR mismatch",
                    )
                    checked += 1
        self.assertGreaterEqual(checked, 18)

    def test_container_region_bounds_and_feature_guards(self) -> None:
        fw = container.RamFirmware.from_file(STOCK_FW_DIR / "mt7996_wm.bin")
        r2 = fw.regions[2]
        self.assertFalse(r2.contains(r2.addr, 0))
        self.assertFalse(r2.contains(r2.addr, -4))
        self.assertTrue(r2.contains(r2.addr, 4))

        # Non-zero AES key_idx on encrypted region must be rejected on parse and write.
        bad_key = container.RamRegion(
            index=0, addr=0xE0100000, length=32, feature_set=0x03,
            decomp_crc=0, decomp_len=0, decomp_blk_sz=0, rsv0=0,
            tail_hdr_extra=b"\x00" * 15, payload=bytearray(16), pda_footer=b"\x00" * 16,
        )
        with self.assertRaisesRegex(container.ContainerError, "key_idx"):
            bad_key.write(0xE0100000, b"\x01")

        bad_comp = container.RamRegion(
            index=0, addr=0xE0100000, length=16, feature_set=0x00,
            decomp_crc=0, decomp_len=64, decomp_blk_sz=0, rsv0=0,
            tail_hdr_extra=b"\x00" * 15, payload=bytearray(16), pda_footer=b"",
        )
        with self.assertRaisesRegex(container.ContainerError, "compressed"):
            bad_comp.write(0xE0100000, b"\x01")

    def test_cli_unpack_repack_dir_parity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            unpacked = Path(tmp) / "unpacked"
            repacked = Path(tmp) / "wm_repacked.bin"
            subprocess.run(
                [sys.executable, "-B", str(CLI), "unpack", str(STOCK_FW_DIR / "mt7996_wm.bin"), "-o", str(unpacked)],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [sys.executable, "-B", str(CLI), "repack", str(unpacked), "-o", str(repacked)],
                check=True,
                capture_output=True,
            )
            self.assertEqual(
                container.sha256_bytes(repacked.read_bytes()),
                PROFILE["images"]["wm"]["sha256"],
            )

    def test_modified_region_recomputes_valid_pda_misr(self) -> None:
        fw = container.RamFirmware.from_file(STOCK_FW_DIR / "mt7996_wm.bin")
        orig_crc = fw.regions[2].pda_crc
        fw.write(0xE01396E0, b"\x13\x00\x00\x00")

        blob, rep = fw.to_bytes()
        self.assertEqual(rep["modified_regions"], [2])
        reloaded = container.RamFirmware.from_bytes(blob)
        self.assertEqual(reloaded.read(0xE01396E0, 4), b"\x13\x00\x00\x00")
        self.assertNotEqual(reloaded.regions[2].pda_crc, orig_crc)
        self.assertTrue(reloaded.regions[2].verify_pda_footer())


class TestAndesV5IsaAndLinker(unittest.TestCase):
    def test_full_code_range_decoding(self) -> None:
        for target, fname in (("wm", "mt7996_wm.bin"), ("wa", "mt7996_wa.bin")):
            fw = container.RamFirmware.from_file(STOCK_FW_DIR / fname)
            img = PROFILE["images"][target]
            gp = int(img["gp_base"], 0) if img.get("gp_base") else None
            total_nds = 0
            for cr in img["code_ranges"]:
                start, end = int(cr["start"], 0), int(cr["end"], 0)
                insns = andes_v5.decode_stream(fw.read(start, end - start), start, gp_base=gp)
                unk_nz = [i for i in insns if i.is_unknown and i.raw != 0]
                self.assertEqual(len(unk_nz), 0, f"{cr['name']} has unknown insns: {unk_nz[:3]}")
                total_nds += sum(1 for i in insns if i.mnemonic.startswith("nds."))
                if target == "wa":
                    for ins in insns:
                        if ins.gp_target is not None:
                            self.assertTrue(
                                0x10200000 <= ins.gp_target < 0x1025E090,
                                f"WA GP target out of wa_r1: {ins.format()}",
                            )
            self.assertGreater(total_nds, 4000)

    def test_rv32imac_ilp32_compiler_and_decoder_match_llvm_objdump(self) -> None:
        llvm_objdump = shutil.which("llvm-objdump")
        clang = shutil.which("clang")
        if not llvm_objdump or not clang:
            self.skipTest("clang or llvm-objdump not installed")

        sample_c = r"""
        #include "mt7996_fw_types.h"
        volatile uint32_t sink;
        uint32_t rv_sample(uint32_t a, uint32_t b, int32_t c) {
            uint32_t acc = (a * b) + (a / (b | 1u)) + (a % (b | 1u));
            acc ^= (uint32_t)(c >> 3);
            for (uint32_t i = 0; i < 8; i++) {
                if ((acc & BIT(i)) != 0)
                    acc += (i << 2) - b;
                else
                    acc -= i;
            }
            sink = acc;
            return acc;
        }
        """
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "sample.c"
            src.write_text(sample_c, encoding="utf-8")
            objs = rv32_linker.compile_c_sources([src], Path(tmp), include_dirs=[INCLUDE_DIR])
            obj_path = objs[0]
            raw = obj_path.read_bytes()
            # Verify ELF e_flags has soft-float ABI (EF_RISCV_FLOAT_ABI bits [2:1] == 0).
            e_flags = struct.unpack_from("<I", raw, 36)[0]
            self.assertEqual(e_flags & 0x6, 0, f"Unexpected float ABI in e_flags=0x{e_flags:x}")

            elf = rv32_linker._parse_elf32(obj_path)
            text_sec = next(s for s in elf.sections if s.name.startswith(".text."))
            ours = andes_v5.decode_stream(bytes(text_sec.data), 0)
            self.assertGreater(len(ours), 15)
            self.assertTrue(all(not i.is_unknown for i in ours))
            self.assertTrue(all(not i.mnemonic.startswith(("f", "c.f")) for i in ours))

            dump = subprocess.run(
                [llvm_objdump, "-d", "--no-show-raw-insn", "--mattr=+m,+a,+c", "-M", "no-aliases", str(obj_path)],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            llvm_insns = []
            for line in dump.splitlines():
                m = re.match(r"^\s*([0-9a-f]+):\s+([a-z0-9.]+)", line)
                if m:
                    llvm_insns.append((int(m.group(1), 16), m.group(2)))

            self.assertEqual(len(ours), len(llvm_insns))
            for mine, (addr, mn) in zip(ours, llvm_insns):
                self.assertEqual(mine.addr, addr)
                norm = {"j": "jal", "ret": "jalr"}.get(mine.mnemonic, mine.mnemonic)
                self.assertEqual(norm, mn, f"Mismatch at 0x{addr:x}: {mine.format()} vs {mn}")

    def test_linker_weak_override_and_wx_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            a_c = tmp_p / "a.c"
            b_c = tmp_p / "b.c"
            a_c.write_text(
                '#include "mt7996_fw_types.h"\n'
                '__attribute__((weak, noinline)) uint32_t hook_fn(void) { return 1u; }\n'
                'FW_USED uint32_t caller_fn(void) { return hook_fn(); }\n',
                encoding="utf-8",
            )
            b_c.write_text(
                '#include "mt7996_fw_types.h"\n'
                'FW_NOINLINE uint32_t hook_fn(void) { return 2u; }\n',
                encoding="utf-8",
            )
            objs = rv32_linker.compile_c_sources([a_c, b_c], tmp_p / "obj", include_dirs=[INCLUDE_DIR])
            text_arena = rv32_linker.Arena("text", 0xE01396E0, 0xE013B800)
            res = rv32_linker.link_objects(objs, text_arena=text_arena, data_arena=None)

            strong_va = res.symbols["hook_fn"]
            caller_seg = next(s for s in res.segments if "caller_fn" in s.name)
            insns = andes_v5.decode_stream(caller_seg.data, caller_seg.va)
            targets = []
            for x, y in zip(insns, insns[1:]):
                if x.mnemonic == "auipc" and y.mnemonic == "jalr":
                    hi20 = (x.raw >> 12) & 0xFFFFF
                    lo12 = andes_v5.sx((y.raw >> 20) & 0xFFF, 12)
                    targets.append((x.addr + (hi20 << 12) + lo12) & 0xFFFFFFFF)
            self.assertIn(strong_va, targets, "caller_fn did not resolve weak hook_fn to strong override")

            # Reject W+X sections
            wx_c = tmp_p / "wx.c"
            wx_c.write_text(
                '__attribute__((section(".wx_bad"), used)) void bad_wx(void) {}\n'
                '__asm__(".section .wx_bad,\\\"awx\\\",@progbits\\n");\n',
                encoding="utf-8",
            )
            wx_objs = rv32_linker.compile_c_sources([wx_c], tmp_p / "wx_obj", include_dirs=[INCLUDE_DIR])
            with self.assertRaisesRegex(rv32_linker.LinkError, r"W\+X|SHF_WRITE"):
                rv32_linker.link_objects(
                    wx_objs,
                    text_arena=rv32_linker.Arena("text", 0xE01396E0, 0xE013B800),
                    data_arena=rv32_linker.Arena("data", 0xE01FD280, 0xE01FE800),
                )


class TestProductionOverlaysAndSafety(unittest.TestCase):
    def test_baseline_parity_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for target, fname in (("wm", "mt7996_wm.bin"), ("wa", "mt7996_wa.bin")):
                out = Path(tmp) / fname
                subprocess.run(
                    [
                        sys.executable, "-B", str(CLI), "build",
                        "--input", str(STOCK_FW_DIR / fname),
                        "--output", str(out),
                        "--profile", str(PROFILE_PATH),
                        "--target", target,
                        "--overlays", "",
                        "-q",
                    ],
                    check=True,
                )
                self.assertEqual(
                    container.sha256_bytes(out.read_bytes()),
                    PROFILE["images"][target]["sha256"],
                )
            # Atomic writes must leave no stray temporary files behind.
            self.assertEqual([p.name for p in Path(tmp).glob("*.tmp")], [])

    def test_production_wm_overlays_link_patch_and_verify(self) -> None:
        fw = container.RamFirmware.from_file(STOCK_FW_DIR / "mt7996_wm.bin")
        specs = [
            patcher.OverlaySpec.load(OVERLAYS_DIR / "bf_muru"),
            patcher.OverlaySpec.load(OVERLAYS_DIR / "rro_ba_fix"),
            patcher.OverlaySpec.load(OVERLAYS_DIR / "pp_ctrl_guard"),
            patcher.OverlaySpec.load(OVERLAYS_DIR / "dpd_restore_fix"),
        ]
        rep = patcher.apply_overlays(fw, PROFILE, "wm", specs, include_dirs=[INCLUDE_DIR])
        self.assertEqual(rep["mode"], "overlay_patched")
        self.assertEqual(len(rep["hooks_applied"]), 8)

        blob, pack_rep = fw.to_bytes()
        self.assertEqual(pack_rep["modified_regions"], [2, 3])
        reloaded = container.RamFirmware.from_bytes(blob)
        self.assertTrue(all(r.verify_pda_footer() for r in reloaded.regions))

        # Verify all 8 patched 4-byte jal callsites target their linked handlers.
        expected_callsites = {
            0xE013545C: "overlay_muru_mum_add_user",
            0xE00FD16A: "overlay_muru_mum_degroup",
            0xE0094F32: "overlay_muru_del_sta_rec",
            0xE009602E: "overlay_muru_del_sta_rec",
            0xE0094CBC: "overlay_rro_delete_ba_all",
            0xE0094CC8: "overlay_rro_delete_ba_all",
            0xE0102024: "overlay_pp_set_en_ctrl",
            0xE00B6A10: "overlay_dpd_lut_restore",
        }
        for cs_va, handler in expected_callsites.items():
            handler_va = int(rep["linked_symbols"][handler], 0)
            ins = andes_v5.decode_32(struct.unpack("<I", reloaded.read(cs_va, 4))[0], cs_va)
            self.assertEqual(ins.mnemonic, "jal")
            self.assertTrue(ins.is_call)
            self.assertEqual(ins.target, handler_va, f"Callsite 0x{cs_va:08x} mismatch")

        # Verify telemetry magics in post-BSS3 data arena.
        expected_magics = {
            "g_bf_muru_stats": 0x42464D31,
            "g_rro_ba_fix_stats": 0x52524F32,
            "g_pp_ctrl_guard_stats": 0x50504331,
            "g_dpd_restore_fix_stats": 0x44504431,
        }
        for sym, magic in expected_magics.items():
            va = int(rep["linked_symbols"][sym], 0)
            self.assertEqual(struct.unpack("<I", reloaded.read(va, 4))[0], magic)

        # Verify linked RV32IMAC instruction stream has 0 unknown & 0 FP instructions.
        text_start = int(rep["arena_usage"]["text"]["start"], 0)
        text_end = int(rep["arena_usage"]["text"]["cursor"], 0)
        insns = andes_v5.decode_stream(reloaded.read(text_start, text_end - text_start), text_start)
        self.assertTrue(all(not i.is_unknown for i in insns))
        self.assertTrue(all(not i.mnemonic.startswith(("f", "c.f")) for i in insns))

        # Verify every auipc+jalr call resolves to a known WM profile symbol.
        known_addrs = {int(v, 0) for v in PROFILE["images"]["wm"]["symbols"].values()}
        call_targets = set()
        for a, b in zip(insns, insns[1:]):
            if a.mnemonic == "auipc" and b.mnemonic == "jalr":
                hi20 = (a.raw >> 12) & 0xFFFFF
                lo12 = andes_v5.sx((b.raw >> 20) & 0xFFF, 12)
                tgt = (a.addr + (hi20 << 12) + lo12) & 0xFFFFFFFF
                self.assertIn(tgt, known_addrs, f"Unknown call target 0x{tgt:08x} at 0x{a.addr:08x}")
                call_targets.add(tgt)
        for must_call in (
            0x00920EB2,  # wm_bf_set_su_mu
            0xE00EB290,  # wm_bf_set_ndp_rate
            0xE00FD636,  # wm_muru_mum_add_user
            0xE00FCF24,  # wm_muru_mum_degroup
            0xE01361B2,  # wm_muru_del_sta_rec
            0xE00907EC,  # wm_rro_report_del_ba
            0xE0101C3C,  # wm_pp_set_en_ctrl
            0xE0033484,  # wm_cal_ctrl
            0xE00C1718,  # wm_dpd_lut_restore
            0xE00BDB50,  # wm_memdpd_lut_map
        ):
            self.assertIn(must_call, call_targets)

    def test_table_hook_tag_and_func_hook_wrap_multifile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ov_dir = Path(tmp) / "synth_ov"
            ov_dir.mkdir()
            (ov_dir / "helper.c").write_text(
                '#include "mt7996_fw_types.h"\n'
                'static const char k_tag[] = "XR1710G";\n'
                'uint32_t g_bss_buf[4];\n'
                'uint32_t helper_mix(uint32_t v) { g_bss_buf[0] += v; return (uint32_t)k_tag[0] + g_bss_buf[0]; }\n',
                encoding="utf-8",
            )
            (ov_dir / "main.c").write_text(
                '#include "mt7996_wm_abi.h"\n'
                'extern uint32_t helper_mix(uint32_t v);\n'
                'extern uint32_t __orig_rro_wrap(uint16_t a, uint16_t b);\n'
                'extern uint32_t __orig_pause_tbl(uint32_t w, uint32_t b, const void *t, uint32_t rm);\n'
                'FW_USED uint32_t wrap_rro(uint16_t a, uint16_t b) {\n'
                '    (void)helper_mix(a);\n'
                '    return __orig_rro_wrap(a, b);\n'
                '}\n'
                'FW_USED uint32_t tbl_pause(uint32_t w, uint32_t b, const void *t, uint32_t rm) {\n'
                '    return __orig_pause_tbl(w, b, t, rm);\n'
                '}\n',
                encoding="utf-8",
            )
            (ov_dir / "overlay.json").write_text(
                json.dumps({
                    "name": "synth_ov",
                    "target": "wm",
                    "sources": ["helper.c", "main.c"],
                    "hooks": [
                        {
                            "type": "func_hook",
                            "name": "rro_wrap",
                            "target": "wm_rro_set_flush_timeout",
                            "mode": "wrap",
                            "handler": "wrap_rro",
                        },
                        {
                            "type": "table_hook",
                            "name": "pause_tbl",
                            "table": "starec_tbl",
                            "slot_name": "STA_REC_MANUAL_PAUSE",
                            "handler": "tbl_pause",
                        },
                        {
                            "type": "data_patch",
                            "name": "marker",
                            "addr": "0xe013b7f0",
                            "expect_hex": "00000000",
                            "patch_hex": "36393937",
                        },
                    ],
                }),
                encoding="utf-8",
            )
            fw = container.RamFirmware.from_file(STOCK_FW_DIR / "mt7996_wm.bin")
            rep = patcher.apply_overlays(
                fw, PROFILE, "wm", [patcher.OverlaySpec.load(ov_dir)], include_dirs=[INCLUDE_DIR]
            )

            wrap_va = int(rep["linked_symbols"]["wrap_rro"], 0)
            entry_ins = andes_v5.decode_32(struct.unpack("<I", fw.read(0xE011A3C6, 4))[0], 0xE011A3C6)
            self.assertEqual(entry_ins.mnemonic, "j")
            self.assertEqual(entry_ins.target, wrap_va)

            tramp_va = int(rep["hooks_applied"][0]["trampoline"], 0)
            tramp_insns = andes_v5.decode_stream(fw.read(tramp_va, 8), tramp_va)
            self.assertEqual([i.mnemonic for i in tramp_insns], ["nds.push", "c.lui", "j"])
            self.assertEqual(tramp_insns[2].target, 0xE011A3CA)

            # Unified starec_tbl slot at 0xe013fde4 (tag 0x46 at 0xe013fde0)
            pause_va = int(rep["linked_symbols"]["tbl_pause"], 0)
            self.assertEqual(struct.unpack("<I", fw.read(0xE013FDE0, 4))[0], 0x46)
            self.assertEqual(struct.unpack("<I", fw.read(0xE013FDE4, 4))[0], pause_va)
            self.assertEqual(fw.read(0xE013B7F0, 4), b"6997")

    def test_safety_guards_reject_hazards_overlaps_and_preserve_atomicity(self) -> None:
        fw = container.RamFirmware.from_file(STOCK_FW_DIR / "mt7996_wm.bin")
        orig_r2_sha = container.sha256_bytes(bytes(fw.regions[2].payload))

        with tempfile.TemporaryDirectory() as tmp:
            # 1. PC-relative hazard on wm_starec_manual_pause (starts with c.beqz)
            d1 = Path(tmp) / "bad_hazard"
            d1.mkdir()
            (d1 / "a.c").write_text("void h(void) {}\n", encoding="utf-8")
            (d1 / "overlay.json").write_text(
                json.dumps({
                    "name": "bad_hazard", "target": "wm", "sources": ["a.c"],
                    "hooks": [{"type": "func_hook", "name": "x", "target": "wm_starec_manual_pause", "mode": "wrap", "handler": "h"}],
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(patcher.PatchError, "prologue hazards"):
                patcher.apply_overlays(fw, PROFILE, "wm", [patcher.OverlaySpec.load(d1)], include_dirs=[INCLUDE_DIR])

            # 2. Protected BSS3 write
            d2 = Path(tmp) / "bad_bss"
            d2.mkdir()
            (d2 / "overlay.json").write_text(
                json.dumps({
                    "name": "bad_bss", "target": "wm", "sources": [],
                    "hooks": [{"type": "data_patch", "name": "x", "addr": "0xe0160000", "expect_hex": "00000000", "patch_hex": "01020304"}],
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(patcher.PatchError, "protected range"):
                patcher.apply_overlays(fw, PROFILE, "wm", [patcher.OverlaySpec.load(d2)], include_dirs=[INCLUDE_DIR])

            # 3. Data arena overflow (> 5,504 bytes)
            d3 = Path(tmp) / "bad_overflow"
            d3.mkdir()
            (d3 / "big.c").write_text(
                '#include "mt7996_fw_types.h"\nFW_USED uint8_t big_buf[6000];\n',
                encoding="utf-8",
            )
            (d3 / "overlay.json").write_text(
                json.dumps({"name": "bad_overflow", "target": "wm", "sources": ["big.c"], "hooks": []}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(rv32_linker.LinkError, "overflow"):
                patcher.apply_overlays(fw, PROFILE, "wm", [patcher.OverlaySpec.load(d3)], include_dirs=[INCLUDE_DIR])

            # 4. Duplicate hook name across overlays
            d4a = Path(tmp) / "dup_a"
            d4b = Path(tmp) / "dup_b"
            d4a.mkdir()
            d4b.mkdir()
            (d4a / "a.c").write_text("void h1(void) {}\n", encoding="utf-8")
            (d4b / "b.c").write_text("void h2(void) {}\n", encoding="utf-8")
            (d4a / "overlay.json").write_text(
                json.dumps({
                    "name": "dup_a", "target": "wm", "sources": ["a.c"],
                    "hooks": [{"type": "callsite_hook", "name": "same", "callsite": "cs_pp_uni_cmd_set_en_ctrl", "expect_target": "wm_pp_set_en_ctrl", "handler": "h1"}],
                }),
                encoding="utf-8",
            )
            (d4b / "overlay.json").write_text(
                json.dumps({
                    "name": "dup_b", "target": "wm", "sources": ["b.c"],
                    "hooks": [{"type": "callsite_hook", "name": "same", "callsite": "cs_muru_mum_degroup", "expect_target": "wm_muru_mum_degroup", "handler": "h2"}],
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(patcher.PatchError, "[Dd]uplicate hook"):
                patcher.apply_overlays(
                    fw, PROFILE, "wm",
                    [patcher.OverlaySpec.load(d4a), patcher.OverlaySpec.load(d4b)],
                    include_dirs=[INCLUDE_DIR],
                )

            # 5. Cross-category overlap (data_patch overlapping linked text arena)
            d5 = Path(tmp) / "overlap"
            d5.mkdir()
            (d5 / "a.c").write_text("void h(void) {}\n", encoding="utf-8")
            (d5 / "overlay.json").write_text(
                json.dumps({
                    "name": "overlap", "target": "wm", "sources": ["a.c"],
                    "hooks": [
                        {"type": "callsite_hook", "name": "c1", "callsite": "cs_pp_uni_cmd_set_en_ctrl", "expect_target": "wm_pp_set_en_ctrl", "handler": "h"},
                        {"type": "data_patch", "name": "p1", "addr": "0xe01396e0", "expect_hex": "00000000", "patch_hex": "11223344"},
                    ],
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(patcher.PatchError, "[Oo]verlap"):
                patcher.apply_overlays(fw, PROFILE, "wm", [patcher.OverlaySpec.load(d5)], include_dirs=[INCLUDE_DIR])

            # 6. Wrong expect_orig in table_hook
            d6 = Path(tmp) / "bad_expect"
            d6.mkdir()
            (d6 / "a.c").write_text("void h(void) {}\n", encoding="utf-8")
            (d6 / "overlay.json").write_text(
                json.dumps({
                    "name": "bad_expect", "target": "wm", "sources": ["a.c"],
                    "hooks": [{"type": "table_hook", "name": "x", "slot": "0xe013fde4", "expect_orig": "0xdeadbeef", "handler": "h"}],
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(patcher.PatchError, "expected 0xdeadbeef"):
                patcher.apply_overlays(fw, PROFILE, "wm", [patcher.OverlaySpec.load(d6)], include_dirs=[INCLUDE_DIR])

            # 7. Reject data symbol used as hook handler
            d7 = Path(tmp) / "bad_handler"
            d7.mkdir()
            (d7 / "a.c").write_text('#include "mt7996_fw_types.h"\nFW_USED uint32_t not_a_fn = 42u;\n', encoding="utf-8")
            (d7 / "overlay.json").write_text(
                json.dumps({
                    "name": "bad_handler", "target": "wm", "sources": ["a.c"],
                    "hooks": [{"type": "callsite_hook", "name": "x", "callsite": "cs_pp_uni_cmd_set_en_ctrl", "expect_target": "wm_pp_set_en_ctrl", "handler": "not_a_fn"}],
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(patcher.PatchError, "not an executable function"):
                patcher.apply_overlays(fw, PROFILE, "wm", [patcher.OverlaySpec.load(d7)], include_dirs=[INCLUDE_DIR])

            # 8. Reject float-ABI object in rv32_linker (AndesCore N45 is integer-only ilp32)
            d8 = Path(tmp) / "bad_abi"
            d8.mkdir()
            (d8 / "a.c").write_text("void h(void) {}\n", encoding="utf-8")
            (d8 / "overlay.json").write_text(
                json.dumps({
                    "name": "bad_abi", "target": "wm", "sources": ["a.c"],
                    "cflags": ["-march=rv32imafc", "-mabi=ilp32f"],
                    "hooks": [{"type": "callsite_hook", "name": "x", "callsite": "cs_pp_uni_cmd_set_en_ctrl", "expect_target": "wm_pp_set_en_ctrl", "handler": "h"}],
                }),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(rv32_linker.LinkError, "incompatible RISC-V float ABI"):
                patcher.apply_overlays(fw, PROFILE, "wm", [patcher.OverlaySpec.load(d8)], include_dirs=[INCLUDE_DIR])

            # 9. Strict profile fails closed when profile sha256 is missing
            bad_prof = json.loads(json.dumps(PROFILE))
            bad_prof["images"]["wm"].pop("sha256", None)
            with self.assertRaisesRegex(patcher.PatchError, "requires both profile and input"):
                patcher.apply_overlays(fw, bad_prof, "wm", [], include_dirs=[INCLUDE_DIR], strict_profile=True)

        # Verify atomic non-mutation: none of the failed attempts modified fw!
        self.assertEqual(container.sha256_bytes(bytes(fw.regions[2].payload)), orig_r2_sha)


if __name__ == "__main__":
    unittest.main(verbosity=2)
