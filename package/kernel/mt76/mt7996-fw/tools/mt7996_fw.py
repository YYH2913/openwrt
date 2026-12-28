#!/usr/bin/env python3
"""Command-line tool for MT7996 firmware container inspection, disassembly,
bit-exact parity builds, and C-overlay adaptation.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from andes_v5 import decode_stream
from container import RamFirmware, RamRegion, RomPatchFirmware, sha256_bytes
from patcher import OverlaySpec, apply_overlays


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as f:
            tmp_name = f.name
            f.write(data)
            f.flush()
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except BaseException:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        raise


def _write_text_atomic(path: Path, text: str) -> None:
    _write_bytes_atomic(path, text.encode("utf-8"))


def cmd_info(args: argparse.Namespace) -> int:
    path = Path(args.firmware)
    if args.rom_patch:
        rp = RomPatchFirmware.from_file(path)
        print(f"ROM Patch: {path}")
        print(f"  Size:     {path.stat().st_size} bytes")
        print(f"  SHA-256:  {rp.source_sha256}")
        print(f"  Sections: {len(rp.sections)}")
        for s in rp.sections:
            print(
                f"    s{s.index}: addr=0x{s.addr:08x} len=0x{s.length:06x} "
                f"aes={s.encrypted_aes} key=0x{s.sec_key_idx:08x}"
            )
        return 0

    fw = RamFirmware.from_file(path)
    print(f"RAM Firmware: {path}")
    print(f"  Chip/ECO:   0x{fw.chip_id:02x} / 0x{fw.eco_code:02x} (fmt=0x{fw.format_ver:02x}/0x{fw.format_flag:02x})")
    print(f"  Version:    {fw.fw_ver_str!r}  Build: {fw.build_date_str!r}")
    print(f"  Size:       {path.stat().st_size} bytes")
    print(f"  TrailerCRC: 0x{fw.crc:08x}")
    print(f"  SHA-256:    {fw.source_sha256}")
    print(f"  Metadata:   {len(fw.metadata)} bytes")
    print(f"  Regions:    {len(fw.regions)}")
    for r in fw.regions:
        if r.pda_crc is not None:
            ok = "ok" if r.verify_pda_footer() else "MISMATCH"
            pda_s = f"0x{r.pda_crc:08x} ({ok})"
        else:
            pda_s = "none"
        print(
            f"    r{r.index}: [0x{r.addr:08x}, 0x{r.end_addr:08x}) "
            f"dec=0x{len(r.payload):06x} raw=0x{r.length:06x} "
            f"feat=0x{r.feature_set:02x} enc={int(r.encrypted)} pda_misr={pda_s}"
        )
    return 0


def cmd_parity_check(args: argparse.Namespace) -> int:
    path = Path(args.firmware)
    if args.rom_patch:
        rp = RomPatchFirmware.from_file(path)
        repacked = rp.to_bytes()
        ok = sha256_bytes(repacked) == rp.source_sha256
        print(f"{path.name}: bit_exact={ok} sha256={sha256_bytes(repacked)}")
        return 0 if ok else 1

    fw = RamFirmware.from_file(path)
    _, rep = fw.to_bytes()
    print(
        f"{path.name}: bit_exact={rep['bit_exact_with_source']} "
        f"size={rep['size']} crc={rep['trailer_crc32']} sha256={rep['sha256']}"
    )
    return 0 if rep["bit_exact_with_source"] else 1


def cmd_unpack(args: argparse.Namespace) -> int:
    fw = RamFirmware.from_file(args.firmware)
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    (out / "metadata.bin").write_bytes(fw.metadata)

    manifest = {
        "chip_id": fw.chip_id,
        "eco_code": fw.eco_code,
        "format_ver": fw.format_ver,
        "format_flag": fw.format_flag,
        "rsv_trailer": fw.rsv_trailer.hex(),
        "fw_ver": fw.fw_ver.hex(),
        "build_date": fw.build_date.hex(),
        "source_sha256": fw.source_sha256,
        "regions": [],
    }
    for r in fw.regions:
        fname = f"region_{r.index}_0x{r.addr:08x}.bin"
        (out / fname).write_bytes(bytes(r.payload))
        manifest["regions"].append({
            "index": r.index,
            "file": fname,
            "addr": f"0x{r.addr:08x}",
            "length": r.length,
            "feature_set": r.feature_set,
            "decomp_crc": r.decomp_crc,
            "decomp_len": r.decomp_len,
            "decomp_blk_sz": r.decomp_blk_sz,
            "rsv0": r.rsv0,
            "tail_hdr_extra": r.tail_hdr_extra.hex(),
            "pda_footer": r.pda_footer.hex(),
            "original_payload_sha256": r.original_payload_sha256,
        })
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Unpacked {len(fw.regions)} regions to {out}")
    return 0


def cmd_repack(args: argparse.Namespace) -> int:
    in_dir = Path(args.input_dir)
    manifest = json.loads((in_dir / "manifest.json").read_text(encoding="utf-8"))
    metadata = (in_dir / "metadata.bin").read_bytes()

    regions: List[RamRegion] = []
    for rm in manifest["regions"]:
        payload = bytearray((in_dir / rm["file"]).read_bytes())
        regions.append(
            RamRegion(
                index=rm["index"],
                addr=int(rm["addr"], 0),
                length=rm["length"],
                feature_set=rm["feature_set"],
                decomp_crc=rm["decomp_crc"],
                decomp_len=rm["decomp_len"],
                decomp_blk_sz=rm["decomp_blk_sz"],
                rsv0=rm["rsv0"],
                tail_hdr_extra=bytes.fromhex(rm["tail_hdr_extra"]),
                payload=payload,
                pda_footer=bytes.fromhex(rm["pda_footer"]),
                original_payload_sha256=rm["original_payload_sha256"],
            )
        )

    fw = RamFirmware(
        chip_id=manifest["chip_id"],
        eco_code=manifest["eco_code"],
        format_ver=manifest["format_ver"],
        format_flag=manifest["format_flag"],
        rsv_trailer=bytes.fromhex(manifest["rsv_trailer"]),
        fw_ver=bytes.fromhex(manifest["fw_ver"]),
        build_date=bytes.fromhex(manifest["build_date"]),
        crc=0,
        metadata=metadata,
        regions=regions,
        source_sha256=manifest.get("source_sha256", ""),
    )
    blob, rep = fw.to_bytes()
    _write_bytes_atomic(Path(args.output), blob)
    print(json.dumps(rep, indent=2))
    return 0


def cmd_disasm(args: argparse.Namespace) -> int:
    fw = RamFirmware.from_file(args.firmware)
    va = int(args.va, 0)
    gp = int(args.gp, 0) if args.gp else None
    reg = fw.find_region(va, 2)
    avail = reg.end_addr - va
    nbytes = min(args.bytes, avail) if args.bytes else min(args.count * 4, avail)
    data = reg.read(va, nbytes)
    insns = decode_stream(data, va, gp_base=gp, max_insns=None if args.bytes else args.count)
    for ins in insns:
        print(ins.format())
    return 0


def cmd_verify_isa(args: argparse.Namespace) -> int:
    fw = RamFirmware.from_file(args.firmware)
    profile = json.loads(Path(args.profile).read_text(encoding="utf-8"))
    img = profile["images"][args.target]
    gp = int(img["gp_base"], 0) if img.get("gp_base") else None

    total_insns = 0
    total_nds = 0
    total_unk_nz = 0
    for cr in img.get("code_ranges", []):
        start = int(cr["start"], 0)
        end = int(cr["end"], 0)
        data = fw.read(start, end - start)
        insns = decode_stream(data, start, gp_base=gp)
        nds = sum(1 for i in insns if i.mnemonic.startswith("nds."))
        unk_nz = [i for i in insns if i.is_unknown and i.raw != 0]
        total_insns += len(insns)
        total_nds += nds
        total_unk_nz += len(unk_nz)
        print(
            f"{cr['name']} [0x{start:08x}..0x{end:08x}): "
            f"insns={len(insns)} andes_v5={nds} unknown_nonzero={len(unk_nz)}"
        )
        for u in unk_nz[:5]:
            print("  UNKNOWN:", u.format())
    print(f"TOTAL: insns={total_insns} andes_v5={total_nds} unknown_nonzero={total_unk_nz}")
    return 0 if total_unk_nz == 0 else 1


def cmd_build(args: argparse.Namespace) -> int:
    in_path = Path(args.input)
    out_path = Path(args.output)
    profile = json.loads(Path(args.profile).read_text(encoding="utf-8"))

    fw = RamFirmware.from_file(in_path)
    overlays: List[OverlaySpec] = []
    if args.overlays:
        for raw_item in args.overlays.split(","):
            item = raw_item.strip()
            if not item:
                continue
            p = Path(item)
            if not p.exists() and args.overlay_root:
                p = Path(args.overlay_root) / item
            overlays.append(OverlaySpec.load(p))

    include_dirs = [Path(d) for d in (args.include_dir or [])]
    patch_report = apply_overlays(
        fw,
        profile,
        args.target,
        overlays,
        include_dirs=include_dirs,
        clang=args.clang,
        strict_profile=not args.no_strict_profile,
    )

    blob, pack_report = fw.to_bytes()

    if not overlays and not pack_report["bit_exact_with_source"]:
        raise SystemExit("ERROR: baseline parity build did not match source SHA-256 bit-for-bit")

    _write_bytes_atomic(out_path, blob)

    full_report = {
        "input": str(in_path),
        "output": str(out_path),
        "patch": patch_report,
        "container": pack_report,
    }
    if args.manifest_out:
        _write_text_atomic(Path(args.manifest_out), json.dumps(full_report, indent=2) + "\n")

    if not args.quiet:
        mode = patch_report["mode"]
        print(
            f"[mt7996-fw] {args.target} ({mode}): {out_path.name} "
            f"sha256={pack_report['sha256'][:16]}... "
            f"bit_exact={pack_report['bit_exact_with_source']} "
            f"mod_regions={pack_report['modified_regions']}"
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mt7996_fw.py", description="MT7996 firmware adaptation toolkit")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_info = sub.add_parser("info", help="Inspect firmware container header, regions, and PDA MISR")
    p_info.add_argument("firmware")
    p_info.add_argument("--rom-patch", action="store_true")
    p_info.set_defaults(func=cmd_info)

    p_par = sub.add_parser("parity-check", help="Verify bit-exact unpack/repack SHA-256 parity")
    p_par.add_argument("firmware")
    p_par.add_argument("--rom-patch", action="store_true")
    p_par.set_defaults(func=cmd_parity_check)

    p_un = sub.add_parser("unpack", help="Decrypt and unpack firmware regions")
    p_un.add_argument("firmware")
    p_un.add_argument("-o", "--output", required=True)
    p_un.set_defaults(func=cmd_unpack)

    p_re = sub.add_parser("repack", help="Repack an unpacked firmware directory with exact PDA MISR")
    p_re.add_argument("input_dir")
    p_re.add_argument("-o", "--output", required=True)
    p_re.set_defaults(func=cmd_repack)

    p_dis = sub.add_parser("disasm", help="Disassemble RV32IMAC + AndesCore V5 instructions")
    p_dis.add_argument("firmware")
    p_dis.add_argument("--va", required=True)
    p_dis.add_argument("--count", type=int, default=32)
    p_dis.add_argument("--bytes", type=int)
    p_dis.add_argument("--gp", help="GP base register value (e.g. 0x10216800 for WA)")
    p_dis.set_defaults(func=cmd_disasm)

    p_isa = sub.add_parser("verify-isa", help="Verify complete AndesCore V5 decode on profile code ranges")
    p_isa.add_argument("firmware")
    p_isa.add_argument("--profile", required=True)
    p_isa.add_argument("--target", choices=["wm", "wa"], required=True)
    p_isa.set_defaults(func=cmd_verify_isa)

    p_bld = sub.add_parser("build", help="Build stock-parity or C-overlay adapted firmware")
    p_bld.add_argument("--input", required=True)
    p_bld.add_argument("--output", required=True)
    p_bld.add_argument("--profile", required=True)
    p_bld.add_argument("--target", choices=["wm", "wa"], required=True)
    p_bld.add_argument("--overlays", default="", help="Comma-separated overlay names or paths")
    p_bld.add_argument("--overlay-root", help="Base directory for short overlay names")
    p_bld.add_argument("--include-dir", action="append", help="Extra C include directory")
    p_bld.add_argument("--clang", default="clang")
    p_bld.add_argument("--no-strict-profile", action="store_true")
    p_bld.add_argument("--manifest-out", help="Write JSON build manifest to this path")
    p_bld.add_argument("-q", "--quiet", action="store_true")
    p_bld.set_defaults(func=cmd_build)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
