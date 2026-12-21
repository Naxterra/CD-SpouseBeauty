"""Unit tests for Nax-SpouseBeauty exact-size LZ4 skeleton (.pabc) patcher."""

from __future__ import annotations

import os
import struct
import sys

import lz4.block
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from skeleton_patcher import (
    PABC_RECORD_SIZE,
    compress_lz4_exact_size,
    enhance_pabc_proportions,
    is_target_adult_pabc,
    parse_pab_bone_hashes,
)


def _make_identity_record(bone_hash: int) -> bytes:
    """Build a synthetic 196-byte .pabc bone record with identity M0/M1/M2."""
    fl = [0.0] * 48
    # M0 identity 4x4
    fl[0] = fl[5] = fl[10] = fl[15] = 1.0
    # M1 identity 4x4
    fl[16] = fl[21] = fl[26] = fl[31] = 1.0
    # M2: local_scale(1,1,1), quat(0,0,0,1), trans(0,0,0), scale(1,1,1), parent_inv(1,1,1)
    fl[32] = fl[33] = fl[34] = 1.0
    fl[38] = 1.0
    fl[42] = fl[43] = fl[44] = 1.0
    fl[45] = fl[46] = fl[47] = 1.0
    return struct.pack("<I48f", bone_hash, *fl)


def test_adult_pabc_filter_excludes_child_elderly_and_heavy():
    assert is_target_adult_pabc("phw_00_nude_00_0001") is True
    assert is_target_adult_pabc("phw_00_nude_01_0001") is True
    assert is_target_adult_pabc("phw_00_nude_20_0001") is True
    assert is_target_adult_pabc("cd_phw_00_nude_chest_01") is True
    assert is_target_adult_pabc("cd_phw_00_nude_foot_heel_01") is True
    # Excluded non-targets: child/girl, elderly, and already fuller/heavy
    assert is_target_adult_pabc("phw_00_nude_40_6001") is False
    assert is_target_adult_pabc("phw_00_nude_00_4001") is False
    assert is_target_adult_pabc("phw_00_nude_10_0001") is False
    assert is_target_adult_pabc("phm_00_nude_00_0001") is False


def test_lz4_exact_size_roundtrip_matches_target_bytes():
    # Build compressible structured payload resembling .pabc float tables
    raw = b"".join(_make_identity_record(0x1000 + i) for i in range(60))
    hc = lz4.block.compress(raw, mode="high_compression", compression=12, store_size=False)

    for extra in (0, 1, 2, 3, 7, 15, 64, 512, 2048):
        target = len(hc) + extra
        exact = compress_lz4_exact_size(raw, target)
        assert len(exact) == target
        assert lz4.block.decompress(exact, uncompressed_size=len(raw)) == raw

    # Reject impossible target smaller than HC output
    with pytest.raises(ValueError):
        compress_lz4_exact_size(raw, len(hc) - 1)


def test_pabc_par4_and_par5_proportion_scaling_updates_matrices_and_child_inverse():
    h_chest = 0x150ECE39
    h_chest_sub = 0xDAE09A85
    h_head = 0xDEADBEEF
    bone_map = {
        h_chest: "Bip01 L Chest",
        h_chest_sub: "Bip01 L Chest_sub",
        h_head: "Bip01 Head",
    }

    table = _make_identity_record(h_chest) + _make_identity_record(h_chest_sub) + _make_identity_record(h_head)
    par4 = b"PAR 4\x01\x00\x01" + bytes(range(2, 10)) + struct.pack("<I", 3) + table + struct.pack("<I", 0x12345678)
    par5 = (
        b"PAR 5\x01\x00\x01"
        + bytes(range(2, 10))
        + struct.pack("<I", 3)
        + table
        + struct.pack("<II", 0xAABBCCDD, 3)
        + table
    )

    out4 = enhance_pabc_proportions(par4, "standard", bone_map)
    assert len(out4) == len(par4)
    # Check Chest M0 diagonal & M2 scale = (1.18, 1.15, 1.15)
    fl_chest = struct.unpack_from("<48f", out4, 20 + 4)
    assert abs(fl_chest[0] - 1.18) < 1e-5
    assert abs(fl_chest[5] - 1.15) < 1e-5
    assert abs(fl_chest[10] - 1.15) < 1e-5
    assert abs(fl_chest[42] - 1.18) < 1e-5
    assert abs(fl_chest[43] - 1.15) < 1e-5
    assert abs(fl_chest[44] - 1.15) < 1e-5

    # Check Chest_sub has scale (1.06, 1.05, 1.05) AND parent_inv (1/1.18, 1/1.15, 1/1.15)
    fl_sub = struct.unpack_from("<48f", out4, 20 + PABC_RECORD_SIZE + 4)
    assert abs(fl_sub[42] - 1.06) < 1e-5
    assert abs(fl_sub[45] - (1.0 / 1.18)) < 1e-5
    assert abs(fl_sub[46] - (1.0 / 1.15)) < 1e-5

    # Idempotency: applying enhance_pabc_proportions a second time must never double-stack scales
    out4_twice = enhance_pabc_proportions(out4, "standard", bone_map)
    fl_chest_twice = struct.unpack_from("<48f", out4_twice, 20 + 4)
    assert abs(fl_chest_twice[0] - 1.18) < 1e-5
    assert abs(fl_chest_twice[42] - 1.18) < 1e-5

    # Non-target bone (Bip01 Head) must remain bit-exact untouched
    head_off = 20 + 2 * PABC_RECORD_SIZE
    assert out4[head_off : head_off + PABC_RECORD_SIZE] == par4[head_off : head_off + PABC_RECORD_SIZE]

    # PAR 5 must update BOTH Pose A and Pose B identically
    out5 = enhance_pabc_proportions(par5, "standard", bone_map)
    assert len(out5) == len(par5)
    pose_b_off = 20 + 3 * PABC_RECORD_SIZE + 8
    assert out5[20 : 20 + 3 * PABC_RECORD_SIZE] == out5[pose_b_off : pose_b_off + 3 * PABC_RECORD_SIZE]


def test_parse_pab_bone_hashes_reads_synthetic_header():
    name = b"Bip01 L Chest"
    payload = b"\x00" * 296
    raw_pab = (
        b"PAR \x01\x05\x00\x01"
        + bytes(range(2, 10))
        + struct.pack("<IH", 23, 1)
        + struct.pack("<IB", 0x150ECE39, len(name))
        + name
        + struct.pack("<i", 40)
        + payload
    )
    parsed = parse_pab_bone_hashes(raw_pab)
    assert parsed == {0x150ECE39: "Bip01 L Chest"}
