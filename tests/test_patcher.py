"""Unit tests for Nax-SpouseBeauty .pamt/.paz reader and safe patcher."""

from __future__ import annotations

import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from pamt import PamtArchive
from patcher import (
    ALIGN_BYTES,
    BACKUP_SUFFIX,
    ReplacementSpec,
    apply_patch,
    sha256_file,
    uninstall_patch,
)


def _build_synthetic_group(tmp_path) -> str:
    """Create a minimal valid 0.pamt + 0.paz directory matching Crimson Desert's format."""
    grp = tmp_path / "0009"
    grp.mkdir()

    # Vanilla 0.paz with two 16-byte-aligned files
    file0 = b"DDS " + b"\x11" * 20  # 24 bytes -> padded to 32
    file1 = b"\x22" * 17  # 17 bytes -> padded to 32
    paz0_bytes = file0 + b"\x00" * 8 + file1 + b"\x00" * 15
    (grp / "0.paz").write_bytes(paz0_bytes)

    # Folder trie: "character/texture"
    fdir_str = b"character/texture"
    fdir_buf = bytes([0, len(fdir_str)]) + fdir_str

    # File name trie: "phw_00_head_0001" and "phw_00_nude_00_0001"
    n0 = b"phw_00_head_0001"
    n1 = b"phw_00_nude_00_0001"
    fname_buf = bytes([0, len(n0)]) + n0 + bytes([0, len(n1)]) + n1
    n1_off = 2 + len(n0)

    # Extension table: "\x00.dds\x00.paccd\x00" (index 1 = .dds, index 2 = .paccd)
    ext_buf = b"\x00.dds\x00.paccd\x00"

    pamt = bytearray()
    pamt += struct.pack("<III", 0x0CCD2BC0, 1, 0x610E0232)  # header
    pamt += struct.pack("<III", 0, 0x12345678, len(paz0_bytes))  # paz[0]
    pamt += struct.pack("<I", len(fdir_buf)) + fdir_buf
    pamt += struct.pack("<I", len(fname_buf)) + fname_buf
    pamt += struct.pack("<I", 1)  # folder_count = 1
    pamt += struct.pack("<IIII", 0xAABBCCDD, 0, 0, 2)  # folder[0]
    pamt += struct.pack("<I", 2)  # total_files = 2
    pamt += struct.pack("<IIIIHBB", 0, 0, len(file0), len(file0), 0, 0x01, 1)
    pamt += struct.pack("<IIIIHBB", n1_off, 32, len(file1), len(file1), 0, 0x00, 2)
    pamt += struct.pack("<I", len(ext_buf)) + ext_buf

    (grp / "0.pamt").write_bytes(bytes(pamt))
    return str(grp)


def test_patch_and_uninstall_restores_exact_vanilla_bytes(tmp_path):
    grp = _build_synthetic_group(tmp_path)
    pamt_path = os.path.join(grp, "0.pamt")
    paz0_path = os.path.join(grp, "0.paz")
    orig_pamt_sha = sha256_file(pamt_path)
    orig_paz0_sha = sha256_file(paz0_path)

    new_dds = b"DDS " + b"\xAB" * 45  # 49 bytes -> aligned to 64
    state = apply_patch(
        grp,
        [ReplacementSpec("character/texture/phw_00_head_0001.dds", new_dds, flags=0x01)],
    )

    # Vanilla 0.paz must be untouched
    assert sha256_file(paz0_path) == orig_paz0_sha
    assert state["mod_paz_id"] == 1
    assert state["mod_paz_size"] == 64
    assert state["mod_paz_size"] % ALIGN_BYTES == 0

    # Patched 0.pamt parses cleanly and serves new DDS while preserving untouched entries
    arc = PamtArchive(grp)
    assert len(arc.paz_list) == 2
    e0 = arc.find("character/texture/phw_00_head_0001.dds")
    e1 = arc.find("character/texture/phw_00_nude_00_0001.paccd")
    assert e0 is not None and e0.paz_id == 1 and e0.paz_offset == 0
    assert arc.read_uncompressed_dds(e0) == new_dds
    assert e1 is not None and e1.paz_id == 0 and arc.read_raw_entry(e1) == b"\x22" * 17

    # Uninstall restores byte-for-byte identical vanilla 0.pamt and removes 1.paz
    assert uninstall_patch(grp) is True
    assert sha256_file(pamt_path) == orig_pamt_sha
    assert not os.path.exists(os.path.join(grp, "1.paz"))
    assert not os.path.exists(pamt_path + BACKUP_SUFFIX)


def test_patch_fails_midway_original_files_unchanged(tmp_path):
    grp = _build_synthetic_group(tmp_path)
    pamt_path = os.path.join(grp, "0.pamt")
    orig_pamt_sha = sha256_file(pamt_path)

    with pytest.raises(IOError):
        apply_patch(
            grp,
            [ReplacementSpec("character/texture/phw_00_head_0001.dds", b"DDS " + b"\xCC" * 20, flags=0x01)],
            _fail_after_paz_write=True,
        )

    assert sha256_file(pamt_path) == orig_pamt_sha
    assert not os.path.exists(os.path.join(grp, "1.paz"))
    assert not os.path.exists(os.path.join(grp, "1.paz.tmp"))
    assert not os.path.exists(pamt_path + ".tmp")


def test_patch_rejects_unknown_vfs_path_without_writing_files(tmp_path):
    grp = _build_synthetic_group(tmp_path)
    pamt_path = os.path.join(grp, "0.pamt")
    orig_pamt_sha = sha256_file(pamt_path)

    with pytest.raises(KeyError):
        apply_patch(
            grp,
            [ReplacementSpec("character/texture/nonexistent.dds", b"DDS " + b"\x00" * 16, flags=0x01)],
        )

    assert sha256_file(pamt_path) == orig_pamt_sha
    assert not os.path.exists(os.path.join(grp, "1.paz"))


def test_reapply_patch_preserves_pristine_vanilla_backup(tmp_path):
    grp = _build_synthetic_group(tmp_path)
    pamt_path = os.path.join(grp, "0.pamt")
    orig_pamt_sha = sha256_file(pamt_path)

    apply_patch(grp, [ReplacementSpec("character/texture/phw_00_head_0001.dds", b"DDS " + b"\x01" * 20, flags=0x01)])
    apply_patch(grp, [ReplacementSpec("character/texture/phw_00_head_0001.dds", b"DDS " + b"\x02" * 30, flags=0x01)])

    arc = PamtArchive(grp)
    e0 = arc.find("character/texture/phw_00_head_0001.dds")
    assert e0 is not None
    assert arc.read_uncompressed_dds(e0) == b"DDS " + b"\x02" * 30

    assert uninstall_patch(grp) is True
    assert sha256_file(pamt_path) == orig_pamt_sha
