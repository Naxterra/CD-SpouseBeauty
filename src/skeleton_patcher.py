"""Exact-size LZ4 skeleton variation (.pabc) proportion patcher for Crimson Desert.

Patches adult female body proportion .pabc files under
character/binary/skeletonvariation/1_pc/2_phw/nude/ in-place at their exact
vanilla LZ4-compressed byte lengths so 0009/0.pamt and meta/0.papgt stay 100%
byte-for-byte vanilla.

Strictly excludes child/girl (phw_00_nude_40_6001.pabc), elderly
(phw_00_nude_00_4001.pabc), and heavy/curvy (phw_00_nude_10_0001.pabc) files.
"""

from __future__ import annotations

import struct
from typing import Dict, List, Tuple

import lz4.block

PABC_RECORD_SIZE = 196
PABC_HEADER_SIZE = 20

# Adult female nude/*.pabc targets mapped to their proportion profile.
# Excluded on purpose:
#   - phw_00_nude_40_6001.pabc (child/girl body)
#   - phw_00_nude_00_4001.pabc (elderly female body)
#   - phw_00_nude_10_0001.pabc (already fuller/heavy body)
TARGET_ADULT_PABC_PROFILES: Dict[str, str] = {
    "phw_00_nude_00_0001": "standard",
    "phw_00_nude_01_0001": "athletic",
    "phw_00_nude_20_0001": "slender",
    "cd_phw_00_nude_chest_01": "standard",
    "cd_phw_00_nude_foot_heel_01": "standard",
    "cd_phw_00_nude_foot_heel_02": "standard",
    "cd_phw_00_nude_foot_heel_03": "standard",
}

# Multiplicative (sx, sy, sz) factors applied to vanilla bone scales per profile.
# Calibrated against Pearl Abyss's own 10_0001 (1.29x chest) and 01_0001 (1.08x chest)
# so proportions look naturally womanly and avoid clipping through robes or armor.
PROPORTION_PROFILES: Dict[str, Dict[str, Tuple[float, float, float]]] = {
    "standard": {
        "Bip01 L Chest": (1.18, 1.15, 1.15),
        "Bip01 R Chest": (1.18, 1.15, 1.15),
        "Bip01 L Chest_sub": (1.06, 1.05, 1.05),
        "Bip01 R Chest_sub": (1.06, 1.05, 1.05),
        "Bip01 Spine_Sub": (0.91, 0.90, 0.91),
        "Bip01 Pelvis_Sub": (1.10, 1.10, 1.12),
        "Bip01 L Pelvis_Sub": (1.08, 1.08, 1.08),
        "Bip01 R Pelvis_Sub": (1.08, 1.08, 1.08),
        "Bip01 L Hip": (1.16, 1.16, 1.18),
        "Bip01 R Hip": (1.16, 1.16, 1.18),
        "Bip01 L Thigh_Side": (1.14, 1.14, 1.14),
        "Bip01 R Thigh_Side": (1.14, 1.14, 1.14),
        "Bip01 L Thigh_Front": (1.12, 1.12, 1.12),
        "Bip01 R Thigh_Front": (1.12, 1.12, 1.12),
        "Bip01 L Thigh_In": (1.10, 1.10, 1.10),
        "Bip01 R Thigh_In": (1.10, 1.10, 1.10),
    },
    "athletic": {
        "Bip01 L Chest": (1.14, 1.12, 1.12),
        "Bip01 R Chest": (1.14, 1.12, 1.12),
        "Bip01 L Chest_sub": (1.04, 1.04, 1.04),
        "Bip01 R Chest_sub": (1.04, 1.04, 1.04),
        "Bip01 Spine_Sub": (0.92, 0.92, 0.92),
        "Bip01 Pelvis_Sub": (1.08, 1.08, 1.10),
        "Bip01 L Pelvis_Sub": (1.06, 1.06, 1.06),
        "Bip01 R Pelvis_Sub": (1.06, 1.06, 1.06),
        "Bip01 L Hip": (1.13, 1.13, 1.15),
        "Bip01 R Hip": (1.13, 1.13, 1.15),
        "Bip01 L Thigh_Side": (1.12, 1.12, 1.12),
        "Bip01 R Thigh_Side": (1.12, 1.12, 1.12),
        "Bip01 L Thigh_Front": (1.10, 1.10, 1.10),
        "Bip01 R Thigh_Front": (1.10, 1.10, 1.10),
        "Bip01 L Thigh_In": (1.08, 1.08, 1.08),
        "Bip01 R Thigh_In": (1.08, 1.08, 1.08),
    },
    "slender": {
        "Bip01 L Chest": (1.20, 1.16, 1.16),
        "Bip01 R Chest": (1.20, 1.16, 1.16),
        "Bip01 L Chest_sub": (1.06, 1.05, 1.05),
        "Bip01 R Chest_sub": (1.06, 1.05, 1.05),
        "Bip01 Spine_Sub": (0.92, 0.91, 0.92),
        "Bip01 Pelvis_Sub": (1.10, 1.10, 1.12),
        "Bip01 L Pelvis_Sub": (1.08, 1.08, 1.08),
        "Bip01 R Pelvis_Sub": (1.08, 1.08, 1.08),
        "Bip01 L Hip": (1.16, 1.16, 1.18),
        "Bip01 R Hip": (1.16, 1.16, 1.18),
        "Bip01 L Thigh_Side": (1.14, 1.14, 1.14),
        "Bip01 R Thigh_Side": (1.14, 1.14, 1.14),
        "Bip01 L Thigh_Front": (1.12, 1.12, 1.12),
        "Bip01 R Thigh_Front": (1.12, 1.12, 1.12),
        "Bip01 L Thigh_In": (1.10, 1.10, 1.10),
        "Bip01 R Thigh_In": (1.10, 1.10, 1.10),
    },
}

# Child -> parent relationship for updating M2[13..16] inverse-parent scale compensation
_CHILD_PARENT_BONE: Dict[str, str] = {
    "Bip01 L Chest_sub": "Bip01 L Chest",
    "Bip01 R Chest_sub": "Bip01 R Chest",
    "Bip01 L Hip": "Bip01 Pelvis_Sub",
    "Bip01 R Hip": "Bip01 Pelvis_Sub",
}


def is_target_adult_pabc(name: str) -> bool:
    """Return True if a .pabc stem is an adult female body variation target."""
    return name.lower() in TARGET_ADULT_PABC_PROFILES


def parse_pab_bone_hashes(raw_pab: bytes) -> Dict[int, str]:
    """Parse bone hash -> ASCII bone name table from uncompressed phw_01.pab."""
    if len(raw_pab) < 22 or not raw_pab.startswith(b"PAR "):
        raise ValueError("Invalid .pab header")
    bone_count = struct.unpack_from("<H", raw_pab, 20)[0]
    pos = 22
    result: Dict[int, str] = {}
    for _ in range(bone_count):
        if pos + 5 > len(raw_pab):
            raise ValueError(f"Truncated .pab bone record at offset {pos}")
        bhash = struct.unpack_from("<I", raw_pab, pos)[0]
        nlen = raw_pab[pos + 4]
        name_end = pos + 5 + nlen
        if name_end + 4 + 296 > len(raw_pab):
            raise ValueError(f"Truncated .pab bone payload at offset {pos}")
        bname = raw_pab[pos + 5 : name_end].decode("ascii", errors="replace")
        result[bhash] = bname
        pos = name_end + 4 + 296
    return result


def _parse_pabc_tables(raw: bytes) -> List[Tuple[int, int]]:
    """Return list of (table_offset, record_count) for PAR 4 (1 table) or PAR 5 (2 tables)."""
    if len(raw) < PABC_HEADER_SIZE or not raw.startswith(b"PAR "):
        raise ValueError("Invalid .pabc header")
    ver = chr(raw[4])
    cnt = struct.unpack_from("<I", raw, 16)[0]
    table_bytes = cnt * PABC_RECORD_SIZE

    if ver == "4":
        expected = PABC_HEADER_SIZE + table_bytes + 4
        if len(raw) != expected:
            raise ValueError(f"Unexpected PAR 4 .pabc length {len(raw)}, expected {expected}")
        return [(PABC_HEADER_SIZE, cnt)]
    if ver == "5":
        mid = PABC_HEADER_SIZE + table_bytes
        if mid + 8 > len(raw):
            raise ValueError("Truncated PAR 5 .pabc mid-header")
        cnt2 = struct.unpack_from("<I", raw, mid + 4)[0]
        expected = mid + 8 + cnt2 * PABC_RECORD_SIZE
        if len(raw) != expected:
            raise ValueError(f"Unexpected PAR 5 .pabc length {len(raw)}, expected {expected}")
        return [(PABC_HEADER_SIZE, cnt), (mid + 8, cnt2)]
    raise ValueError(f"Unsupported .pabc PAR version: {ver!r}")


def enhance_pabc_proportions(
    raw: bytes,
    profile_name: str,
    bone_hash_map: Dict[int, str],
) -> bytes:
    """Apply multiplicative bone scale adjustments to a PAR 4 or PAR 5 .pabc buffer.

    Updates both M0 (model-space bind matrix rows 0..2) and M2[10..13] (explicit bone
    scale) consistently, plus M2[13..16] (parent-inverse compensation) for Chest_sub.
    """
    if profile_name not in PROPORTION_PROFILES:
        raise ValueError(f"Unknown proportion profile: {profile_name}")
    scales = PROPORTION_PROFILES[profile_name]
    tables = _parse_pabc_tables(raw)

    buf = bytearray(raw)
    for table_off, count in tables:
        for i in range(count):
            rec_off = table_off + i * PABC_RECORD_SIZE
            bhash = struct.unpack_from("<I", buf, rec_off)[0]
            bname = bone_hash_map.get(bhash)
            if not bname or bname not in scales:
                continue

            fx, fy, fz = scales[bname]
            fl = list(struct.unpack_from("<48f", buf, rec_off + 4))

            # Normalize existing M0 basis rows to unit length first so repeated patching
            # can NEVER double-stack scales on top of an already-patched .pabc!
            for row_idx, target_f in ((0, fx), (4, fy), (8, fz)):
                r0, r1, r2 = fl[row_idx], fl[row_idx + 1], fl[row_idx + 2]
                rlen = (r0 * r0 + r1 * r1 + r2 * r2) ** 0.5
                if rlen > 1e-6:
                    scale_ratio = target_f / rlen
                    fl[row_idx] = r0 * scale_ratio
                    fl[row_idx + 1] = r1 * scale_ratio
                    fl[row_idx + 2] = r2 * scale_ratio

            # Set M2[10..13] explicit bone scale idempotently
            fl[42] = fx
            fl[43] = fy
            fl[44] = fz

            # Set M2[13..16] parent-inverse scale compensation idempotently
            parent_name = _CHILD_PARENT_BONE.get(bname)
            if parent_name and parent_name in scales:
                pfx, pfy, pfz = scales[parent_name]
                fl[45] = 1.0 / pfx
                fl[46] = 1.0 / pfy
                fl[47] = 1.0 / pfz

            struct.pack_into("<48f", buf, rec_off + 4, *fl)

    return bytes(buf)


def _decode_lz4_sequences(block: bytes) -> List[Tuple[bytes, int, int]]:
    """Parse a valid raw LZ4 block into a list of (literals, match_offset, match_len) tuples."""
    seqs: List[Tuple[bytes, int, int]] = []
    pos = 0
    n = len(block)
    while pos < n:
        token = block[pos]
        pos += 1
        lit_len = token >> 4
        if lit_len == 15:
            while True:
                b = block[pos]
                pos += 1
                lit_len += b
                if b != 255:
                    break
        lits = block[pos : pos + lit_len]
        pos += lit_len
        if pos >= n:
            seqs.append((lits, 0, 0))
            break
        offset = block[pos] | (block[pos + 1] << 8)
        pos += 2
        match_len = (token & 0x0F) + 4
        if (token & 0x0F) == 15:
            while True:
                b = block[pos]
                pos += 1
                match_len += b
                if b != 255:
                    break
        seqs.append((lits, offset, match_len))
    return seqs


def _encode_lz4_sequences(seqs: List[Tuple[bytes, int, int]]) -> bytes:
    """Serialize a list of (literals, match_offset, match_len) tuples into a raw LZ4 block."""
    out = bytearray()
    last_idx = len(seqs) - 1
    for i, (lits, offset, match_len) in enumerate(seqs):
        lit_len = len(lits)
        lit_nib = 15 if lit_len >= 15 else lit_len
        if i == last_idx and match_len == 0:
            out.append(lit_nib << 4)
            if lit_len >= 15:
                rem = lit_len - 15
                while rem >= 255:
                    out.append(255)
                    rem -= 255
                out.append(rem)
            out.extend(lits)
        else:
            ml_code = match_len - 4
            ml_nib = 15 if ml_code >= 15 else ml_code
            out.append((lit_nib << 4) | ml_nib)
            if lit_len >= 15:
                rem = lit_len - 15
                while rem >= 255:
                    out.append(255)
                    rem -= 255
                out.append(rem)
            out.extend(lits)
            out.append(offset & 0xFF)
            out.append((offset >> 8) & 0xFF)
            if ml_code >= 15:
                rem = ml_code - 15
                while rem >= 255:
                    out.append(255)
                    rem -= 255
                out.append(rem)
    return bytes(out)


def _seq_encoded_len(lit_len: int, match_len: int, is_last: bool) -> int:
    """Return exact compressed byte length of a single LZ4 sequence."""
    size = 1 + lit_len
    if lit_len >= 15:
        size += 1 + (lit_len - 15) // 255
    if not (is_last and match_len == 0):
        size += 2
        ml_code = match_len - 4
        if ml_code >= 15:
            size += 1 + (ml_code - 15) // 255
    return size


def compress_lz4_exact_size(raw: bytes, target_size: int) -> bytes:
    """Compress raw bytes into a valid raw LZ4 block of exact length target_size.

    Starts from LZ4 high-compression (level 12) and selectively expands or shortens
    match sequences into literals until the encoded stream matches target_size
    to the exact byte, then verifies lossless round-trip decompression.
    """
    hc = lz4.block.compress(raw, mode="high_compression", compression=12, store_size=False)
    if len(hc) > target_size:
        raise ValueError(
            f"LZ4 HC output ({len(hc)} B) exceeds vanilla slot size ({target_size} B)"
        )
    if len(hc) == target_size:
        return hc

    seqs = _decode_lz4_sequences(hc)
    # Track uncompressed offset at the start of every sequence's match
    raw_pos = 0
    match_starts: List[int] = []
    for lits, _, match_len in seqs:
        raw_pos += len(lits)
        match_starts.append(raw_pos)
        raw_pos += match_len

    cur_size = len(hc)
    needed = target_size - cur_size

    # Pass 1: expand whole matches into merged literals while needed >= 3
    # Walk backwards so merging into the next sequence's literals stays O(1)
    i = len(seqs) - 2
    while i >= 0 and needed > 0:
        lits_i, off_i, ml_i = seqs[i]
        lits_next, off_next, ml_next = seqs[i + 1]
        is_next_last = (i + 1) == len(seqs) - 1

        old_cost = _seq_encoded_len(len(lits_i), ml_i, False) + _seq_encoded_len(
            len(lits_next), ml_next, is_next_last
        )
        merged_lits_len = len(lits_i) + ml_i + len(lits_next)
        new_cost = _seq_encoded_len(merged_lits_len, ml_next, is_next_last)
        delta = new_cost - old_cost

        if 0 < delta <= needed:
            match_bytes = raw[match_starts[i] : match_starts[i] + ml_i]
            seqs[i + 1] = (lits_i + match_bytes + lits_next, off_next, ml_next)
            seqs.pop(i)
            match_starts.pop(i)
            needed -= delta
            i = min(i - 1, len(seqs) - 2)
            continue

        # Pass 2 (fine-grained +1 B steps): shorten match_len by 1 byte if ml_i > 4
        while ml_i > 4 and needed > 0:
            old_c = _seq_encoded_len(len(lits_i), ml_i, False) + _seq_encoded_len(
                len(lits_next), ml_next, is_next_last
            )
            new_c = _seq_encoded_len(len(lits_i), ml_i - 1, False) + _seq_encoded_len(
                len(lits_next) + 1, ml_next, is_next_last
            )
            step_delta = new_c - old_c
            if 0 <= step_delta <= needed:
                moved_byte = raw[match_starts[i] + ml_i - 1 : match_starts[i] + ml_i]
                ml_i -= 1
                lits_next = moved_byte + lits_next
                seqs[i] = (lits_i, off_i, ml_i)
                seqs[i + 1] = (lits_next, off_next, ml_next)
                needed -= step_delta
            else:
                break
        i -= 1

    if needed != 0:
        raise RuntimeError(
            f"Could not pad LZ4 block to exact target_size={target_size} (remaining delta={needed} B)"
        )

    out = _encode_lz4_sequences(seqs)
    if len(out) != target_size:
        raise RuntimeError(f"Internal LZ4 size mismatch: got {len(out)}, expected {target_size}")

    # Mandatory lossless round-trip verification before returning
    check = lz4.block.decompress(out, uncompressed_size=len(raw))
    if check != raw:
        raise RuntimeError("LZ4 exact-size round-trip verification failed")
    return out
