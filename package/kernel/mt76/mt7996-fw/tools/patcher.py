#!/usr/bin/env python3
"""Declarative C-overlay patch engine for MT7996 WM/WA firmware binaries.

Supports four verified hook primitives:
  - table_hook:    replaces a verified u32 function pointer in a dispatch table
  - callsite_hook: redirects a verified 4-byte `jal ra, target` callsite
  - func_hook:     patches a function entry (`replace` or safe `wrap` trampoline)
  - data_patch:    replaces verified constant bytes at an exact address

Enforces profile SHA-256 checks, protected BSS/copy range guards, instruction
boundary/hazard checks via `andes_v5`, and arena overflow checks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import struct
import tempfile
from typing import Any, Dict, List, Optional, Sequence, Tuple

from andes_v5 import (
    Instruction,
    analyze_patch_site,
    decode_32,
    decode_stream,
    encode_auipc_jalr,
    encode_c_nop,
    encode_jal,
)
from container import RamFirmware
from rv32_linker import Arena, LinkResult, compile_c_sources, link_objects


class PatchError(ValueError):
    """Raised when an overlay manifest, symbol, target site, or safety guard fails."""


def _parse_int(val: Any, symbols: Dict[str, int]) -> int:
    if isinstance(val, int):
        return val
    if isinstance(val, str):
        if val in symbols:
            return symbols[val]
        return int(val, 0)
    raise PatchError(f"Expected integer, hex string, or symbol name; got {val!r}")


@dataclass
class OverlaySpec:
    name: str
    target: str
    root_dir: Path
    description: str
    sources: List[Path]
    hooks: List[Dict[str, Any]]
    defines: List[str] = field(default_factory=list)
    cflags: List[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> "OverlaySpec":
        manifest_path = path / "overlay.json" if path.is_dir() else path
        if not manifest_path.is_file():
            raise PatchError(f"Overlay manifest not found: {manifest_path}")
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        root = manifest_path.parent
        sources = [root / s for s in raw.get("sources", [])]
        for s in sources:
            if not s.is_file():
                raise PatchError(f"Overlay '{raw.get('name', root.name)}': source missing: {s}")
        return cls(
            name=raw["name"],
            target=raw["target"],
            root_dir=root,
            description=raw.get("description", ""),
            sources=sources,
            hooks=list(raw.get("hooks", [])),
            defines=list(raw.get("defines", [])),
            cflags=list(raw.get("cflags", [])),
        )


def _check_protected(va: int, size: int, protected: Sequence[Tuple[str, int, int]]) -> None:
    end = va + size
    for name, p_start, p_end in protected:
        if va < p_end and end > p_start:
            raise PatchError(
                f"Write [0x{va:08x}, 0x{end:08x}) overlaps protected range "
                f"'{name}' [0x{p_start:08x}, 0x{p_end:08x})"
            )


def _emit_jump(pc: int, target: int) -> bytes:
    delta = target - pc
    if -0x100000 <= delta <= 0xFFFFE:
        return encode_jal(0, pc, target)
    return encode_auipc_jalr(5, 0, pc, target)  # t0 scratch, rd=zero


def apply_overlays(
    fw: RamFirmware,
    profile: Dict[str, Any],
    target: str,
    overlays: Sequence[OverlaySpec],
    *,
    include_dirs: Sequence[Path] = (),
    clang: str = "clang",
    strict_profile: bool = True,
) -> Dict[str, Any]:
    """Compile, link, and apply all overlays into `fw` in place.

    When `overlays` is empty, performs profile validation only and modifies 0 bytes.
    """
    images = profile.get("images", {})
    if target not in images:
        raise PatchError(f"Profile '{profile.get('profile')}' has no target '{target}'")
    img_prof = images[target]

    if strict_profile:
        expected_sha = img_prof.get("sha256")
        if not expected_sha or not fw.source_sha256:
            raise PatchError(
                f"Strict profile '{profile.get('profile')}' requires both profile and input "
                f"{target} firmware SHA-256 digests"
            )
        if fw.source_sha256 != expected_sha:
            raise PatchError(
                f"Input {target} firmware SHA-256 mismatch against profile '{profile['profile']}':\n"
                f"  expected: {expected_sha}\n"
                f"  actual:   {fw.source_sha256}"
            )

    if not overlays:
        return {
            "profile": profile.get("profile"),
            "target": target,
            "mode": "baseline_parity",
            "overlays": [],
            "hooks_applied": [],
            "arena_usage": {},
        }

    for ov in overlays:
        if ov.target != target:
            raise PatchError(
                f"Overlay '{ov.name}' targets '{ov.target}', cannot apply to '{target}'"
            )

    protected = [
        (r["name"], int(r["start"], 0), int(r["end"], 0))
        for r in img_prof.get("protected_ranges", [])
    ]
    code_ranges = [
        (r.get("name", f"range_{i}"), int(r["start"], 0), int(r["end"], 0))
        for i, r in enumerate(img_prof.get("code_ranges", []))
    ]
    isa = profile.get("isa", {})
    arch = isa.get("arch", "rv32imac")
    abi = isa.get("abi", "ilp32")
    gp_base = int(img_prof["gp_base"], 0) if img_prof.get("gp_base") else None
    symbols: Dict[str, int] = {
        k: int(v, 0) for k, v in img_prof.get("symbols", {}).items()
    }
    tables: Dict[str, Any] = img_prof.get("dispatch_tables", {})

    arenas_cfg = img_prof.get("arenas", {})
    if "text" not in arenas_cfg:
        raise PatchError(f"Target '{target}' defines no executable text arena")
    text_arena = Arena("text", int(arenas_cfg["text"]["start"], 0), int(arenas_cfg["text"]["end"], 0))
    data_arena = (
        Arena("data", int(arenas_cfg["data"]["start"], 0), int(arenas_cfg["data"]["end"], 0))
        if "data" in arenas_cfg
        else None
    )

    # Verify arenas themselves do not overlap protected ranges and fit in firmware regions.
    _check_protected(text_arena.start, text_arena.capacity, protected)
    fw.find_region(text_arena.start, text_arena.capacity)
    if data_arena is not None:
        _check_protected(data_arena.start, data_arena.capacity, protected)
        fw.find_region(data_arena.start, data_arena.capacity)

    # Phase 1: Pre-validate hooks, reserve wrap trampolines in text_arena, and expose __orig_<name>.
    prepared_hooks: List[Dict[str, Any]] = []
    trampoline_writes: List[Tuple[int, bytes, str]] = []
    seen_hook_names: Dict[str, str] = {}
    decoded_ranges: Dict[Tuple[int, int], List[Instruction]] = {}

    for ov in overlays:
        for h in ov.hooks:
            htype = h["type"]
            hname = h["name"]
            if hname in seen_hook_names:
                raise PatchError(
                    f"Duplicate hook name '{hname}' in overlay '{ov.name}' "
                    f"(already defined in '{seen_hook_names[hname]}')"
                )
            seen_hook_names[hname] = ov.name
            orig_sym = f"__orig_{hname}"

            if htype == "table_hook":
                if "table" in h and "slot_name" in h:
                    tbl = tables.get(h["table"])
                    tbl_fmt = tbl.get("format") if tbl else None
                    if tbl_fmt not in ("tag_handler_u32_pair", "handler_tag_u32_pair"):
                        raise PatchError(
                            f"Hook '{hname}': table '{h['table']}' is not a C handler pointer table"
                        )
                    slot_info = tbl["slots"].get(h["slot_name"])
                    if not slot_info:
                        raise PatchError(
                            f"Hook '{hname}': slot '{h['slot_name']}' not found in '{h['table']}'"
                        )
                    slot_va = int(slot_info["slot"], 0)
                    expect_orig = int(slot_info["orig"], 0)
                    if tbl_fmt == "tag_handler_u32_pair":
                        if "tag" not in slot_info:
                            raise PatchError(
                                f"Hook '{hname}': slot '{h['slot_name']}' in '{h['table']}' missing 'tag'"
                            )
                        expect_tag = int(slot_info["tag"], 0)
                        actual_tag = struct.unpack("<I", fw.read(slot_va - 4, 4))[0]
                        if actual_tag != expect_tag:
                            raise PatchError(
                                f"table_hook '{hname}' at 0x{slot_va:08x}: expected tag 0x{expect_tag:x} "
                                f"at 0x{slot_va - 4:08x}, found 0x{actual_tag:x}"
                            )
                else:
                    slot_va = _parse_int(h["slot"], symbols)
                    expect_orig = _parse_int(h["expect_orig"], symbols)

                actual_orig = struct.unpack("<I", fw.read(slot_va, 4))[0]
                if actual_orig != expect_orig:
                    raise PatchError(
                        f"table_hook '{hname}' at 0x{slot_va:08x}: expected 0x{expect_orig:08x}, "
                        f"found 0x{actual_orig:08x}"
                    )
                symbols[orig_sym] = expect_orig
                prepared_hooks.append({
                    "overlay": ov.name, "type": htype, "name": hname,
                    "slot_va": slot_va, "orig_va": expect_orig, "handler": h["handler"],
                })

            elif htype == "callsite_hook":
                cs_va = _parse_int(h["callsite"], symbols)
                expect_tgt = _parse_int(h["expect_target"], symbols)
                raw_w = struct.unpack("<I", fw.read(cs_va, 4))[0]
                ins = decode_32(raw_w, cs_va, gp_base=gp_base)
                if ins.mnemonic != "jal" or not ins.is_call or ins.target != expect_tgt:
                    raise PatchError(
                        f"callsite_hook '{hname}' at 0x{cs_va:08x}: expected `jal 0x{expect_tgt:08x}`, "
                        f"found `{ins.mnemonic} {ins.operands}`"
                    )
                symbols[orig_sym] = expect_tgt
                prepared_hooks.append({
                    "overlay": ov.name, "type": htype, "name": hname,
                    "callsite_va": cs_va, "orig_va": expect_tgt, "handler": h["handler"],
                })

            elif htype == "func_hook":
                tgt_va = _parse_int(h["target"], symbols)
                mode = h.get("mode", "replace")
                if mode not in ("replace", "wrap"):
                    raise PatchError(f"func_hook '{hname}': invalid mode '{mode}'")

                # Decide worst-case entry patch width (4B if text_arena is within +/-1 MiB, else 8B).
                max_dist = max(abs(text_arena.start - tgt_va), abs(text_arena.end - tgt_va))
                min_bytes = 4 if max_dist <= 0xFFFFE else 8
                window = fw.read(tgt_va, min_bytes + 4)
                insns, covered, hazards = analyze_patch_site(window, tgt_va, min_bytes, gp_base=gp_base)

                # Verify no branch/jump outside [tgt_va, tgt_va+covered) enters the interior.
                for cr_name, cr_start, cr_end in code_ranges:
                    if cr_start <= tgt_va < cr_end:
                        key = (cr_start, cr_end)
                        if key not in decoded_ranges:
                            decoded_ranges[key] = decode_stream(
                                fw.read(cr_start, cr_end - cr_start),
                                cr_start,
                                gp_base=gp_base,
                            )
                        for cr_ins in decoded_ranges[key]:
                            if (
                                cr_ins.target is not None
                                and not (tgt_va <= cr_ins.addr < tgt_va + covered)
                                and tgt_va < cr_ins.target < tgt_va + covered
                            ):
                                raise PatchError(
                                    f"func_hook '{hname}' at 0x{tgt_va:08x}: instruction at "
                                    f"0x{cr_ins.addr:08x} ({cr_ins.mnemonic} {cr_ins.operands}) in "
                                    f"'{cr_name}' branches into overwritten interior 0x{cr_ins.target:08x}"
                                )
                        break

                tramp_va: Optional[int] = None
                if mode == "wrap":
                    if hazards:
                        raise PatchError(
                            f"func_hook '{hname}' (wrap) at 0x{tgt_va:08x} blocked by prologue hazards: "
                            + "; ".join(hazards)
                        )
                    displaced = fw.read(tgt_va, covered)
                    resume_va = tgt_va + covered
                    # Reserve trampoline bytes in text_arena now so C code can call __orig_<name>.
                    jump_back_est = 4 if max_dist <= 0xFFFFE else 8
                    tramp_va = text_arena.allocate(covered + jump_back_est, align=2)
                    jump_back = _emit_jump(tramp_va + covered, resume_va)
                    if len(jump_back) > jump_back_est:
                        raise PatchError(f"func_hook '{hname}': trampoline jump overflow")
                    if len(jump_back) == 8:
                        clobber = next((i for i in insns if i.rd == 5), None)
                        if clobber is not None:
                            raise PatchError(
                                f"func_hook '{hname}' (wrap) at 0x{tgt_va:08x}: "
                                f"displaced instruction writes t0 at 0x{clobber.addr:08x} "
                                f"({clobber.mnemonic} {clobber.operands})"
                            )
                    tramp_bytes = displaced + jump_back
                    while len(tramp_bytes) < covered + jump_back_est:
                        tramp_bytes += encode_c_nop()
                    trampoline_writes.append((tramp_va, tramp_bytes, f"trampoline:{hname}"))
                    symbols[orig_sym] = tramp_va
                else:
                    if any(i.is_unknown for i in insns):
                        raise PatchError(f"func_hook '{hname}' at 0x{tgt_va:08x} hits unknown opcode")
                    for i in insns[:-1]:
                        if i.is_ret or i.is_indirect_jump or i.is_trap or i.is_uncond_jump:
                            raise PatchError(
                                f"func_hook '{hname}' (replace) at 0x{tgt_va:08x} crosses "
                                f"control-flow boundary at 0x{i.addr:08x}: "
                                f"{i.mnemonic} {i.operands}".rstrip()
                            )

                prepared_hooks.append({
                    "overlay": ov.name, "type": htype, "name": hname, "mode": mode,
                    "target_va": tgt_va, "covered": covered, "trampoline_va": tramp_va,
                    "handler": h["handler"],
                })

            elif htype == "data_patch":
                addr = _parse_int(h["addr"], symbols)
                expect = bytes.fromhex(h["expect_hex"])
                patch = bytes.fromhex(h["patch_hex"])
                if len(expect) != len(patch):
                    raise PatchError(
                        f"data_patch '{hname}': expect_hex ({len(expect)}B) != patch_hex ({len(patch)}B)"
                    )
                if len(patch) == 0:
                    raise PatchError(f"data_patch '{hname}': empty patch")
                actual = fw.read(addr, len(expect))
                if actual != expect:
                    raise PatchError(
                        f"data_patch '{hname}' at 0x{addr:08x}: expected {expect.hex()}, found {actual.hex()}"
                    )
                prepared_hooks.append({
                    "overlay": ov.name, "type": htype, "name": hname,
                    "addr": addr, "patch": patch,
                })

            else:
                raise PatchError(f"Overlay '{ov.name}': unsupported hook type '{htype}'")

    # Phase 2: Compile deduplicated C overlay sources and link into remaining arena space.
    link_result: Optional[LinkResult] = None
    all_objs: List[Path] = []
    seen_sources: Dict[Path, Tuple[Tuple[str, ...], Tuple[str, ...], str]] = {}
    with tempfile.TemporaryDirectory(prefix="mt7996_fw_build_") as tmp:
        tmp_dir = Path(tmp)
        for ov_idx, ov in enumerate(overlays):
            ov_unique_sources: List[Path] = []
            ov_flags = (tuple(ov.defines), tuple(ov.cflags))
            for src in ov.sources:
                resolved = src.resolve()
                if resolved in seen_sources:
                    prev_defines, prev_cflags, prev_ov = seen_sources[resolved]
                    if (prev_defines, prev_cflags) != ov_flags:
                        raise PatchError(
                            f"Shared source '{resolved}' has conflicting defines/cflags between "
                            f"overlay '{prev_ov}' and '{ov.name}'"
                        )
                    continue
                seen_sources[resolved] = (ov_flags[0], ov_flags[1], ov.name)
                ov_unique_sources.append(src)
            if not ov_unique_sources:
                continue
            ov_objs = compile_c_sources(
                ov_unique_sources,
                tmp_dir / f"{ov_idx:02d}_{ov.name}",
                include_dirs=list(include_dirs) + [ov.root_dir],
                defines=ov.defines,
                extra_cflags=ov.cflags,
                arch=arch,
                abi=abi,
                clang=clang,
            )
            all_objs.extend(ov_objs)

        if all_objs:
            link_result = link_objects(
                all_objs,
                text_arena=text_arena,
                data_arena=data_arena,
                external_symbols=symbols,
            )

    linked_syms = link_result.symbols if link_result else {}
    exec_func_syms = link_result.exec_func_symbols if link_result else set()

    # Phase 3: Build all planned writes and validate arenas, protections, and overlaps atomically.
    planned_writes: List[Tuple[int, bytes, str]] = list(trampoline_writes)
    if link_result:
        for seg in link_result.segments:
            planned_writes.append((seg.va, seg.data, f"segment:{seg.name}"))

    applied_report: List[Dict[str, Any]] = []
    for ph in prepared_hooks:
        htype = ph["type"]
        if htype == "data_patch":
            planned_writes.append((ph["addr"], ph["patch"], f"data_patch:{ph['name']}"))
            applied_report.append({
                "overlay": ph["overlay"], "type": htype, "name": ph["name"],
                "addr": f"0x{ph['addr']:08x}", "size": len(ph["patch"]),
            })
            continue

        handler_name = ph["handler"]
        if handler_name not in linked_syms:
            raise PatchError(
                f"Hook '{ph['name']}': handler symbol '{handler_name}' not found in linked overlays"
            )
        if handler_name not in exec_func_syms:
            raise PatchError(
                f"Hook '{ph['name']}': handler symbol '{handler_name}' is not an executable function"
            )
        handler_va = linked_syms[handler_name]

        if htype == "table_hook":
            planned_writes.append(
                (ph["slot_va"], struct.pack("<I", handler_va), f"table_hook:{ph['name']}")
            )
            applied_report.append({
                "overlay": ph["overlay"], "type": htype, "name": ph["name"],
                "slot": f"0x{ph['slot_va']:08x}",
                "orig": f"0x{ph['orig_va']:08x}",
                "handler": f"{handler_name}@0x{handler_va:08x}",
            })

        elif htype == "callsite_hook":
            try:
                new_jal = encode_jal(1, ph["callsite_va"], handler_va)
            except ValueError as exc:
                raise PatchError(f"callsite_hook '{ph['name']}': {exc}") from exc
            planned_writes.append((ph["callsite_va"], new_jal, f"callsite_hook:{ph['name']}"))
            applied_report.append({
                "overlay": ph["overlay"], "type": htype, "name": ph["name"],
                "callsite": f"0x{ph['callsite_va']:08x}",
                "orig": f"0x{ph['orig_va']:08x}",
                "handler": f"{handler_name}@0x{handler_va:08x}",
            })

        elif htype == "func_hook":
            stub = _emit_jump(ph["target_va"], handler_va)
            covered = ph["covered"]
            if len(stub) > covered:
                raise PatchError(
                    f"func_hook '{ph['name']}': jump stub ({len(stub)}B) exceeds covered window ({covered}B)"
                )
            pad = encode_c_nop() * ((covered - len(stub)) // 2)
            planned_writes.append((ph["target_va"], stub + pad, f"func_hook:{ph['name']}"))
            entry_info: Dict[str, Any] = {
                "overlay": ph["overlay"], "type": htype, "name": ph["name"],
                "mode": ph["mode"],
                "target": f"0x{ph['target_va']:08x}",
                "covered_bytes": covered,
                "handler": f"{handler_name}@0x{handler_va:08x}",
            }
            if ph["trampoline_va"] is not None:
                entry_info["trampoline"] = f"0x{ph['trampoline_va']:08x}"
            applied_report.append(entry_info)

    # Verify allocated arena slices are currently zeroed in fw before any mutation.
    for arena in (text_arena, data_arena):
        if arena is not None and arena.used > 0:
            existing = fw.read(arena.start, arena.used)
            if any(existing):
                first_off = next(i for i, b in enumerate(existing) if b != 0)
                raise PatchError(
                    f"Arena '{arena.name}' slice [0x{arena.start:08x}, 0x{arena.cursor:08x}) "
                    f"is not zeroed (non-zero byte 0x{existing[first_off]:02x} at "
                    f"0x{arena.start + first_off:08x})"
                )

    # Validate protected ranges, region containment, and pairwise span overlaps before mutating fw.
    spans: List[Tuple[int, int, str]] = []
    for va, blob, label in planned_writes:
        _check_protected(va, len(blob), protected)
        reg = fw.find_region(va, len(blob))
        if reg.decomp_len != 0 or (reg.encrypted and reg.key_idx != 0):
            raise PatchError(f"Write '{label}' targets unsupported region r{reg.index}")
        spans.append((va, va + len(blob), label))

    spans.sort(key=lambda s: (s[0], s[1]))
    for (s0, e0, l0), (s1, e1, l1) in zip(spans, spans[1:]):
        if s1 < e0:
            raise PatchError(
                f"Overlapping writes: '{l0}' [0x{s0:08x}, 0x{e0:08x}) "
                f"and '{l1}' [0x{s1:08x}, 0x{e1:08x})"
            )

    # Phase 4: Commit all validated writes into fw.
    for va, blob, _label in planned_writes:
        fw.write(va, blob)

    arena_usage = link_result.arena_usage if link_result else {
        "text": {
            "start": text_arena.start, "cursor": text_arena.cursor,
            "end": text_arena.end, "used": text_arena.used, "capacity": text_arena.capacity,
        }
    }
    return {
        "profile": profile.get("profile"),
        "target": target,
        "mode": "overlay_patched",
        "overlays": [ov.name for ov in overlays],
        "hooks_applied": applied_report,
        "linked_symbols": {k: f"0x{v:08x}" for k, v in sorted(linked_syms.items())},
        "arena_usage": {
            k: {
                "start": f"0x{v['start']:08x}",
                "cursor": f"0x{v['cursor']:08x}",
                "end": f"0x{v['end']:08x}",
                "used": v["used"],
                "capacity": v["capacity"],
            }
            for k, v in arena_usage.items()
        },
    }
