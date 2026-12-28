#!/usr/bin/env python3
"""RV32IMAC + AndesCore V5 (ndsv5) instruction decoder, encoder, and site analyzer.

Covers 100% of instructions emitted by MediaTek's MT7996 toolchain
(`GCC: (2020-09-02_nds32le-elf-mculib-v5-532904c2315e) 7.4.0`):
  - Standard RV32IMAC (32-bit and 16-bit RVC; FP opcodes decoded if encountered)
  - XAndesPerf (opcode 0x5b): nds.lea.{h,w,d}, nds.ffb, nds.bfoz, nds.bfos,
    nds.beqc, nds.bnec, nds.bbc, nds.bbs
  - XAndesV5 GP-relative (opcodes 0x0b & 0x2b): nds.addigp, nds.lb{u}gp,
    nds.sbgp, nds.lh{u}gp, nds.shgp, nds.lwgp, nds.swgp
  - Andes compressed prologue/epilogue (16-bit quadrant 0, 0x9xxx):
    nds.push (op=2) and nds.popret (op=1)
"""

from __future__ import annotations

from dataclasses import dataclass
import struct
from typing import List, Optional, Tuple

MASK32 = 0xFFFFFFFF

REGS = (
    "zero", "ra", "sp", "gp", "tp", "t0", "t1", "t2",
    "s0", "s1", "a0", "a1", "a2", "a3", "a4", "a5",
    "a6", "a7", "s2", "s3", "s4", "s5", "s6", "s7",
    "s8", "s9", "s10", "s11", "t3", "t4", "t5", "t6",
)

FREGS = (
    "ft0", "ft1", "ft2", "ft3", "ft4", "ft5", "ft6", "ft7",
    "fs0", "fs1", "fa0", "fa1", "fa2", "fa3", "fa4", "fa5",
    "fa6", "fa7", "fs2", "fs3", "fs4", "fs5", "fs6", "fs7",
    "fs8", "fs9", "fs10", "fs11", "ft8", "ft9", "ft10", "ft11",
)

# Andes 16-bit compressed PUSH/POPRET register lists by rlist[2:0]
ANDES_PUSH_RLIST = (
    ("ra",),
    ("ra", "s0"),
    ("ra", "s0", "s1"),
    ("ra", "s0", "s1", "s2"),
    ("ra", "s0", "s1", "s2", "s3"),
    ("ra", "s0", "s1", "s2", "s3", "s4", "s5"),
    ("ra", "s0", "s1", "s2", "s3", "s4", "s5", "s6", "s7", "s8"),
    ("ra", "s0", "s1", "s2", "s3", "s4", "s5", "s6", "s7", "s8", "s9", "s10", "s11"),
)

ANDES_PUSH_RLIST_FMT = (
    "{ra}",
    "{ra, s0}",
    "{ra, s0-s1}",
    "{ra, s0-s2}",
    "{ra, s0-s3}",
    "{ra, s0-s5}",
    "{ra, s0-s8}",
    "{ra, s0-s11}",
)


def sx(val: int, bits: int) -> int:
    sign = 1 << (bits - 1)
    return val - (1 << bits) if (val & sign) else val


def _gpr(r: int) -> Optional[int]:
    return r if r != 0 else None


@dataclass(frozen=True)
class Instruction:
    addr: int
    size: int
    raw: int
    mnemonic: str
    operands: str
    target: Optional[int] = None
    gp_target: Optional[int] = None
    is_pc_relative: bool = False
    is_branch: bool = False
    is_call: bool = False
    is_ret: bool = False
    is_push: bool = False
    is_popret: bool = False
    is_unknown: bool = False
    rd: Optional[int] = None
    is_uncond_jump: bool = False
    is_indirect_jump: bool = False
    is_trap: bool = False

    def format(self) -> str:
        raw_s = f"{self.raw:04x}    " if self.size == 2 else f"{self.raw:08x}"
        body = f"{self.mnemonic:<12s} {self.operands}".rstrip()
        extra = f"  # gp->0x{self.gp_target:08x}" if self.gp_target is not None else ""
        return f"0x{self.addr:08x}: {raw_s}  {body}{extra}"


# ---- Standard RVC (16-bit) + Andes compressed PUSH/POPRET ----

def decode_16(h: int, addr: int) -> Instruction:
    q = h & 3
    f3 = (h >> 13) & 7
    rdp = ((h >> 2) & 7) + 8
    rs1p = ((h >> 7) & 7) + 8
    rd = (h >> 7) & 0x1F
    rs2 = (h >> 2) & 0x1F

    if q == 0:
        if f3 == 0:
            nz = (
                (((h >> 11) & 3) << 4)
                | (((h >> 7) & 0xF) << 6)
                | (((h >> 6) & 1) << 2)
                | (((h >> 5) & 1) << 3)
            )
            if nz == 0:
                return Instruction(addr, 2, h, "c.unimp", "", is_unknown=True)
            return Instruction(addr, 2, h, "c.addi4spn", f"{REGS[rdp]}, sp, {nz}", rd=rdp)
        if f3 == 2:
            imm = (((h >> 10) & 7) << 3) | (((h >> 6) & 1) << 2) | (((h >> 5) & 1) << 6)
            return Instruction(addr, 2, h, "c.lw", f"{REGS[rdp]}, {imm}({REGS[rs1p]})", rd=rdp)
        if f3 == 6:
            imm = (((h >> 10) & 7) << 3) | (((h >> 6) & 1) << 2) | (((h >> 5) & 1) << 6)
            return Instruction(addr, 2, h, "c.sw", f"{REGS[rdp]}, {imm}({REGS[rs1p]})")
        if f3 in (1, 3, 5, 7):
            if f3 in (1, 5):  # c.fld / c.fsd
                imm = (((h >> 10) & 7) << 3) | (((h >> 5) & 3) << 6)
            else:  # c.flw / c.fsw
                imm = (((h >> 10) & 7) << 3) | (((h >> 6) & 1) << 2) | (((h >> 5) & 1) << 6)
            mn = {1: "c.fld", 3: "c.flw", 5: "c.fsd", 7: "c.fsw"}[f3]
            return Instruction(addr, 2, h, mn, f"{FREGS[rdp]}, {imm}({REGS[rs1p]})")
        if f3 == 4 and ((h >> 10) & 7) == 4:
            # Andes compressed prologue/epilogue: bits[15:10] = 0b100100, bits[1:0] = 0b00
            rlist = (h >> 7) & 7
            op = (h >> 5) & 3
            spimm = ((h >> 2) & 7) * 16
            regs_str = ANDES_PUSH_RLIST_FMT[rlist]
            if op == 2:
                return Instruction(addr, 2, h, "nds.push", f"{regs_str}, -{spimm}", is_push=True)
            if op == 1:
                return Instruction(addr, 2, h, "nds.popret", f"{regs_str}, {spimm}", is_ret=True, is_popret=True)
        return Instruction(addr, 2, h, "c.unk_q0", f"0x{h:04x}", is_unknown=True)

    if q == 1:
        if f3 == 0:
            imm = sx((((h >> 12) & 1) << 5) | ((h >> 2) & 0x1F), 6)
            if rd == 0 and imm == 0:
                return Instruction(addr, 2, h, "c.nop", "")
            return Instruction(addr, 2, h, "c.addi", f"{REGS[rd]}, {imm}", rd=_gpr(rd))
        if f3 == 2:
            imm = sx((((h >> 12) & 1) << 5) | ((h >> 2) & 0x1F), 6)
            return Instruction(addr, 2, h, "c.li", f"{REGS[rd]}, {imm}", rd=_gpr(rd))
        if f3 == 3:
            if rd == 2:
                nz = (
                    (((h >> 12) & 1) << 9)
                    | (((h >> 6) & 1) << 4)
                    | (((h >> 5) & 1) << 6)
                    | (((h >> 3) & 3) << 7)
                    | (((h >> 2) & 1) << 5)
                )
                return Instruction(addr, 2, h, "c.addi16sp", f"sp, {sx(nz, 10)}", rd=2)
            imm = sx((((h >> 12) & 1) << 5) | ((h >> 2) & 0x1F), 6)
            return Instruction(addr, 2, h, "c.lui", f"{REGS[rd]}, 0x{imm & 0xFFFFF:x}", rd=_gpr(rd))
        if f3 in (1, 5):
            off = (
                (((h >> 12) & 1) << 11)
                | (((h >> 11) & 1) << 4)
                | (((h >> 9) & 3) << 8)
                | (((h >> 8) & 1) << 10)
                | (((h >> 7) & 1) << 6)
                | (((h >> 6) & 1) << 7)
                | (((h >> 3) & 7) << 1)
                | (((h >> 2) & 1) << 5)
            )
            tgt = (addr + sx(off, 12)) & MASK32
            is_call = f3 == 1
            return Instruction(
                addr, 2, h, "c.jal" if is_call else "c.j", f"0x{tgt:08x}",
                target=tgt, is_pc_relative=True, is_branch=not is_call, is_call=is_call,
                rd=(1 if is_call else None), is_uncond_jump=not is_call,
            )
        if f3 == 4:
            sub = (h >> 10) & 3
            imm = (((h >> 12) & 1) << 5) | ((h >> 2) & 0x1F)
            if sub == 0:
                return Instruction(addr, 2, h, "c.srli", f"{REGS[rs1p]}, {imm & 0x3F}", rd=rs1p)
            if sub == 1:
                return Instruction(addr, 2, h, "c.srai", f"{REGS[rs1p]}, {imm & 0x3F}", rd=rs1p)
            if sub == 2:
                return Instruction(addr, 2, h, "c.andi", f"{REGS[rs1p]}, {sx(imm, 6)}", rd=rs1p)
            r2p = ((h >> 2) & 7) + 8
            hi12 = (h >> 12) & 1
            sel = (h >> 5) & 3
            mn = {(0, 0): "c.sub", (0, 1): "c.xor", (0, 2): "c.or", (0, 3): "c.and"}.get((hi12, sel))
            if mn:
                return Instruction(addr, 2, h, mn, f"{REGS[rs1p]}, {REGS[r2p]}", rd=rs1p)
            return Instruction(addr, 2, h, "c.unk_q1", f"0x{h:04x}", is_unknown=True)
        if f3 in (6, 7):
            off = (
                (((h >> 12) & 1) << 8)
                | (((h >> 10) & 3) << 3)
                | (((h >> 5) & 3) << 6)
                | (((h >> 3) & 3) << 1)
                | (((h >> 2) & 1) << 5)
            )
            tgt = (addr + sx(off, 9)) & MASK32
            return Instruction(
                addr, 2, h, "c.beqz" if f3 == 6 else "c.bnez", f"{REGS[rs1p]}, 0x{tgt:08x}",
                target=tgt, is_pc_relative=True, is_branch=True,
            )
        return Instruction(addr, 2, h, "c.unk_q1", f"0x{h:04x}", is_unknown=True)

    # q == 2
    if f3 == 0:
        imm = (((h >> 12) & 1) << 5) | ((h >> 2) & 0x1F)
        return Instruction(addr, 2, h, "c.slli", f"{REGS[rd]}, {imm & 0x3F}", rd=_gpr(rd))
    if f3 == 2:
        imm = (((h >> 12) & 1) << 5) | (((h >> 4) & 7) << 2) | (((h >> 2) & 3) << 6)
        return Instruction(addr, 2, h, "c.lwsp", f"{REGS[rd]}, {imm}(sp)", rd=_gpr(rd))
    if f3 == 6:
        imm = (((h >> 9) & 0xF) << 2) | (((h >> 7) & 3) << 6)
        return Instruction(addr, 2, h, "c.swsp", f"{REGS[rs2]}, {imm}(sp)")
    if f3 in (1, 3, 5, 7):
        if f3 == 1:
            imm = (((h >> 12) & 1) << 5) | (((h >> 5) & 3) << 3) | (((h >> 2) & 7) << 6)
            return Instruction(addr, 2, h, "c.fldsp", f"{FREGS[rd]}, {imm}(sp)")
        if f3 == 3:
            imm = (((h >> 12) & 1) << 5) | (((h >> 4) & 7) << 2) | (((h >> 2) & 3) << 6)
            return Instruction(addr, 2, h, "c.flwsp", f"{FREGS[rd]}, {imm}(sp)")
        if f3 == 5:
            imm = (((h >> 10) & 7) << 3) | (((h >> 7) & 7) << 6)
            return Instruction(addr, 2, h, "c.fsdsp", f"{FREGS[rs2]}, {imm}(sp)")
        imm = (((h >> 9) & 0xF) << 2) | (((h >> 7) & 3) << 6)
        return Instruction(addr, 2, h, "c.fswsp", f"{FREGS[rs2]}, {imm}(sp)")
    if f3 == 4:
        bit12 = (h >> 12) & 1
        if bit12 == 0:
            if rs2 == 0:
                if rd == 0:
                    return Instruction(addr, 2, h, "c.unk_q2", f"0x{h:04x}", is_unknown=True)
                return Instruction(addr, 2, h, "c.jr", REGS[rd], is_ret=(rd == 1), is_indirect_jump=True)
            return Instruction(addr, 2, h, "c.mv", f"{REGS[rd]}, {REGS[rs2]}", rd=_gpr(rd))
        if rs2 == 0:
            if rd == 0:
                return Instruction(addr, 2, h, "c.ebreak", "", is_trap=True)
            return Instruction(addr, 2, h, "c.jalr", REGS[rd], is_call=True, rd=1)
        return Instruction(addr, 2, h, "c.add", f"{REGS[rd]}, {REGS[rs2]}", rd=_gpr(rd))
    return Instruction(addr, 2, h, "c.unk_q2", f"0x{h:04x}", is_unknown=True)


# ---- AndesCore V5 32-bit extensions (0x5b, 0x0b, 0x2b) ----

def _decode_andes_custom2(w: int, addr: int) -> Instruction:
    """Decode XAndesPerf (opcode 0x5b)."""
    f3 = (w >> 12) & 7
    rd = (w >> 7) & 0x1F
    rs1 = (w >> 15) & 0x1F
    rs2 = (w >> 20) & 0x1F
    f7 = (w >> 25) & 0x7F

    if f3 == 0:
        lea_map = {0x05: "nds.lea.h", 0x06: "nds.lea.w", 0x07: "nds.lea.d", 0x10: "nds.ffb"}
        mn = lea_map.get(f7)
        if mn:
            return Instruction(addr, 4, w, mn, f"{REGS[rd]}, {REGS[rs1]}, {REGS[rs2]}", rd=_gpr(rd))
        return Instruction(addr, 4, w, "nds.unk5b", f"0x{w:08x}", is_unknown=True)

    if f3 in (2, 3):
        msb = (w >> 26) & 0x3F
        lsb = (w >> 20) & 0x3F
        mn = "nds.bfoz" if f3 == 2 else "nds.bfos"
        return Instruction(addr, 4, w, mn, f"{REGS[rd]}, {REGS[rs1]}, {msb}, {lsb}", rd=_gpr(rd))

    if f3 in (5, 6, 7):
        off = sx(
            (((w >> 31) & 1) << 10)
            | (((w >> 25) & 0x1F) << 5)
            | (((w >> 8) & 0xF) << 1),
            11,
        )
        tgt = (addr + off) & MASK32
        if f3 in (5, 6):
            cimm7 = (((w >> 30) & 1) << 6) | (((w >> 7) & 1) << 5) | ((w >> 20) & 0x1F)
            mn = "nds.beqc" if f3 == 5 else "nds.bnec"
            return Instruction(
                addr, 4, w, mn, f"{REGS[rs1]}, {cimm7}, 0x{tgt:08x}",
                target=tgt, is_pc_relative=True, is_branch=True,
            )
        cimm6 = (((w >> 7) & 1) << 5) | ((w >> 20) & 0x1F)
        mn = "nds.bbs" if ((w >> 30) & 1) else "nds.bbc"
        return Instruction(
            addr, 4, w, mn, f"{REGS[rs1]}, {cimm6}, 0x{tgt:08x}",
            target=tgt, is_pc_relative=True, is_branch=True,
        )

    return Instruction(addr, 4, w, "nds.unk5b", f"0x{w:08x}", is_unknown=True)


def _decode_andes_gp_custom0(w: int, addr: int, gp_base: Optional[int]) -> Instruction:
    """Decode XAndesV5 GP-relative byte load/store & addigp (opcode 0x0b)."""
    sub = (w >> 12) & 3
    if sub == 3:  # nds.sbgp
        rs2 = (w >> 20) & 0x1F
        imm = sx(
            (((w >> 31) & 1) << 17)
            | (((w >> 15) & 3) << 15)
            | (((w >> 17) & 7) << 12)
            | (((w >> 7) & 1) << 11)
            | (((w >> 25) & 0x3F) << 5)
            | (((w >> 8) & 0xF) << 1)
            | ((w >> 14) & 1),
            18,
        )
        gp_tgt = ((gp_base + imm) & MASK32) if gp_base is not None else None
        return Instruction(addr, 4, w, "nds.sbgp", f"{REGS[rs2]}, {imm}(gp)", gp_target=gp_tgt)

    rd = (w >> 7) & 0x1F
    imm = sx(
        (((w >> 31) & 1) << 17)
        | (((w >> 15) & 3) << 15)
        | (((w >> 17) & 7) << 12)
        | (((w >> 20) & 1) << 11)
        | (((w >> 21) & 0x3FF) << 1)
        | ((w >> 14) & 1),
        18,
    )
    gp_tgt = ((gp_base + imm) & MASK32) if gp_base is not None else None
    if sub == 1:
        return Instruction(addr, 4, w, "nds.addigp", f"{REGS[rd]}, {imm}", gp_target=gp_tgt, rd=_gpr(rd))
    mn = "nds.lbgp" if sub == 0 else "nds.lbugp"
    return Instruction(addr, 4, w, mn, f"{REGS[rd]}, {imm}(gp)", gp_target=gp_tgt, rd=_gpr(rd))


def _decode_andes_gp_custom1(w: int, addr: int, gp_base: Optional[int]) -> Instruction:
    """Decode XAndesV5 GP-relative halfword & word load/store (opcode 0x2b)."""
    f3 = (w >> 12) & 7
    if f3 in (1, 5):  # nds.lhgp / nds.lhugp
        rd = (w >> 7) & 0x1F
        imm = sx(
            (((w >> 31) & 1) << 17)
            | (((w >> 15) & 3) << 15)
            | (((w >> 17) & 7) << 12)
            | (((w >> 20) & 1) << 11)
            | (((w >> 21) & 0x3FF) << 1),
            18,
        )
        gp_tgt = ((gp_base + imm) & MASK32) if gp_base is not None else None
        mn = "nds.lhgp" if f3 == 1 else "nds.lhugp"
        return Instruction(addr, 4, w, mn, f"{REGS[rd]}, {imm}(gp)", gp_target=gp_tgt, rd=_gpr(rd))

    if f3 == 0:  # nds.shgp
        rs2 = (w >> 20) & 0x1F
        imm = sx(
            (((w >> 31) & 1) << 17)
            | (((w >> 15) & 3) << 15)
            | (((w >> 17) & 7) << 12)
            | (((w >> 7) & 1) << 11)
            | (((w >> 25) & 0x3F) << 5)
            | (((w >> 8) & 0xF) << 1),
            18,
        )
        gp_tgt = ((gp_base + imm) & MASK32) if gp_base is not None else None
        return Instruction(addr, 4, w, "nds.shgp", f"{REGS[rs2]}, {imm}(gp)", gp_target=gp_tgt)

    if f3 == 2:  # nds.lwgp
        rd = (w >> 7) & 0x1F
        imm = sx(
            (((w >> 31) & 1) << 18)
            | (((w >> 21) & 1) << 17)
            | (((w >> 15) & 3) << 15)
            | (((w >> 17) & 7) << 12)
            | (((w >> 20) & 1) << 11)
            | (((w >> 22) & 0x1FF) << 2),
            19,
        )
        gp_tgt = ((gp_base + imm) & MASK32) if gp_base is not None else None
        return Instruction(addr, 4, w, "nds.lwgp", f"{REGS[rd]}, {imm}(gp)", gp_target=gp_tgt, rd=_gpr(rd))

    if f3 == 4:  # nds.swgp
        rs2 = (w >> 20) & 0x1F
        imm = sx(
            (((w >> 31) & 1) << 18)
            | (((w >> 8) & 1) << 17)
            | (((w >> 15) & 3) << 15)
            | (((w >> 17) & 7) << 12)
            | (((w >> 7) & 1) << 11)
            | (((w >> 25) & 0x3F) << 5)
            | (((w >> 9) & 7) << 2),
            19,
        )
        gp_tgt = ((gp_base + imm) & MASK32) if gp_base is not None else None
        return Instruction(addr, 4, w, "nds.swgp", f"{REGS[rs2]}, {imm}(gp)", gp_target=gp_tgt)

    return Instruction(addr, 4, w, "nds.unk2b", f"0x{w:08x}", is_unknown=True)


# ---- Standard RV32IMAF 32-bit decoder ----

_ALU_BASE = {
    (0x00, 0): "add", (0x20, 0): "sub", (0x00, 1): "sll", (0x00, 2): "slt",
    (0x00, 3): "sltu", (0x00, 4): "xor", (0x00, 5): "srl", (0x20, 5): "sra",
    (0x00, 6): "or", (0x00, 7): "and",
    (0x01, 0): "mul", (0x01, 1): "mulh", (0x01, 2): "mulhsu", (0x01, 3): "mulhu",
    (0x01, 4): "div", (0x01, 5): "divu", (0x01, 6): "rem", (0x01, 7): "remu",
}
_ALUI = {0: "addi", 1: "slli", 2: "slti", 3: "sltiu", 4: "xori", 6: "ori", 7: "andi"}
_LOAD = {0: "lb", 1: "lh", 2: "lw", 4: "lbu", 5: "lhu"}
_STORE = {0: "sb", 1: "sh", 2: "sw"}
_BRANCH = {0: "beq", 1: "bne", 4: "blt", 5: "bge", 6: "bltu", 7: "bgeu"}
_AMO = {
    0x02: "lr.w", 0x03: "sc.w", 0x01: "amoswap.w", 0x00: "amoadd.w",
    0x04: "amoxor.w", 0x0C: "amoand.w", 0x08: "amoor.w",
    0x10: "amomin.w", 0x14: "amomax.w", 0x18: "amominu.w", 0x1C: "amomaxu.w",
}


def decode_32(w: int, addr: int, gp_base: Optional[int] = None) -> Instruction:
    op = w & 0x7F
    rd = (w >> 7) & 0x1F
    f3 = (w >> 12) & 7
    rs1 = (w >> 15) & 0x1F
    rs2 = (w >> 20) & 0x1F
    f7 = (w >> 25) & 0x7F

    if op == 0x5B:
        return _decode_andes_custom2(w, addr)
    if op == 0x0B:
        return _decode_andes_gp_custom0(w, addr, gp_base)
    if op == 0x2B:
        return _decode_andes_gp_custom1(w, addr, gp_base)

    if op == 0x37:
        return Instruction(addr, 4, w, "lui", f"{REGS[rd]}, 0x{(w >> 12) & 0xFFFFF:x}", rd=_gpr(rd))
    if op == 0x17:
        return Instruction(
            addr, 4, w, "auipc", f"{REGS[rd]}, 0x{(w >> 12) & 0xFFFFF:x}",
            is_pc_relative=True, rd=_gpr(rd),
        )
    if op == 0x6F:
        imm = sx(
            (((w >> 31) & 1) << 20)
            | (((w >> 21) & 0x3FF) << 1)
            | (((w >> 20) & 1) << 11)
            | (((w >> 12) & 0xFF) << 12),
            21,
        )
        tgt = (addr + imm) & MASK32
        ops = f"0x{tgt:08x}" if rd in (0, 1) else f"{REGS[rd]}, 0x{tgt:08x}"
        mn = "j" if rd == 0 else "jal"
        return Instruction(
            addr, 4, w, mn, ops, target=tgt, is_pc_relative=True,
            is_branch=(rd == 0), is_call=(rd == 1),
            rd=_gpr(rd), is_uncond_jump=(rd == 0),
        )
    if op == 0x67 and f3 == 0:
        imm = sx((w >> 20) & 0xFFF, 12)
        is_ret = rd == 0 and rs1 == 1 and imm == 0
        is_call = rd == 1
        return Instruction(
            addr, 4, w, "ret" if is_ret else "jalr",
            "" if is_ret else f"{REGS[rd]}, {imm}({REGS[rs1]})",
            is_call=is_call, is_ret=is_ret,
            rd=_gpr(rd), is_indirect_jump=True,
        )
    if op == 0x63:
        mn = _BRANCH.get(f3)
        if mn:
            imm = sx(
                (((w >> 31) & 1) << 12)
                | (((w >> 7) & 1) << 11)
                | (((w >> 25) & 0x3F) << 5)
                | (((w >> 8) & 0xF) << 1),
                13,
            )
            tgt = (addr + imm) & MASK32
            return Instruction(
                addr, 4, w, mn, f"{REGS[rs1]}, {REGS[rs2]}, 0x{tgt:08x}",
                target=tgt, is_pc_relative=True, is_branch=True,
            )
    if op == 0x03:
        mn = _LOAD.get(f3)
        if mn:
            imm = sx((w >> 20) & 0xFFF, 12)
            return Instruction(addr, 4, w, mn, f"{REGS[rd]}, {imm}({REGS[rs1]})", rd=_gpr(rd))
    if op == 0x23:
        mn = _STORE.get(f3)
        if mn:
            imm = sx((((w >> 25) & 0x7F) << 5) | ((w >> 7) & 0x1F), 12)
            return Instruction(addr, 4, w, mn, f"{REGS[rs2]}, {imm}({REGS[rs1]})")
    if op == 0x13:
        if f3 == 5:
            sh = rs2
            if f7 == 0x00:
                return Instruction(addr, 4, w, "srli", f"{REGS[rd]}, {REGS[rs1]}, {sh}", rd=_gpr(rd))
            if f7 == 0x20:
                return Instruction(addr, 4, w, "srai", f"{REGS[rd]}, {REGS[rs1]}, {sh}", rd=_gpr(rd))
        elif f3 == 1 and f7 == 0x00:
            return Instruction(addr, 4, w, "slli", f"{REGS[rd]}, {REGS[rs1]}, {rs2}", rd=_gpr(rd))
        elif f3 in _ALUI and f3 != 1:
            imm = sx((w >> 20) & 0xFFF, 12)
            return Instruction(addr, 4, w, _ALUI[f3], f"{REGS[rd]}, {REGS[rs1]}, {imm}", rd=_gpr(rd))
    if op == 0x33:
        mn = _ALU_BASE.get((f7, f3))
        if mn:
            return Instruction(addr, 4, w, mn, f"{REGS[rd]}, {REGS[rs1]}, {REGS[rs2]}", rd=_gpr(rd))
    if op == 0x73:
        csr = (w >> 20) & 0xFFF
        if f3 == 0 and rd == 0 and rs1 == 0:
            sys_map = {0x000: "ecall", 0x001: "ebreak", 0x102: "sret", 0x302: "mret", 0x105: "wfi"}
            if csr in sys_map:
                return Instruction(
                    addr, 4, w, sys_map[csr], "",
                    is_ret=(csr in (0x102, 0x302)),
                    is_trap=(csr in (0x000, 0x001)),
                )
        if f3 in (1, 2, 3):
            mn = {1: "csrrw", 2: "csrrs", 3: "csrrc"}[f3]
            return Instruction(addr, 4, w, mn, f"{REGS[rd]}, 0x{csr:03x}, {REGS[rs1]}", rd=_gpr(rd))
        if f3 in (5, 6, 7):
            mn = {5: "csrrwi", 6: "csrrsi", 7: "csrrci"}[f3]
            return Instruction(addr, 4, w, mn, f"{REGS[rd]}, 0x{csr:03x}, {rs1}", rd=_gpr(rd))
    if op == 0x2F and f3 == 2:
        mn = _AMO.get(f7 >> 2)
        if mn:
            if mn == "lr.w":
                return Instruction(addr, 4, w, mn, f"{REGS[rd]}, ({REGS[rs1]})", rd=_gpr(rd))
            return Instruction(addr, 4, w, mn, f"{REGS[rd]}, {REGS[rs2]}, ({REGS[rs1]})", rd=_gpr(rd))
    if op == 0x0F:
        if f3 == 0:
            return Instruction(addr, 4, w, "fence", "")
        if f3 == 1:
            return Instruction(addr, 4, w, "fence.i", "")
    if op == 0x07 and f3 in (2, 3):
        imm = sx((w >> 20) & 0xFFF, 12)
        return Instruction(addr, 4, w, "flw" if f3 == 2 else "fld", f"{FREGS[rd]}, {imm}({REGS[rs1]})")
    if op == 0x27 and f3 in (2, 3):
        imm = sx((((w >> 25) & 0x7F) << 5) | ((w >> 7) & 0x1F), 12)
        return Instruction(addr, 4, w, "fsw" if f3 == 2 else "fsd", f"{FREGS[rs2]}, {imm}({REGS[rs1]})")
    if op in (0x43, 0x47, 0x4B, 0x4F, 0x53):
        return Instruction(addr, 4, w, f"fp_{op:02x}", f"0x{w:08x}")

    return Instruction(addr, 4, w, f"unk_{op:02x}", f"0x{w:08x}", is_unknown=True)


def decode_stream(
    data: bytes,
    base_va: int,
    *,
    gp_base: Optional[int] = None,
    max_insns: Optional[int] = None,
) -> List[Instruction]:
    """Decode an instruction stream starting at base_va."""
    out: List[Instruction] = []
    off = 0
    end = len(data)
    while off + 2 <= end:
        h = struct.unpack_from("<H", data, off)[0]
        if (h & 3) != 3:
            ins = decode_16(h, base_va + off)
            off += 2
        else:
            if off + 4 > end:
                break
            w = struct.unpack_from("<I", data, off)[0]
            ins = decode_32(w, base_va + off, gp_base=gp_base)
            off += 4
        out.append(ins)
        if max_insns is not None and len(out) >= max_insns:
            break
    return out


# ---- RV32 instruction encoders for trampoline/callsite patching ----

def encode_jal(rd: int, pc: int, target: int) -> bytes:
    """Encode a 4-byte RV32 JAL (rd=0 for unconditional jump, rd=1 for call)."""
    delta = target - pc
    if (delta & 1) != 0:
        raise ValueError(f"JAL target 0x{target:08x} is not 2-byte aligned")
    if not (-0x100000 <= delta <= 0xFFFFE):
        raise ValueError(
            f"JAL delta {delta} (0x{pc:08x} -> 0x{target:08x}) out of ±1 MiB range"
        )
    imm = delta & 0x1FFFFF
    word = (
        (((imm >> 20) & 1) << 31)
        | (((imm >> 1) & 0x3FF) << 21)
        | (((imm >> 11) & 1) << 20)
        | (((imm >> 12) & 0xFF) << 12)
        | ((rd & 0x1F) << 7)
        | 0x6F
    )
    return struct.pack("<I", word)


def encode_auipc_jalr(scratch_reg: int, rd: int, pc: int, target: int) -> bytes:
    """Encode an 8-byte full-32-bit PC-relative jump/call: auipc scratch; jalr rd, lo12(scratch)."""
    delta = (target - pc) & MASK32
    lo12 = sx(delta & 0xFFF, 12)
    hi20 = ((delta - lo12) >> 12) & 0xFFFFF
    auipc = (hi20 << 12) | ((scratch_reg & 0x1F) << 7) | 0x17
    jalr = ((lo12 & 0xFFF) << 20) | ((scratch_reg & 0x1F) << 15) | ((rd & 0x1F) << 7) | 0x67
    return struct.pack("<II", auipc, jalr)


def encode_c_nop() -> bytes:
    return struct.pack("<H", 0x0001)


def analyze_patch_site(
    data: bytes,
    va: int,
    min_bytes: int,
    *,
    gp_base: Optional[int] = None,
) -> Tuple[List[Instruction], int, List[str]]:
    """Decode instructions covering at least min_bytes starting at va.

    Returns (instructions, covered_byte_len, hazards).
    """
    insns: List[Instruction] = []
    off = 0
    while off < min_bytes:
        if off + 2 > len(data):
            raise ValueError(f"Truncated instruction window at 0x{va + off:08x}")
        h = struct.unpack_from("<H", data, off)[0]
        if (h & 3) != 3:
            ins = decode_16(h, va + off)
        else:
            if off + 4 > len(data):
                raise ValueError(f"Truncated 32-bit instruction at 0x{va + off:08x}")
            w = struct.unpack_from("<I", data, off)[0]
            ins = decode_32(w, va + off, gp_base=gp_base)
        insns.append(ins)
        off += ins.size

    hazards: List[str] = []
    for ins in insns:
        if ins.is_unknown:
            hazards.append(f"unknown instruction at 0x{ins.addr:08x}: {ins.mnemonic} {ins.operands}")
        if ins.is_pc_relative:
            hazards.append(f"PC-relative instruction at 0x{ins.addr:08x}: {ins.mnemonic} {ins.operands}")
        if ins.is_ret:
            hazards.append(f"return instruction at 0x{ins.addr:08x}: {ins.mnemonic}")
        elif ins.is_indirect_jump and not ins.is_call:
            hazards.append(f"indirect jump at 0x{ins.addr:08x}: {ins.mnemonic} {ins.operands}")
        if ins.is_trap:
            hazards.append(f"trap instruction at 0x{ins.addr:08x}: {ins.mnemonic}")
    return insns, off, hazards
