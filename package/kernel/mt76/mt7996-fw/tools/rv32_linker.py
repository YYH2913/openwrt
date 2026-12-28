#!/usr/bin/env python3
"""Minimal freestanding RV32IMAC C compiler driver and ELF32-RISCV static linker.

Compiles C overlay sources with `clang --target=riscv32` (default `-march=rv32imac
-mabi=ilp32` matching the integer-only AndesCore N45) and links the resulting
relocatable ELF32 objects directly into fixed MT7996 firmware overlay arenas
(executable `.text`/`.rodata` arena and writable `.data`/`.bss` arena) with no
external RISC-V binutils or `ld.lld` dependency.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import shutil
import struct
import subprocess
from typing import Dict, List, Optional, Sequence, Set, Tuple

from andes_v5 import MASK32, sx

# ELF32 constants
ELF_MAGIC = b"\x7fELF"
ELFCLASS32 = 1
ELFDATA2LSB = 1
ET_REL = 1
EM_RISCV = 243

SHT_PROGBITS = 1
SHT_SYMTAB = 2
SHT_STRTAB = 3
SHT_RELA = 4
SHT_NOBITS = 8

SHF_WRITE = 0x1
SHF_ALLOC = 0x2
SHF_EXECINSTR = 0x4

SHN_UNDEF = 0
SHN_LORESERVE = 0xFF00
SHN_ABS = 0xFFF1
SHN_COMMON = 0xFFF2

STB_LOCAL = 0
STB_GLOBAL = 1
STB_WEAK = 2

STT_FILE = 4

# RISC-V ELF relocation types (psABI)
R_RISCV_NONE = 0
R_RISCV_32 = 1
R_RISCV_BRANCH = 16
R_RISCV_JAL = 17
R_RISCV_CALL = 18
R_RISCV_CALL_PLT = 19
R_RISCV_PCREL_HI20 = 23
R_RISCV_PCREL_LO12_I = 24
R_RISCV_PCREL_LO12_S = 25
R_RISCV_HI20 = 26
R_RISCV_LO12_I = 27
R_RISCV_LO12_S = 28
R_RISCV_ADD8 = 33
R_RISCV_ADD16 = 34
R_RISCV_ADD32 = 35
R_RISCV_SUB8 = 37
R_RISCV_SUB16 = 38
R_RISCV_SUB32 = 39
R_RISCV_ALIGN = 43
R_RISCV_RVC_BRANCH = 44
R_RISCV_RVC_JUMP = 45
R_RISCV_RELAX = 51
R_RISCV_SUB6 = 52
R_RISCV_SET6 = 53
R_RISCV_SET8 = 54
R_RISCV_SET16 = 55
R_RISCV_SET32 = 56

_RELOC_WIDTHS: Dict[int, int] = {
    R_RISCV_CALL: 8,
    R_RISCV_CALL_PLT: 8,
    R_RISCV_32: 4,
    R_RISCV_HI20: 4,
    R_RISCV_LO12_I: 4,
    R_RISCV_LO12_S: 4,
    R_RISCV_PCREL_HI20: 4,
    R_RISCV_PCREL_LO12_I: 4,
    R_RISCV_PCREL_LO12_S: 4,
    R_RISCV_JAL: 4,
    R_RISCV_BRANCH: 4,
    R_RISCV_ADD32: 4,
    R_RISCV_SUB32: 4,
    R_RISCV_SET32: 4,
    R_RISCV_RVC_JUMP: 2,
    R_RISCV_RVC_BRANCH: 2,
    R_RISCV_ADD16: 2,
    R_RISCV_SUB16: 2,
    R_RISCV_SET16: 2,
    R_RISCV_ADD8: 1,
    R_RISCV_SUB8: 1,
    R_RISCV_SET8: 1,
    R_RISCV_SET6: 1,
    R_RISCV_SUB6: 1,
}


class LinkError(ValueError):
    """Raised when compiling or linking a RISC-V C overlay fails."""


@dataclass
class Arena:
    name: str
    start: int
    end: int
    cursor: int = 0

    def __post_init__(self) -> None:
        if self.cursor == 0:
            self.cursor = self.start

    @property
    def used(self) -> int:
        return self.cursor - self.start

    @property
    def capacity(self) -> int:
        return self.end - self.start

    def allocate(self, size: int, align: int = 4) -> int:
        align = max(align, 1)
        if align & (align - 1):
            raise LinkError(f"Non-power-of-two alignment {align} in arena {self.name}")
        va = (self.cursor + align - 1) & ~(align - 1)
        if va + size > self.end:
            raise LinkError(
                f"Arena '{self.name}' overflow: need {size} bytes (align {align}) at "
                f"0x{va:08x}, limit 0x{self.end:08x} ({self.used}/{self.capacity} used)"
            )
        self.cursor = va + size
        return va


@dataclass
class _ElfSection:
    index: int
    name: str
    sh_type: int
    sh_flags: int
    sh_offset: int
    sh_size: int
    sh_link: int
    sh_info: int
    sh_addralign: int
    sh_entsize: int
    data: bytearray
    va: Optional[int] = None
    arena_name: Optional[str] = None


@dataclass
class _ElfSymbol:
    index: int
    name: str
    value: int
    size: int
    bind: int
    sym_type: int
    shndx: int


@dataclass
class _ElfRela:
    offset: int
    sym_idx: int
    r_type: int
    addend: int


@dataclass
class _ElfObject:
    path: Path
    e_flags: int
    sections: List[_ElfSection]
    symbols: List[_ElfSymbol]
    relas_by_target: Dict[int, List[_ElfRela]]


@dataclass
class LinkedSegment:
    arena: str
    va: int
    data: bytes
    name: str


@dataclass
class LinkResult:
    segments: List[LinkedSegment] = field(default_factory=list)
    symbols: Dict[str, int] = field(default_factory=dict)
    exec_func_symbols: Set[str] = field(default_factory=set)
    arena_usage: Dict[str, Dict[str, int]] = field(default_factory=dict)


def _read_cstr(blob: bytes, off: int) -> str:
    end = blob.find(b"\x00", off)
    if end < 0:
        end = len(blob)
    return blob[off:end].decode("utf-8", errors="replace")


def _parse_elf32(path: Path) -> _ElfObject:
    raw = path.read_bytes()
    if len(raw) < 52:
        raise LinkError(f"{path}: file too small for ELF32 header")

    (
        e_ident, e_type, e_machine, _e_ver, _e_entry, _e_phoff, e_shoff,
        e_flags, _e_ehsize, _e_phentsize, _e_phnum, e_shentsize, e_shnum, e_shstrndx,
    ) = struct.unpack_from("<16sHHIIIIIHHHHHH", raw, 0)

    if e_ident[:4] != ELF_MAGIC or e_ident[4] != ELFCLASS32 or e_ident[5] != ELFDATA2LSB:
        raise LinkError(f"{path}: expected little-endian ELF32 object")
    if e_type != ET_REL or e_machine != EM_RISCV:
        raise LinkError(f"{path}: expected ET_REL EM_RISCV (got type={e_type}, machine={e_machine})")
    if e_shentsize < 40 or e_shoff + e_shnum * e_shentsize > len(raw):
        raise LinkError(f"{path}: truncated section header table")

    raw_shdrs = [
        struct.unpack_from("<10I", raw, e_shoff + i * e_shentsize)
        for i in range(e_shnum)
    ]
    shstr_off, shstr_sz = raw_shdrs[e_shstrndx][4], raw_shdrs[e_shstrndx][5]
    shstr = raw[shstr_off : shstr_off + shstr_sz]

    sections: List[_ElfSection] = []
    for i, sh in enumerate(raw_shdrs):
        sh_name, sh_type, sh_flags, _sh_addr, sh_off, sh_sz, sh_link, sh_info, sh_align, sh_ent = sh
        name = _read_cstr(shstr, sh_name)
        if sh_type == SHT_NOBITS:
            data = bytearray(sh_sz)
        else:
            data = bytearray(raw[sh_off : sh_off + sh_sz])
        sections.append(
            _ElfSection(i, name, sh_type, sh_flags, sh_off, sh_sz, sh_link, sh_info, sh_align, sh_ent, data)
        )

    symbols: List[_ElfSymbol] = []
    relas_by_target: Dict[int, List[_ElfRela]] = {}

    for sec in sections:
        if sec.sh_type == SHT_SYMTAB:
            strsec = sections[sec.sh_link]
            ent = sec.sh_entsize or 16
            count = sec.sh_size // ent
            for idx in range(count):
                st_name, st_val, st_sz, st_info, _st_other, st_shndx = struct.unpack_from(
                    "<IIIBBH", sec.data, idx * ent
                )
                symbols.append(
                    _ElfSymbol(
                        index=idx,
                        name=_read_cstr(bytes(strsec.data), st_name),
                        value=st_val,
                        size=st_sz,
                        bind=(st_info >> 4) & 0xF,
                        sym_type=st_info & 0xF,
                        shndx=st_shndx,
                    )
                )
        elif sec.sh_type == SHT_RELA:
            ent = sec.sh_entsize or 12
            count = sec.sh_size // ent
            relas: List[_ElfRela] = []
            for idx in range(count):
                r_off, r_info, r_add = struct.unpack_from("<IIi", sec.data, idx * ent)
                relas.append(_ElfRela(r_off, r_info >> 8, r_info & 0xFF, r_add))
            relas_by_target[sec.sh_info] = relas

    return _ElfObject(path=path, e_flags=e_flags, sections=sections, symbols=symbols, relas_by_target=relas_by_target)


def _split_hi20_lo12(val: int) -> Tuple[int, int]:
    lo12 = sx(val & 0xFFF, 12)
    hi20 = ((val - lo12) >> 12) & 0xFFFFF
    return hi20, lo12 & 0xFFF


def _patch_u32(buf: bytearray, off: int, word: int) -> None:
    struct.pack_into("<I", buf, off, word & MASK32)


def _patch_u16(buf: bytearray, off: int, half: int) -> None:
    struct.pack_into("<H", buf, off, half & 0xFFFF)


def _apply_relocation(
    obj: _ElfObject,
    sec: _ElfSection,
    rela: _ElfRela,
    sym_vas: List[Optional[int]],
    hi20_targets: Dict[int, int],
) -> None:
    assert sec.va is not None
    p = sec.va + rela.offset
    a = rela.addend
    rt = rela.r_type

    if rt in (R_RISCV_NONE, R_RISCV_RELAX):
        return

    if rt == R_RISCV_ALIGN:
        raise LinkError(
            f"{obj.path}:{sec.name}+0x{rela.offset:x}: R_RISCV_ALIGN unsupported; compile with -mno-relax"
        )

    width = _RELOC_WIDTHS.get(rt)
    if width is None:
        raise LinkError(
            f"{obj.path}:{sec.name}+0x{rela.offset:x}: unsupported RISC-V relocation type {rt}"
        )
    if rela.offset < 0 or rela.offset + width > len(sec.data):
        raise LinkError(
            f"{obj.path}:{sec.name}+0x{rela.offset:x}: relocation type {rt} "
            f"(width {width}) out of bounds for section size {len(sec.data)}"
        )
    if not (0 <= rela.sym_idx < len(sym_vas)) or sym_vas[rela.sym_idx] is None:
        sym_name = (
            obj.symbols[rela.sym_idx].name
            if 0 <= rela.sym_idx < len(obj.symbols)
            else f"#{rela.sym_idx}"
        )
        raise LinkError(
            f"{obj.path}:{sec.name}+0x{rela.offset:x}: unresolved symbol '{sym_name}' (index {rela.sym_idx})"
        )
    s = sym_vas[rela.sym_idx]
    assert s is not None

    if rt == R_RISCV_32:
        _patch_u32(sec.data, rela.offset, s + a)
        return

    if rt == R_RISCV_HI20:
        hi20, _ = _split_hi20_lo12((s + a) & MASK32)
        w = struct.unpack_from("<I", sec.data, rela.offset)[0]
        _patch_u32(sec.data, rela.offset, (w & 0xFFF) | (hi20 << 12))
        return

    if rt == R_RISCV_LO12_I:
        _, lo12 = _split_hi20_lo12((s + a) & MASK32)
        w = struct.unpack_from("<I", sec.data, rela.offset)[0]
        _patch_u32(sec.data, rela.offset, (w & 0x000FFFFF) | (lo12 << 20))
        return

    if rt == R_RISCV_LO12_S:
        _, lo12 = _split_hi20_lo12((s + a) & MASK32)
        w = struct.unpack_from("<I", sec.data, rela.offset)[0]
        w = (w & 0x01FFF07F) | (((lo12 >> 5) & 0x7F) << 25) | ((lo12 & 0x1F) << 7)
        _patch_u32(sec.data, rela.offset, w)
        return

    if rt == R_RISCV_PCREL_HI20:
        delta = (s + a - p) & MASK32
        hi20, _ = _split_hi20_lo12(delta)
        w = struct.unpack_from("<I", sec.data, rela.offset)[0]
        _patch_u32(sec.data, rela.offset, (w & 0xFFF) | (hi20 << 12))
        return

    if rt in (R_RISCV_PCREL_LO12_I, R_RISCV_PCREL_LO12_S):
        hi_va = (s + a) & MASK32
        if hi_va not in hi20_targets:
            raise LinkError(
                f"{obj.path}:{sec.name}+0x{rela.offset:x}: PCREL_LO12 references 0x{hi_va:08x} "
                f"with no matching R_RISCV_PCREL_HI20"
            )
        delta = (hi20_targets[hi_va] - hi_va) & MASK32
        _, lo12 = _split_hi20_lo12(delta)
        w = struct.unpack_from("<I", sec.data, rela.offset)[0]
        if rt == R_RISCV_PCREL_LO12_I:
            _patch_u32(sec.data, rela.offset, (w & 0x000FFFFF) | (lo12 << 20))
        else:
            w = (w & 0x01FFF07F) | (((lo12 >> 5) & 0x7F) << 25) | ((lo12 & 0x1F) << 7)
            _patch_u32(sec.data, rela.offset, w)
        return

    if rt in (R_RISCV_CALL, R_RISCV_CALL_PLT):
        delta = (s + a - p) & MASK32
        hi20, lo12 = _split_hi20_lo12(delta)
        w0, w1 = struct.unpack_from("<II", sec.data, rela.offset)
        w0 = (w0 & 0xFFF) | (hi20 << 12)
        w1 = (w1 & 0x000FFFFF) | (lo12 << 20)
        struct.pack_into("<II", sec.data, rela.offset, w0, w1)
        return

    if rt == R_RISCV_JAL:
        delta = sx((s + a - p) & MASK32, 32)
        if (delta & 1) != 0 or not (-0x100000 <= delta <= 0xFFFFE):
            raise LinkError(f"{obj.path}:{sec.name}+0x{rela.offset:x}: R_RISCV_JAL delta {delta} out of range")
        imm = delta & 0x1FFFFF
        w = struct.unpack_from("<I", sec.data, rela.offset)[0]
        enc = (
            (((imm >> 20) & 1) << 31)
            | (((imm >> 1) & 0x3FF) << 21)
            | (((imm >> 11) & 1) << 20)
            | (((imm >> 12) & 0xFF) << 12)
        )
        _patch_u32(sec.data, rela.offset, (w & 0xFFF) | enc)
        return

    if rt == R_RISCV_BRANCH:
        delta = sx((s + a - p) & MASK32, 32)
        if (delta & 1) != 0 or not (-4096 <= delta <= 4094):
            raise LinkError(f"{obj.path}:{sec.name}+0x{rela.offset:x}: R_RISCV_BRANCH delta {delta} out of range")
        imm = delta & 0x1FFF
        w = struct.unpack_from("<I", sec.data, rela.offset)[0]
        enc = (
            (((imm >> 12) & 1) << 31)
            | (((imm >> 5) & 0x3F) << 25)
            | (((imm >> 1) & 0xF) << 8)
            | (((imm >> 11) & 1) << 7)
        )
        _patch_u32(sec.data, rela.offset, (w & 0x01FFF07F) | enc)
        return

    if rt == R_RISCV_RVC_JUMP:
        delta = sx((s + a - p) & MASK32, 32)
        if (delta & 1) != 0 or not (-2048 <= delta <= 2046):
            raise LinkError(f"{obj.path}:{sec.name}+0x{rela.offset:x}: R_RISCV_RVC_JUMP delta {delta} out of range")
        imm = delta & 0xFFF
        h = struct.unpack_from("<H", sec.data, rela.offset)[0]
        enc = (
            (((imm >> 11) & 1) << 12)
            | (((imm >> 4) & 1) << 11)
            | (((imm >> 8) & 3) << 9)
            | (((imm >> 10) & 1) << 8)
            | (((imm >> 6) & 1) << 7)
            | (((imm >> 7) & 1) << 6)
            | (((imm >> 1) & 7) << 3)
            | (((imm >> 5) & 1) << 2)
        )
        _patch_u16(sec.data, rela.offset, (h & 0xE003) | enc)
        return

    if rt == R_RISCV_RVC_BRANCH:
        delta = sx((s + a - p) & MASK32, 32)
        if (delta & 1) != 0 or not (-256 <= delta <= 254):
            raise LinkError(f"{obj.path}:{sec.name}+0x{rela.offset:x}: R_RISCV_RVC_BRANCH delta {delta} out of range")
        imm = delta & 0x1FF
        h = struct.unpack_from("<H", sec.data, rela.offset)[0]
        enc = (
            (((imm >> 8) & 1) << 12)
            | (((imm >> 3) & 3) << 10)
            | (((imm >> 6) & 3) << 5)
            | (((imm >> 1) & 3) << 3)
            | (((imm >> 5) & 1) << 2)
        )
        _patch_u16(sec.data, rela.offset, (h & 0xE383) | enc)
        return

    if rt == R_RISCV_ADD32:
        cur = struct.unpack_from("<I", sec.data, rela.offset)[0]
        _patch_u32(sec.data, rela.offset, cur + s + a)
        return
    if rt == R_RISCV_SUB32:
        cur = struct.unpack_from("<I", sec.data, rela.offset)[0]
        _patch_u32(sec.data, rela.offset, cur - (s + a))
        return
    if rt == R_RISCV_ADD16:
        cur = struct.unpack_from("<H", sec.data, rela.offset)[0]
        _patch_u16(sec.data, rela.offset, cur + s + a)
        return
    if rt == R_RISCV_SUB16:
        cur = struct.unpack_from("<H", sec.data, rela.offset)[0]
        _patch_u16(sec.data, rela.offset, cur - (s + a))
        return
    if rt == R_RISCV_ADD8:
        sec.data[rela.offset] = (sec.data[rela.offset] + s + a) & 0xFF
        return
    if rt == R_RISCV_SUB8:
        sec.data[rela.offset] = (sec.data[rela.offset] - (s + a)) & 0xFF
        return
    if rt == R_RISCV_SET32:
        _patch_u32(sec.data, rela.offset, s + a)
        return
    if rt == R_RISCV_SET16:
        _patch_u16(sec.data, rela.offset, s + a)
        return
    if rt == R_RISCV_SET8:
        sec.data[rela.offset] = (s + a) & 0xFF
        return
    if rt == R_RISCV_SET6:
        sec.data[rela.offset] = (sec.data[rela.offset] & 0xC0) | ((s + a) & 0x3F)
        return
    if rt == R_RISCV_SUB6:
        cur = sec.data[rela.offset]
        sec.data[rela.offset] = (cur & 0xC0) | ((cur - (s + a)) & 0x3F)
        return

    raise LinkError(
        f"{obj.path}:{sec.name}+0x{rela.offset:x}: unsupported RISC-V relocation type {rt}"
    )


def compile_c_sources(
    sources: Sequence[Path],
    out_dir: Path,
    *,
    include_dirs: Sequence[Path] = (),
    defines: Sequence[str] = (),
    extra_cflags: Sequence[str] = (),
    arch: str = "rv32imac",
    abi: str = "ilp32",
    clang: str = "clang",
) -> List[Path]:
    """Compile freestanding RV32IMAC C files into ELF32 relocatable objects."""
    cc = shutil.which(clang)
    if not cc:
        raise LinkError(f"Compiler '{clang}' not found in PATH")

    out_dir.mkdir(parents=True, exist_ok=True)
    objs: List[Path] = []
    base_flags = [
        cc,
        "--target=riscv32",
        f"-march={arch}",
        f"-mabi={abi}",
        "-Os",
        "-ffreestanding",
        "-fno-builtin",
        "-fno-common",
        "-fno-asynchronous-unwind-tables",
        "-fno-unwind-tables",
        "-fno-stack-protector",
        "-mno-relax",
        "-fno-pic",
        "-fno-jump-tables",
        "-msmall-data-limit=0",
        "-ffunction-sections",
        "-fdata-sections",
        "-Wall",
        "-Wextra",
        "-Werror",
    ]
    for inc in include_dirs:
        base_flags.extend(["-I", str(inc)])
    for d in defines:
        base_flags.extend(["-D", d])
    base_flags.extend(extra_cflags)

    for idx, src in enumerate(sources):
        obj = out_dir / f"{idx:02d}_{src.stem}.o"
        cmd = base_flags + ["-c", str(src), "-o", str(obj)]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise LinkError(f"clang failed for {src}:\n{res.stderr.strip()}")
        objs.append(obj)
    return objs


def link_objects(
    object_paths: Sequence[Path],
    *,
    text_arena: Arena,
    data_arena: Optional[Arena],
    external_symbols: Optional[Dict[str, int]] = None,
) -> LinkResult:
    """Link ELF32-RISCV relocatable objects into fixed firmware arenas."""
    objs = [_parse_elf32(Path(p)) for p in object_paths]
    ext = dict(external_symbols or {})

    # Enforce RV32 ILP32 compatibility (AndesCore N45 has no FPU and is not RV32E).
    for obj in objs:
        if obj.e_flags & 0x6:
            raise LinkError(
                f"{obj.path}: incompatible RISC-V float ABI in e_flags=0x{obj.e_flags:x}; expected ilp32"
            )
        if obj.e_flags & 0x8:
            raise LinkError(
                f"{obj.path}: incompatible RV32E ABI in e_flags=0x{obj.e_flags:x}; expected ilp32"
            )

    # 1. Place SHF_ALLOC sections into text (RO/RX) or data (RW) arenas.
    for obj in objs:
        for sec in obj.sections:
            if not (sec.sh_flags & SHF_ALLOC):
                continue
            is_writable = bool(sec.sh_flags & SHF_WRITE)
            is_exec = bool(sec.sh_flags & SHF_EXECINSTR)
            if is_writable and is_exec:
                raise LinkError(
                    f"{obj.path}:{sec.name} has both SHF_WRITE and SHF_EXECINSTR (W+X unsupported)"
                )
            if sec.sh_size == 0:
                continue
            if is_writable:
                if data_arena is None:
                    raise LinkError(
                        f"{obj.path}:{sec.name} requires a writable data arena, but none is configured"
                    )
                align = max(sec.sh_addralign, 1)
                sec.va = data_arena.allocate(sec.sh_size, align)
                sec.arena_name = data_arena.name
            else:
                align = max(sec.sh_addralign, 2 if is_exec else 1)
                sec.va = text_arena.allocate(sec.sh_size, align)
                sec.arena_name = text_arena.name

    # 2. Collect global/weak defined symbols across all objects.
    global_syms: Dict[str, Tuple[int, int, str, bool]] = {}  # name -> (va, bind, origin, is_exec_func)
    for obj in objs:
        for sym in obj.symbols:
            if sym.sym_type == STT_FILE:
                continue
            if not sym.name or sym.bind not in (STB_GLOBAL, STB_WEAK):
                continue
            if sym.shndx == SHN_UNDEF:
                continue
            if sym.shndx == SHN_COMMON:
                raise LinkError(f"{obj.path}: SHN_COMMON symbol '{sym.name}' unsupported; use -fno-common")
            is_exec_func = False
            if sym.shndx == SHN_ABS:
                va = sym.value & MASK32
            elif sym.shndx >= SHN_LORESERVE:
                raise LinkError(
                    f"{obj.path}: unsupported special section index 0x{sym.shndx:04x} for symbol '{sym.name}'"
                )
            elif sym.shndx >= len(obj.sections):
                raise LinkError(
                    f"{obj.path}: out-of-range section index {sym.shndx} for symbol '{sym.name}'"
                )
            else:
                sec = obj.sections[sym.shndx]
                if sec.va is None:
                    continue
                va = (sec.va + sym.value) & MASK32
                is_exec_func = bool(sec.sh_flags & SHF_EXECINSTR) and (sym.sym_type == 2)

            if sym.name in global_syms:
                prev_va, prev_bind, prev_origin, _prev_ef = global_syms[sym.name]
                if sym.bind == STB_GLOBAL and prev_bind == STB_GLOBAL:
                    raise LinkError(
                        f"Duplicate strong symbol '{sym.name}' in {obj.path} and {prev_origin}"
                    )
                if sym.bind == STB_GLOBAL and prev_bind == STB_WEAK:
                    global_syms[sym.name] = (va, sym.bind, str(obj.path), is_exec_func)
                elif prev_bind == STB_WEAK:
                    _ = prev_va
            else:
                global_syms[sym.name] = (va, sym.bind, str(obj.path), is_exec_func)

    # 3. Resolve per-object symbol tables and apply relocations.
    for obj in objs:
        sym_vas: List[Optional[int]] = [None] * len(obj.symbols)
        for sym in obj.symbols:
            if sym.index == 0 or sym.sym_type == STT_FILE:
                continue
            if sym.shndx == SHN_UNDEF:
                if sym.name in global_syms:
                    sym_vas[sym.index] = global_syms[sym.name][0]
                elif sym.name in ext:
                    sym_vas[sym.index] = ext[sym.name] & MASK32
                elif sym.bind == STB_WEAK:
                    sym_vas[sym.index] = 0
                else:
                    raise LinkError(f"{obj.path}: undefined symbol '{sym.name}'")
            elif sym.shndx == SHN_COMMON:
                raise LinkError(f"{obj.path}: SHN_COMMON symbol '{sym.name}' unsupported; use -fno-common")
            elif sym.shndx >= SHN_LORESERVE and sym.shndx != SHN_ABS:
                raise LinkError(
                    f"{obj.path}: unsupported special section index 0x{sym.shndx:04x} for symbol '{sym.name}'"
                )
            elif sym.bind in (STB_GLOBAL, STB_WEAK) and sym.name in global_syms:
                sym_vas[sym.index] = global_syms[sym.name][0]
            elif sym.shndx == SHN_ABS:
                sym_vas[sym.index] = sym.value & MASK32
            elif sym.shndx < len(obj.sections):
                sec = obj.sections[sym.shndx]
                if sec.va is not None:
                    sym_vas[sym.index] = (sec.va + sym.value) & MASK32
            else:
                raise LinkError(
                    f"{obj.path}: out-of-range section index {sym.shndx} for symbol '{sym.name}'"
                )

        # Precompute PCREL_HI20 target VAs so PCREL_LO12_{I,S} can look them up by auipc VA.
        hi20_targets: Dict[int, int] = {}
        for target_idx, relas in obj.relas_by_target.items():
            if target_idx >= len(obj.sections):
                raise LinkError(
                    f"{obj.path}: relocation section targets invalid section index {target_idx}"
                )
            sec = obj.sections[target_idx]
            if sec.va is None:
                continue
            for r in relas:
                if r.r_type == R_RISCV_PCREL_HI20:
                    if not (0 <= r.sym_idx < len(sym_vas)) or sym_vas[r.sym_idx] is None:
                        sym_name = (
                            obj.symbols[r.sym_idx].name
                            if 0 <= r.sym_idx < len(obj.symbols)
                            else f"#{r.sym_idx}"
                        )
                        raise LinkError(
                            f"{obj.path}:{sec.name}+0x{r.offset:x}: unresolved symbol '{sym_name}' "
                            f"(index {r.sym_idx}) in R_RISCV_PCREL_HI20"
                        )
                    target_sym_va = sym_vas[r.sym_idx]
                    assert target_sym_va is not None
                    hi20_targets[(sec.va + r.offset) & MASK32] = (target_sym_va + r.addend) & MASK32

        for target_idx, relas in obj.relas_by_target.items():
            sec = obj.sections[target_idx]
            if sec.va is None:
                continue
            for r in relas:
                _apply_relocation(obj, sec, r, sym_vas, hi20_targets)

    # 4. Collect linked segments and exported symbol table.
    result = LinkResult()
    for obj in objs:
        for sec in obj.sections:
            if sec.va is not None and sec.arena_name is not None and sec.sh_size > 0:
                result.segments.append(
                    LinkedSegment(
                        arena=sec.arena_name,
                        va=sec.va,
                        data=bytes(sec.data),
                        name=f"{obj.path.name}:{sec.name}",
                    )
                )

    result.symbols = {name: info[0] for name, info in global_syms.items()}
    result.exec_func_symbols = {name for name, info in global_syms.items() if info[3]}
    result.arena_usage[text_arena.name] = {
        "start": text_arena.start,
        "cursor": text_arena.cursor,
        "end": text_arena.end,
        "used": text_arena.used,
        "capacity": text_arena.capacity,
    }
    if data_arena is not None:
        result.arena_usage[data_arena.name] = {
            "start": data_arena.start,
            "cursor": data_arena.cursor,
            "end": data_arena.end,
            "used": data_arena.used,
            "capacity": data_arena.capacity,
        }
    return result
