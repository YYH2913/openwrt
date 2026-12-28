#!/usr/bin/env python3
"""MediaTek Connac3 (MT7996/MT7992/MT7990) firmware container parser and repacker.

Supports:
  1. RAM firmware containers (mt7996_wm.bin, mt7996_wa.bin, mt7996_dsp.bin):
     - N regions sequentially packed, each with a 40-byte region descriptor
       and a 36-byte trailer whose final 4 bytes are IEEE CRC32(raw[:-4]).
     - Encrypted regions (feature_set & 0x01) encrypt raw[:-16] with
       AES-128-CBC (key = 0^128, iv = 0^128, reset per region). The final
       16 bytes are an unencrypted hardware PDA footer: 12 zero bytes +
       4-byte little-endian hardware PDA MISR checksum (PDA_CC_VAL @ 0x54000814).
     - The hardware PDA checksum is a 32-bit right-shift Fibonacci MISR clocked
       once per 32-bit little-endian word over `ciphertext + 00*12` with
       feedback mask `0x10921111` (taps: bits 28, 23, 20, 17, 12, 8, 4, 0),
       yielding `PDA_CC_VAL == 0` when the 4-byte footer word is XORed in.
     - Between the last region payload and the region descriptor table lies
       an optional '################'... metadata block preserved verbatim.
  2. ROM patch containers (mt7996_rom_patch.bin):
     - 96-byte big-endian header + N * 64-byte section descriptors + sections.
     - AES-encrypted sections (sec_key_idx >> 24 == 0x01) use AES-128-CBC
       with zero key/IV and have no per-region PDA footer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import shutil
import struct
import subprocess
import zlib
from pathlib import Path
from typing import Dict, List, Optional

AES_ZERO_KEY = b"\x00" * 16
AES_ZERO_IV = b"\x00" * 16

TRAILER_SIZE = 36
REGION_HDR_SIZE = 40
PDA_FOOTER_SIZE = 16
PDA_MISR_MASK = 0x10921111

FW_FEATURE_SET_ENCRYPT = 0x01
FW_FEATURE_KEY_IDX_MASK = 0x06
FW_FEATURE_OVERRIDE_ADDR = 0x20

PATCH_HDR_SIZE = 96
PATCH_SEC_SIZE = 64
PATCH_ENC_AES = 0x01


class ContainerError(ValueError):
    """Raised when a firmware container fails structural or integrity validation."""


def _aes_cbc_zero(data: bytes, encrypt: bool) -> bytes:
    """AES-128-CBC with all-zero key and all-zero IV, no padding."""
    if not data:
        return b""
    if len(data) % 16 != 0:
        raise ContainerError(
            f"AES-128-CBC payload length must be 16-byte aligned, got {len(data)}"
        )
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        cipher = Cipher(algorithms.AES(AES_ZERO_KEY), modes.CBC(AES_ZERO_IV))
        ctx = cipher.encryptor() if encrypt else cipher.decryptor()
        return ctx.update(data) + ctx.finalize()
    except ImportError:
        openssl = shutil.which("openssl")
        if not openssl:
            raise ContainerError(
                "Neither Python 'cryptography' nor 'openssl' CLI is available for AES-128-CBC"
            )
        cmd = [
            openssl,
            "enc",
            "-aes-128-cbc",
            "-e" if encrypt else "-d",
            "-nopad",
            "-K",
            "00" * 16,
            "-iv",
            "00" * 16,
        ]
        res = subprocess.run(cmd, input=data, capture_output=True, check=False)
        if res.returncode != 0:
            raise ContainerError(f"openssl AES-128-CBC failed: {res.stderr.decode(errors='replace')}")
        return res.stdout


def _parity32(v: int) -> int:
    v ^= v >> 16
    v ^= v >> 8
    v ^= v >> 4
    v ^= v >> 2
    v ^= v >> 1
    return v & 1


def compute_pda_misr(ciphertext: bytes) -> int:
    """Compute the 32-bit MediaTek Connac3 hardware PDA MISR checksum.

    Matches hardware register `PDA_CC_VAL` (0x54000814): a right-shifting
    32-bit Fibonacci MISR clocked once per 32-bit LE word across
    `ciphertext || 00*12` with feedback taps `0x10921111`.
    """
    if len(ciphertext) % 16 != 0:
        raise ContainerError(
            f"PDA MISR input must be 16-byte aligned, got {len(ciphertext)}"
        )
    acc = 0
    mask = PDA_MISR_MASK
    for (w,) in struct.iter_unpack("<I", ciphertext):
        acc ^= w
        acc = (acc >> 1) | (_parity32(acc & mask) << 31)
    # Process the 12 zero bytes (3 zero words) preceding the 4-byte checksum word.
    for _ in range(3):
        acc = (acc >> 1) | (_parity32(acc & mask) << 31)
    return acc


def compute_pda_footer(ciphertext: bytes) -> bytes:
    """Return the 16-byte unencrypted hardware PDA footer for `ciphertext`."""
    return (b"\x00" * 12) + struct.pack("<I", compute_pda_misr(ciphertext))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class RamRegion:
    index: int
    addr: int
    length: int
    feature_set: int
    decomp_crc: int
    decomp_len: int
    decomp_blk_sz: int
    rsv0: int
    tail_hdr_extra: bytes  # 15 bytes after feature_set in 40-byte header
    payload: bytearray     # decrypted payload (excludes 16B PDA footer if encrypted)
    pda_footer: bytes      # 16B unencrypted footer if encrypted, else b""
    original_payload_sha256: str = ""
    modified: bool = False

    @property
    def encrypted(self) -> bool:
        return bool(self.feature_set & FW_FEATURE_SET_ENCRYPT)

    @property
    def key_idx(self) -> int:
        return (self.feature_set & FW_FEATURE_KEY_IDX_MASK) >> 1

    @property
    def override_entry(self) -> bool:
        return bool(self.feature_set & FW_FEATURE_OVERRIDE_ADDR)

    @property
    def end_addr(self) -> int:
        return self.addr + len(self.payload)

    @property
    def pda_crc(self) -> Optional[int]:
        if len(self.pda_footer) == PDA_FOOTER_SIZE:
            return struct.unpack("<I", self.pda_footer[12:16])[0]
        return None

    def verify_pda_footer(self) -> bool:
        """Verify stored 16-byte PDA footer matches the current encrypted payload."""
        if not self.encrypted:
            return len(self.pda_footer) == 0
        enc_body = _aes_cbc_zero(bytes(self.payload), encrypt=True)
        return self.pda_footer == compute_pda_footer(enc_body)

    def contains(self, va: int, size: int = 1) -> bool:
        if size <= 0:
            return False
        return self.addr <= va and (va + size) <= self.end_addr

    def read(self, va: int, size: int) -> bytes:
        if not self.contains(va, size):
            raise ContainerError(
                f"Read [0x{va:08x}, 0x{va + size:08x}) out of region r{self.index} "
                f"[0x{self.addr:08x}, 0x{self.end_addr:08x})"
            )
        off = va - self.addr
        return bytes(self.payload[off : off + size])

    def write(self, va: int, data: bytes) -> None:
        if self.decomp_len != 0:
            raise ContainerError(
                f"Region r{self.index}: compressed region (decomp_len={self.decomp_len}) unsupported"
            )
        if self.encrypted and self.key_idx != 0:
            raise ContainerError(
                f"Region r{self.index}: unsupported non-zero AES key_idx={self.key_idx}"
            )
        if not self.contains(va, len(data)):
            raise ContainerError(
                f"Write [0x{va:08x}, 0x{va + len(data):08x}) out of region r{self.index} "
                f"[0x{self.addr:08x}, 0x{self.end_addr:08x})"
            )
        off = va - self.addr
        if self.payload[off : off + len(data)] != data:
            self.payload[off : off + len(data)] = data
            self.modified = True


@dataclass
class RamFirmware:
    chip_id: int
    eco_code: int
    format_ver: int
    format_flag: int
    rsv_trailer: bytes     # 2 bytes at trailer[5:7]
    fw_ver: bytes          # 10 bytes at trailer[7:17]
    build_date: bytes      # 15 bytes at trailer[17:32]
    crc: int
    metadata: bytes        # optional '####...####' TLV block before region table
    regions: List[RamRegion] = field(default_factory=list)
    source_path: Optional[Path] = None
    source_sha256: str = ""

    @classmethod
    def from_bytes(cls, raw: bytes, source_path: Optional[Path] = None) -> "RamFirmware":
        if len(raw) < TRAILER_SIZE:
            raise ContainerError(f"Firmware too small ({len(raw)} bytes)")

        trailer = raw[-TRAILER_SIZE:]
        chip_id, eco_code, n_region, fmt_ver, fmt_flag = trailer[0:5]
        rsv_trailer = trailer[5:7]
        fw_ver = trailer[7:17]
        build_date = trailer[17:32]
        (crc,) = struct.unpack("<I", trailer[32:36])

        calc_crc = zlib.crc32(raw[:-4]) & 0xFFFFFFFF
        if calc_crc != crc:
            raise ContainerError(
                f"Global trailer CRC32 mismatch: header=0x{crc:08x}, computed=0x{calc_crc:08x}"
            )

        reg_tbl_off = len(raw) - TRAILER_SIZE - n_region * REGION_HDR_SIZE
        if reg_tbl_off < 0:
            raise ContainerError(f"Invalid n_region={n_region} for size {len(raw)}")

        regions: List[RamRegion] = []
        cursor = 0
        for i in range(n_region):
            hdr = raw[reg_tbl_off + i * REGION_HDR_SIZE : reg_tbl_off + (i + 1) * REGION_HDR_SIZE]
            dcrc, dlen, dblk, rsv0, addr, ln = struct.unpack("<6I", hdr[0:24])
            feat = hdr[24]
            tail_extra = hdr[25:40]

            if dlen != 0:
                raise ContainerError(
                    f"Region r{i}: compressed region (decomp_len={dlen}) unsupported"
                )
            if (feat & FW_FEATURE_SET_ENCRYPT) and ((feat & FW_FEATURE_KEY_IDX_MASK) >> 1) != 0:
                raise ContainerError(
                    f"Region r{i}: unsupported non-zero AES key_idx={(feat & FW_FEATURE_KEY_IDX_MASK) >> 1}"
                )

            if cursor + ln > reg_tbl_off:
                raise ContainerError(
                    f"Region r{i} overflows container: off={cursor}, len={ln}, tbl={reg_tbl_off}"
                )
            blob = raw[cursor : cursor + ln]
            cursor += ln

            if feat & FW_FEATURE_SET_ENCRYPT:
                if ln < PDA_FOOTER_SIZE or (ln - PDA_FOOTER_SIZE) % 16 != 0:
                    raise ContainerError(
                        f"Encrypted region r{i} has invalid length 0x{ln:x}"
                    )
                pda_footer = blob[-PDA_FOOTER_SIZE:]
                dec = _aes_cbc_zero(blob[:-PDA_FOOTER_SIZE], encrypt=False)
            else:
                pda_footer = b""
                dec = blob

            regions.append(
                RamRegion(
                    index=i,
                    addr=addr,
                    length=ln,
                    feature_set=feat,
                    decomp_crc=dcrc,
                    decomp_len=dlen,
                    decomp_blk_sz=dblk,
                    rsv0=rsv0,
                    tail_hdr_extra=tail_extra,
                    payload=bytearray(dec),
                    pda_footer=pda_footer,
                    original_payload_sha256=sha256_bytes(dec),
                    modified=False,
                )
            )

        metadata = raw[cursor:reg_tbl_off]
        return cls(
            chip_id=chip_id,
            eco_code=eco_code,
            format_ver=fmt_ver,
            format_flag=fmt_flag,
            rsv_trailer=rsv_trailer,
            fw_ver=fw_ver,
            build_date=build_date,
            crc=crc,
            metadata=metadata,
            regions=regions,
            source_path=source_path,
            source_sha256=sha256_bytes(raw),
        )

    @classmethod
    def from_file(cls, path: str | Path) -> "RamFirmware":
        p = Path(path)
        return cls.from_bytes(p.read_bytes(), source_path=p)

    @property
    def fw_ver_str(self) -> str:
        return self.fw_ver.rstrip(b"\x00").decode("latin1")

    @property
    def build_date_str(self) -> str:
        return self.build_date.rstrip(b"\x00").decode("latin1")

    def find_region(self, va: int, size: int = 1) -> RamRegion:
        for r in self.regions:
            if r.contains(va, size):
                return r
        raise ContainerError(
            f"Address range [0x{va:08x}, 0x{va + size:08x}) not inside any firmware region"
        )

    def read(self, va: int, size: int) -> bytes:
        return self.find_region(va, size).read(va, size)

    def write(self, va: int, data: bytes) -> RamRegion:
        reg = self.find_region(va, len(data))
        reg.write(va, data)
        return reg

    def to_bytes(self) -> tuple[bytes, Dict[str, object]]:
        """Serialize back into a valid Connac3 firmware binary.

        Automatically computes exact hardware PDA MISR footers (0x10921111)
        for all encrypted regions and updates the global trailer CRC32.
        """
        out = bytearray()
        hdrs = bytearray()
        modified_regions: List[int] = []
        region_pda_crcs: Dict[str, str] = {}

        # Reject overlapping region address ranges (e.g. from unintended resize in repack).
        spans = sorted(
            ((r.addr, r.end_addr, r.index) for r in self.regions if len(r.payload) > 0),
            key=lambda x: (x[0], x[1]),
        )
        for (s0, e0, i0), (s1, _e1, i1) in zip(spans, spans[1:]):
            if s1 < e0:
                raise ContainerError(
                    f"Regions r{i0} [0x{s0:08x}, 0x{e0:08x}) and r{i1} (start 0x{s1:08x}) overlap"
                )

        for r in self.regions:
            cur_sha = sha256_bytes(bytes(r.payload))
            if r.modified or (cur_sha != r.original_payload_sha256):
                modified_regions.append(r.index)

            if r.encrypted:
                enc_body = _aes_cbc_zero(bytes(r.payload), encrypt=True)
                footer = compute_pda_footer(enc_body)
                r.pda_footer = footer
                region_pda_crcs[str(r.index)] = f"0x{struct.unpack('<I', footer[12:16])[0]:08x}"
                blob = enc_body + footer
            else:
                blob = bytes(r.payload)

            out.extend(blob)
            hdrs.extend(
                struct.pack(
                    "<6IB",
                    r.decomp_crc,
                    r.decomp_len,
                    r.decomp_blk_sz,
                    r.rsv0,
                    r.addr,
                    len(blob),
                    r.feature_set,
                )
            )
            hdrs.extend(r.tail_hdr_extra)

        out.extend(self.metadata)
        out.extend(hdrs)

        trailer_wo_crc = (
            bytes([self.chip_id, self.eco_code, len(self.regions), self.format_ver, self.format_flag])
            + self.rsv_trailer
            + self.fw_ver
            + self.build_date
        )
        out.extend(trailer_wo_crc)
        crc = zlib.crc32(out) & 0xFFFFFFFF
        out.extend(struct.pack("<I", crc))

        final_bytes = bytes(out)
        report = {
            "size": len(final_bytes),
            "sha256": sha256_bytes(final_bytes),
            "bit_exact_with_source": sha256_bytes(final_bytes) == self.source_sha256,
            "trailer_crc32": f"0x{crc:08x}",
            "modified_regions": modified_regions,
            "region_pda_misr": region_pda_crcs,
        }
        return final_bytes, report


@dataclass
class RomPatchSection:
    index: int
    sec_type: int
    offs: int
    size: int
    addr: int
    length: int
    sec_key_idx: int
    align_len: int
    rsv: bytes
    payload: bytearray
    modified: bool = False

    @property
    def encrypted_aes(self) -> bool:
        return ((self.sec_key_idx >> 24) & 0xFF) == PATCH_ENC_AES


@dataclass
class RomPatchFirmware:
    header: bytes  # 96-byte mt7996_patch_hdr
    sections: List[RomPatchSection]
    source_sha256: str = ""

    @classmethod
    def from_bytes(cls, raw: bytes) -> "RomPatchFirmware":
        if len(raw) < PATCH_HDR_SIZE:
            raise ContainerError(f"ROM patch too small ({len(raw)} bytes)")
        hdr = raw[:PATCH_HDR_SIZE]
        (n_region,) = struct.unpack_from(">I", hdr, 44)
        if len(raw) < PATCH_HDR_SIZE + n_region * PATCH_SEC_SIZE:
            raise ContainerError(f"Truncated ROM patch section table (n_region={n_region})")

        sections: List[RomPatchSection] = []
        for i in range(n_region):
            off_h = PATCH_HDR_SIZE + i * PATCH_SEC_SIZE
            shdr = raw[off_h : off_h + PATCH_SEC_SIZE]
            st, offs, sz, addr, rlen, key, alen = struct.unpack_from(">7I", shdr, 0)
            rsv = shdr[28:64]
            if offs + rlen > len(raw):
                raise ContainerError(f"ROM patch section {i} overflows file")
            blob = raw[offs : offs + rlen]
            if ((key >> 24) & 0xFF) == PATCH_ENC_AES:
                dec = _aes_cbc_zero(blob, encrypt=False)
            else:
                dec = blob
            sections.append(
                RomPatchSection(
                    index=i,
                    sec_type=st,
                    offs=offs,
                    size=sz,
                    addr=addr,
                    length=rlen,
                    sec_key_idx=key,
                    align_len=alen,
                    rsv=rsv,
                    payload=bytearray(dec),
                )
            )
        return cls(header=hdr, sections=sections, source_sha256=sha256_bytes(raw))

    @classmethod
    def from_file(cls, path: str | Path) -> "RomPatchFirmware":
        return cls.from_bytes(Path(path).read_bytes())

    def to_bytes(self) -> bytes:
        hdr = bytearray(self.header)
        struct.pack_into(">I", hdr, 44, len(self.sections))
        sec_tbl = bytearray()
        body = bytearray()
        base_off = PATCH_HDR_SIZE + len(self.sections) * PATCH_SEC_SIZE
        for s in self.sections:
            blob = _aes_cbc_zero(bytes(s.payload), encrypt=True) if s.encrypted_aes else bytes(s.payload)
            offs = base_off + len(body)
            sec_tbl.extend(
                struct.pack(
                    ">7I",
                    s.sec_type,
                    offs,
                    len(blob),
                    s.addr,
                    len(blob),
                    s.sec_key_idx,
                    s.align_len,
                )
            )
            sec_tbl.extend(s.rsv)
            body.extend(blob)
        return bytes(hdr) + bytes(sec_tbl) + bytes(body)
