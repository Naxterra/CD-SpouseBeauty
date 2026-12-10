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
    check_paz_writable,
    inspect_patch_state,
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


def _simulate_game_update_swapped_offsets(grp: str) -> None:
    """Simulate a game patch that swaps the two entries' .paz offsets and refreshes vanilla bytes."""
    file0_new = b"DDS " + b"\x33" * 20
    file1_new = b"DDS " + b"\x44" * 20
    # Swap order in 0.paz: file1_new at offset 0, file0_new at offset 32
    paz0_bytes = file1_new + b"\x00" * 8 + file0_new + b"\x00" * 8
    with open(os.path.join(grp, "0.paz"), "wb") as f:
        f.write(paz0_bytes)

    fdir_str = b"character/texture"
    fdir_buf = bytes([0, len(fdir_str)]) + fdir_str

    n0 = b"phw_00_head_0001"
    n1 = b"phw_00_nude_00_0001"
    fname_buf = bytes([0, len(n0)]) + n0 + bytes([0, len(n1)]) + n1
    n1_off = 2 + len(n0)
    ext_buf = b"\x00.dds\x00"

    pamt = bytearray()
    pamt += struct.pack("<III", 0x0CCD2BC0, 1, 0x610E0232)
    pamt += struct.pack("<III", 0, 0x87654321, len(paz0_bytes))
    pamt += struct.pack("<I", len(fdir_buf)) + fdir_buf
    pamt += struct.pack("<I", len(fname_buf)) + fname_buf
    pamt += struct.pack("<I", 1)
    pamt += struct.pack("<IIII", 0xAABBCCDD, 0, 0, 2)
    pamt += struct.pack("<I", 2)
    # file0 now at offset 32, file1 at offset 0
    pamt += struct.pack("<IIIIHBB", 0, 32, len(file0_new), len(file0_new), 0, 0x01, 1)
    pamt += struct.pack("<IIIIHBB", n1_off, 0, len(file1_new), len(file1_new), 0, 0x01, 1)
    pamt += struct.pack("<I", len(ext_buf)) + ext_buf

    with open(os.path.join(grp, "0.pamt"), "wb") as f:
        f.write(bytes(pamt))


def test_game_update_moves_entries_uninstall_does_not_corrupt_new_paz(tmp_path):
    grp = _build_synthetic_group(tmp_path)
    paz0_path = os.path.join(grp, "0.paz")

    apply_inplace_patch(grp, [ReplacementSpec("character/texture/phw_00_head_0001.dds", b"DDS " + b"\xAB" * 20)])
    _simulate_game_update_swapped_offsets(grp)
    updated_paz0_sha = sha256_file(paz0_path)

    info = inspect_patch_state(grp)
    assert info["status"] == "stale_game_update"

    # Uninstall MUST NOT write old bytes into the updated .paz file
    assert uninstall_inplace_patch(grp) is False
    assert sha256_file(paz0_path) == updated_paz0_sha
    assert not os.path.exists(os.path.join(grp, STATE_FILENAME))
    assert not os.path.exists(os.path.join(grp, BACKUP_BIN_FILENAME))


def test_game_update_moves_entries_reinstall_resets_stale_backup_and_patches_cleanly(tmp_path):
    grp = _build_synthetic_group(tmp_path)
    paz0_path = os.path.join(grp, "0.paz")

    apply_inplace_patch(grp, [ReplacementSpec("character/texture/phw_00_head_0001.dds", b"DDS " + b"\xAB" * 20)])
    _simulate_game_update_swapped_offsets(grp)
    updated_vanilla_sha = sha256_file(paz0_path)

    # Re-installing after game update discards stale backup, patches at new offset 32,
    # and records the updated vanilla bytes so a later uninstall restores the UPDATED vanilla.
    new_patch = b"DDS " + b"\xCD" * 20
    apply_inplace_patch(grp, [ReplacementSpec("character/texture/phw_00_head_0001.dds", new_patch)])

    arc = PamtArchive(grp)
    e0 = arc.find("character/texture/phw_00_head_0001.dds")
    e1 = arc.find("character/texture/phw_00_nude_00_0001.dds")
    assert e0 is not None and e0.paz_offset == 32 and arc.read_uncompressed_dds(e0) == new_patch
    assert e1 is not None and e1.paz_offset == 0 and arc.read_uncompressed_dds(e1) == b"DDS " + b"\x44" * 20
    assert inspect_patch_state(grp)["status"] == "installed"

    assert uninstall_inplace_patch(grp) is True
    assert sha256_file(paz0_path) == updated_vanilla_sha


def test_inspect_patch_state_detects_active_and_reverted_vanilla(tmp_path):
    grp = _build_synthetic_group(tmp_path)
    paz0_path = os.path.join(grp, "0.paz")
    orig_paz0 = open(paz0_path, "rb").read()

    assert inspect_patch_state(grp)["status"] == "not_installed"

    apply_inplace_patch(grp, [ReplacementSpec("character/texture/phw_00_head_0001.dds", b"DDS " + b"\xEF" * 20)])
    assert inspect_patch_state(grp)["status"] == "installed"

    # Simulate Steam verify restoring vanilla .paz without changing 0.pamt
    with open(paz0_path, "wb") as f:
        f.write(orig_paz0)
    assert inspect_patch_state(grp)["status"] == "reverted_vanilla"


def test_check_paz_writable_fails_fast_on_readonly_paz(tmp_path):
    grp = _build_synthetic_group(tmp_path)
    paz0_path = os.path.join(grp, "0.paz")
    check_paz_writable(grp, [0])

    os.chmod(paz0_path, 0o444)
    try:
        with pytest.raises(PermissionError, match="close Crimson Desert"):
            check_paz_writable(grp, [0])
    finally:
        os.chmod(paz0_path, 0o666)
