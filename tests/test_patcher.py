"""Unit tests for Nax-SpouseBeauty .pamt/.paz reader and safe in-place patcher."""

from __future__ import annotations

import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from pamt import PamtArchive
from patcher import (
    BACKUP_BIN_FILENAME,
    STATE_FILENAME,
    ReplacementSpec,
    apply_inplace_patch,
    sha256_file,
    uninstall_inplace_patch,
)


def _build_synthetic_group(tmp_path) -> str:
    """Create a minimal valid 0.pamt + 0.paz directory matching Crimson Desert's format."""
    grp = tmp_path / "0009"
    grp.mkdir()

    # Vanilla 0.paz with two 16-byte-aligned files
    file0 = b"DDS " + b"\x11" * 20  # 24 bytes -> padded to 32
    file1 = b"DDS " + b"\x22" * 20  # 24 bytes -> padded to 32
    paz0_bytes = file0 + b"\x00" * 8 + file1 + b"\x00" * 8
    (grp / "0.paz").write_bytes(paz0_bytes)

    fdir_str = b"character/texture"
    fdir_buf = bytes([0, len(fdir_str)]) + fdir_str

    n0 = b"phw_00_head_0001"
    n1 = b"phw_00_nude_00_0001"
    fname_buf = bytes([0, len(n0)]) + n0 + bytes([0, len(n1)]) + n1
    n1_off = 2 + len(n0)

    ext_buf = b"\x00.dds\x00"

    pamt = bytearray()
    pamt += struct.pack("<III", 0x0CCD2BC0, 1, 0x610E0232)
    pamt += struct.pack("<III", 0, 0x12345678, len(paz0_bytes))
    pamt += struct.pack("<I", len(fdir_buf)) + fdir_buf
    pamt += struct.pack("<I", len(fname_buf)) + fname_buf
    pamt += struct.pack("<I", 1)
    pamt += struct.pack("<IIII", 0xAABBCCDD, 0, 0, 2)
    pamt += struct.pack("<I", 2)
    pamt += struct.pack("<IIIIHBB", 0, 0, len(file0), len(file0), 0, 0x01, 1)
    pamt += struct.pack("<IIIIHBB", n1_off, 32, len(file1), len(file1), 0, 0x01, 1)
    pamt += struct.pack("<I", len(ext_buf)) + ext_buf

    (grp / "0.pamt").write_bytes(bytes(pamt))
    return str(grp)


def test_inplace_patch_leaves_pamt_untouched_and_uninstall_restores_exact_vanilla(tmp_path):
    grp = _build_synthetic_group(tmp_path)
    pamt_path = os.path.join(grp, "0.pamt")
    paz0_path = os.path.join(grp, "0.paz")
    orig_pamt_sha = sha256_file(pamt_path)
    orig_paz0_sha = sha256_file(paz0_path)

    new_dds = b"DDS " + b"\xAB" * 20  # exact 24 bytes
    state = apply_inplace_patch(
        grp,
        [ReplacementSpec("character/texture/phw_00_head_0001.dds", new_dds)],
    )

    # 0.pamt MUST NOT change by even a single byte
    assert sha256_file(pamt_path) == orig_pamt_sha
    assert state["patched_count"] == 1

    arc = PamtArchive(grp)
    e0 = arc.find("character/texture/phw_00_head_0001.dds")
    e1 = arc.find("character/texture/phw_00_nude_00_0001.dds")
    assert e0 is not None and arc.read_uncompressed_dds(e0) == new_dds
    assert e1 is not None and arc.read_uncompressed_dds(e1) == b"DDS " + b"\x22" * 20

    # Uninstall restores exact byte-for-byte vanilla 0.paz
    assert uninstall_inplace_patch(grp) is True
    assert sha256_file(paz0_path) == orig_paz0_sha
    assert sha256_file(pamt_path) == orig_pamt_sha
    assert not os.path.exists(os.path.join(grp, BACKUP_BIN_FILENAME))
    assert not os.path.exists(os.path.join(grp, STATE_FILENAME))


def test_inplace_patch_fails_midway_original_paz_unchanged(tmp_path):
    grp = _build_synthetic_group(tmp_path)
    paz0_path = os.path.join(grp, "0.paz")
    orig_paz0_sha = sha256_file(paz0_path)

    with pytest.raises(IOError):
        apply_inplace_patch(
            grp,
            [
                ReplacementSpec("character/texture/phw_00_head_0001.dds", b"DDS " + b"\xAA" * 20),
                ReplacementSpec("character/texture/phw_00_nude_00_0001.dds", b"DDS " + b"\xBB" * 20),
            ],
            _fail_after_count=1,
        )

    assert sha256_file(paz0_path) == orig_paz0_sha
    assert not os.path.exists(os.path.join(grp, BACKUP_BIN_FILENAME))


def test_inplace_patch_rejects_size_mismatch_without_touching_disk(tmp_path):
    grp = _build_synthetic_group(tmp_path)
    paz0_path = os.path.join(grp, "0.paz")
    orig_paz0_sha = sha256_file(paz0_path)

    with pytest.raises(ValueError):
        apply_inplace_patch(
            grp,
            [ReplacementSpec("character/texture/phw_00_head_0001.dds", b"DDS " + b"\xAA" * 24)],
        )

    assert sha256_file(paz0_path) == orig_paz0_sha


def test_reapply_inplace_patch_preserves_pristine_vanilla_backup(tmp_path):
    grp = _build_synthetic_group(tmp_path)
    paz0_path = os.path.join(grp, "0.paz")
    orig_paz0_sha = sha256_file(paz0_path)

    apply_inplace_patch(grp, [ReplacementSpec("character/texture/phw_00_head_0001.dds", b"DDS " + b"\x01" * 20)])
    apply_inplace_patch(grp, [ReplacementSpec("character/texture/phw_00_head_0001.dds", b"DDS " + b"\x02" * 20)])

    arc = PamtArchive(grp)
    e0 = arc.find("character/texture/phw_00_head_0001.dds")
    assert e0 is not None and arc.read_uncompressed_dds(e0) == b"DDS " + b"\x02" * 20

    assert uninstall_inplace_patch(grp) is True
    assert sha256_file(paz0_path) == orig_paz0_sha
