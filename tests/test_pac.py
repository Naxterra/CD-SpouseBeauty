"""Unit and integration tests for Crimson Desert .pac codec, glTF pipeline, and append-paz patcher."""

from __future__ import annotations

import math
import os
import struct
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from pac_codec import (
    PAC_MAX_CHUNKS,
    PabBone,
    PacFile,
    PacLodBuffer,
    PacSubmesh,
    PacVertex,
    compute_bbox_params,
    decode_bone_indices,
    decode_position,
    decode_tbn,
    encode_bone_indices,
    encode_position,
    encode_tbn,
    float16_bits_to_float,
    float_to_float16_bits,
    pack_pac_to_target_size,
    parse_pab_skeleton,
    parse_pac,
    recompute_lod_offsets,
    serialize_pac,
)
from pac_gltf import export_pac_to_glb, import_glb_to_pac
from pamt import PamtArchive
from patcher import (
    APPEND_STATE_FILENAME,
    PAMT_BACKUP_FILENAME,
    ReplacementSpec,
    apply_append_paz_patch,
    apply_inplace_patch,
    inspect_patch_state,
    uninstall_append_paz_patch,
    uninstall_inplace_patch,
)


def _identity_mat4(tx: float = 0.0, ty: float = 0.0, tz: float = 0.0):
    return (
        1.0, 0.0, 0.0, 0.0,
        0.0, 1.0, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        tx, ty, tz, 1.0,
    )


def _make_synthetic_bones():
    return [
        PabBone(0, 0x11111111, "Bip01", -1, _identity_mat4(0.0, 1.0, 0.0), _identity_mat4(0.0, -1.0, 0.0), _identity_mat4(0.0, 1.0, 0.0)),
        PabBone(1, 0x22222222, "Bip01 Pelvis", 0, _identity_mat4(0.0, 1.0, 0.0), _identity_mat4(0.0, -1.0, 0.0), _identity_mat4(0.0, 0.0, 0.0)),
        PabBone(2, 0x33333333, "Bip01 Spine", 1, _identity_mat4(0.0, 1.1, 0.0), _identity_mat4(0.0, -1.1, 0.0), _identity_mat4(0.0, 0.1, 0.0)),
    ]


def _make_synthetic_pac(bones):
    pts = [
        (-0.2, 0.9, -0.1),
        (0.2, 0.9, -0.1),
        (0.0, 1.3, 0.1),
        (-0.15, 1.25, 0.08),
    ]
    bbox = compute_bbox_params(pts)
    nrms = [(0.0, 0.0, 1.0), (0.3, 0.2, 0.9327), (-0.5, 0.5, 0.7071), (0.0, -0.6, -0.8)]
    tans = [(1.0, 0.0, 0.0, 1.0), (0.9, -0.2, -0.2, 1.0), (0.7, 0.7, 0.0, -1.0), (1.0, 0.0, 0.0, -1.0)]
    uvs = [(0.1, 0.2), (0.9, 0.2), (0.5, 0.8), (0.2, 0.7)]
    verts = []
    for i in range(4):
        qx, qy, qz = encode_position(*pts[i], bbox)
        tbn = encode_tbn(nrms[i], tans[i])
        w0, w1 = encode_bone_indices((0, 1, 2, 0, 0, 0))
        verts.append(
            PacVertex(
                px_u16=qx,
                py_u16=qy,
                pz_u16=qz,
                pw_u16=0,
                uv0_u=float_to_float16_bits(uvs[i][0]),
                uv0_v=float_to_float16_bits(uvs[i][1]),
                uv1_u=float_to_float16_bits(0.0),
                uv1_v=float_to_float16_bits(1.0),
                tbn_u32=tbn,
                bone_w0=w0,
                bone_w1=w1,
                weights=(150, 75, 30, 0, 0, 0, 0, 0),
                color=(255, 255, 255, 255),
            )
        )
    idxs = (0, 1, 2, 0, 2, 3)
    sm = PacSubmesh(
        name="CD_PHW_Test_Corset",
        material="CD_PHW_Test_Mat",
        flags=b"\x01\x00\x01",
        bbox_params=bbox,
        lod_count=4,
        lod_map=(0, 1, 2, 3),
        vcounts=(4, 4, 4, 4),
        icounts=(6, 6, 6, 6),
    )
    lods = [PacLodBuffer(cidx, 0, 0, list(verts), idxs) for cidx in (1, 2, 3, 4)]
    pac = PacFile(
        version_bytes=b"\x03\x09\x00\x01",
        timestamp=0x01DD000000000000,
        chunk_slots=[(0, 0)] * PAC_MAX_CHUNKS,
        hdr_flags=0x00002000,
        lod_count=4,
        lod_vb_offsets=(0, 0, 0, 0),
        lod_ib_offsets=(0, 0, 0, 0),
        submeshes=[sm],
        pre_bone_blob=b"",
        bone_hashes=tuple(b.bone_hash for b in bones),
        aabb=(-0.2, 0.9, -0.1, 0.2, 1.3, 0.1),
        post_aabb_blob=b"\x00\x00\x00\x00",
        lod_buffers=lods,
    )
    recompute_lod_offsets(pac)
    return pac


def _build_minimal_pamt_dir(tmp_path) -> str:
    """Create a valid minimal 0.pamt + 0.paz directory for offline patcher tests."""
    group_dir = str(tmp_path / "0009")
    os.makedirs(group_dir, exist_ok=True)
    orig_payload = b"VANILLA_PAC_DATA" * 8  # 128 bytes
    with open(os.path.join(group_dir, "0.paz"), "wb") as pf:
        pf.write(orig_payload)

    dir_str = b"character/model/1_pc/2_phw/armor/9_upperbody"
    dir_tab = bytes([0, len(dir_str)]) + dir_str
    name_str = b"cd_phw_00_ub_test"
    name_tab = bytes([0, len(name_str)]) + name_str
    ext_tab = b".pac\x00"

    buf = bytearray()
    buf.extend(struct.pack("<III", 0x12345678, 1, 1))
    buf.extend(struct.pack("<III", 0, 0, len(orig_payload)))
    buf.extend(struct.pack("<I", len(dir_tab)) + dir_tab)
    buf.extend(struct.pack("<I", len(name_tab)) + name_tab)
    buf.extend(struct.pack("<I", 1))
    buf.extend(struct.pack("<IIII", 0xABCDEF01, 0, 0, 1))
    buf.extend(struct.pack("<I", 1))
    buf.extend(struct.pack("<IIIIHBB", 0, 0, len(orig_payload), len(orig_payload), 0, 1, 0))
    buf.extend(struct.pack("<I", len(ext_tab)) + ext_tab)

    with open(os.path.join(group_dir, "0.pamt"), "wb") as mf:
        mf.write(buf)
    return group_dir


def test_position_quantization_roundtrip_within_submillimeter():
    pts = [(-0.35, 0.82, -0.18), (0.37, 1.61, 0.24), (0.0123, 1.1456, -0.0432)]
    bbox = compute_bbox_params(pts)
    for x, y, z in pts:
        qx, qy, qz = encode_position(x, y, z, bbox)
        rx, ry, rz = decode_position(qx, qy, qz, bbox)
        assert abs(rx - x) < 1e-4
        assert abs(ry - y) < 1e-4
        assert abs(rz - z) < 1e-4


def test_tbn_normal_and_tangent_encoding_preserves_frame():
    cases = [
        ((0.0, 0.0, 1.0), (1.0, 0.0, 0.0, 1.0)),
        ((0.3, -0.4, -0.8660254), (0.8, 0.6, 0.0, -1.0)),
        ((-0.7, 0.5, 0.509902), (0.5, 0.7, 0.0, 1.0)),
        ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0, -1.0)),
    ]
    for n_in, t_in in cases:
        tbn = encode_tbn(n_in, t_in)
        n_out, t_out = decode_tbn(tbn)
        dot_n = sum(a * b for a, b in zip(n_in, n_out))
        assert dot_n > 0.998
        assert t_out[3] == t_in[3]
        # Decoded tangent must stay orthogonal to decoded normal
        dot_nt = sum(a * b for a, b in zip(n_out, t_out[:3]))
        assert abs(dot_nt) < 1e-3


def test_six_bone_10bit_index_packing_roundtrip():
    idxs = (0, 17, 105, 312, 461, 5)
    w0, w1 = encode_bone_indices(idxs)
    assert decode_bone_indices(w0, w1) == idxs


def test_synthetic_pac_binary_roundtrip_and_lod_offsets():
    bones = _make_synthetic_bones()
    bone_map = {b.bone_hash: b.name for b in bones}
    pac = _make_synthetic_pac(bones)
    raw1 = serialize_pac(pac, recompute_offsets=True)
    pac2 = parse_pac(raw1, bone_map=bone_map)
    raw2 = serialize_pac(pac2, recompute_offsets=False)
    assert raw2 == raw1
    assert pac2.bone_hashes == pac.bone_hashes
    assert pac2.lod_vb_offsets == pac.lod_vb_offsets
    assert pac2.lod_ib_offsets == pac.lod_ib_offsets


def test_pac_to_glb_to_pac_roundtrip_preserves_geometry_uv_and_skinning(tmp_path):
    bones = _make_synthetic_bones()
    bone_map = {b.bone_hash: b.name for b in bones}
    orig_pac = _make_synthetic_pac(bones)

    glb_path = str(tmp_path / "test_corset.glb")
    export_pac_to_glb(orig_pac, bones, glb_path)
    assert os.path.isfile(glb_path)
    assert os.path.isfile(str(tmp_path / "test_corset.pacmeta.json"))

    rebuilt_pac = import_glb_to_pac(glb_path, bones, template_pac=orig_pac, generate_lods=False)
    rebuilt_bytes = serialize_pac(rebuilt_pac, recompute_offsets=True)
    parsed_back = parse_pac(rebuilt_bytes, bone_map=bone_map)

    assert len(parsed_back.submeshes) == 1
    assert parsed_back.submeshes[0].name == "CD_PHW_Test_Corset"
    assert parsed_back.submeshes[0].material == "CD_PHW_Test_Mat"
    assert set(parsed_back.bone_hashes) == set(orig_pac.bone_hashes)

    orig_lod0 = max(orig_pac.lod_buffers, key=lambda b: b.chunk_index)
    new_lod0 = max(parsed_back.lod_buffers, key=lambda b: b.chunk_index)
    assert len(new_lod0.vertices) == len(orig_lod0.vertices)
    assert new_lod0.indices == orig_lod0.indices

    for v_orig, v_new in zip(orig_lod0.vertices, new_lod0.vertices):
        p0 = decode_position(v_orig.px_u16, v_orig.py_u16, v_orig.pz_u16, orig_pac.submeshes[0].bbox_params)
        p1 = decode_position(v_new.px_u16, v_new.py_u16, v_new.pz_u16, parsed_back.submeshes[0].bbox_params)
        for a, b in zip(p0, p1):
            assert abs(a - b) < 2e-4
        assert abs(float16_bits_to_float(v_orig.uv0_u) - float16_bits_to_float(v_new.uv0_u)) < 2e-3
        assert abs(float16_bits_to_float(v_orig.uv0_v) - float16_bits_to_float(v_new.uv0_v)) < 2e-3
        assert sum(v_new.weights[:6]) == 255
        assert v_new.color[3] == 255


def test_pack_pac_to_target_size_hits_exact_byte_count():
    bones = _make_synthetic_bones()
    bone_map = {b.bone_hash: b.name for b in bones}
    pac = _make_synthetic_pac(bones)
    uncomp = serialize_pac(pac, recompute_offsets=True)
    # 1a. Target smaller than uncompressed size without larger max_uncompressed_size -> rejected (prevents engine heap overflow)
    target_small = len(uncomp) - 120
    assert pack_pac_to_target_size(pac, target_small) is None

    # 1b. Target smaller than uncompressed size with explicit max_uncompressed_size >= uncomp -> selective LZ4 compression
    packed_small = pack_pac_to_target_size(pac, target_small, max_uncompressed_size=len(uncomp))
    assert packed_small is not None
    assert len(packed_small) == target_small
    assert len(parse_pac(packed_small, bone_map=bone_map).lod_buffers[-1].vertices) == 4
    # 2. Target larger than uncompressed size -> Chunk 0 zero-padding + shifted LOD offsets
    target_large = len(uncomp) + 256
    packed_large = pack_pac_to_target_size(pac, target_large)
    assert packed_large is not None
    assert len(packed_large) == target_large
    reparsed_large = parse_pac(packed_large, bone_map=bone_map)
    assert len(reparsed_large.lod_buffers[-1].vertices) == 4
    assert reparsed_large.lod_vb_offsets[0] == pac.lod_vb_offsets[0] + 256


def test_append_paz_patch_aligns_updates_pamt_and_restores_vanilla(tmp_path):
    group_dir = _build_minimal_pamt_dir(tmp_path)
    pamt_path = os.path.join(group_dir, "0.pamt")
    with open(pamt_path, "rb") as f:
        vanilla_pamt = f.read()

    vfs_path = "character/model/1_pc/2_phw/armor/9_upperbody/cd_phw_00_ub_test.pac"
    new_data = b"CUSTOM_WITCH_CORSET_PAC_BYTES" * 17  # 493 bytes (unaligned length, larger than 128 B)
    state = apply_append_paz_patch(group_dir, [(vfs_path, new_data, len(new_data) + 64, 0x01)])

    assert state["custom_paz_id"] == 1
    assert state["custom_paz_size"] % 16 == 0
    assert os.path.isfile(os.path.join(group_dir, "1.paz"))
    assert os.path.isfile(os.path.join(group_dir, PAMT_BACKUP_FILENAME))
    assert os.path.isfile(os.path.join(group_dir, APPEND_STATE_FILENAME))

    arc = PamtArchive(group_dir)
    entry = arc.find(vfs_path)
    assert entry is not None
    assert entry.paz_id == 1
    assert entry.paz_offset % 16 == 0
    assert entry.compressed_size == len(new_data)
    assert entry.uncompressed_size == len(new_data) + 64
    assert arc.read_raw_entry(entry) == new_data

    # Uninstall must restore exact byte-for-byte vanilla 0.pamt and remove 1.paz
    assert uninstall_append_paz_patch(group_dir) is True
    with open(pamt_path, "rb") as f:
        assert f.read() == vanilla_pamt
    assert not os.path.isfile(os.path.join(group_dir, "1.paz"))
    assert not os.path.isfile(os.path.join(group_dir, PAMT_BACKUP_FILENAME))


def test_append_paz_patch_rollback_leaves_pamt_untouched_on_failure(tmp_path):
    group_dir = _build_minimal_pamt_dir(tmp_path)
    pamt_path = os.path.join(group_dir, "0.pamt")
    with open(pamt_path, "rb") as f:
        vanilla_pamt = f.read()

    vfs_path = "character/model/1_pc/2_phw/armor/9_upperbody/cd_phw_00_ub_test.pac"
    with pytest.raises(IOError, match="Injected test failure"):
        apply_append_paz_patch(group_dir, [(vfs_path, b"X" * 300, 300, 0x01)], _fail_before_swap=True)

    with open(pamt_path, "rb") as f:
        assert f.read() == vanilla_pamt
    assert not os.path.isfile(os.path.join(group_dir, "1.paz"))
    assert not os.path.isfile(os.path.join(group_dir, PAMT_BACKUP_FILENAME))
    assert not os.path.isfile(os.path.join(group_dir, APPEND_STATE_FILENAME))


def test_inspect_patch_state_recognizes_own_append_paz_alongside_inplace(tmp_path):
    group_dir = _build_minimal_pamt_dir(tmp_path)
    # Add a second entry in 0.pamt? Instead test in-place on the entry, then append-paz on same entry or inspect state
    vfs_path = "character/model/1_pc/2_phw/armor/9_upperbody/cd_phw_00_ub_test.pac"
    # Build a 2-file archive so file 0 is in-place patched and file 1 is append-paz patched
    group_dir2 = str(tmp_path / "0009_dual")
    os.makedirs(group_dir2, exist_ok=True)
    p0 = b"A" * 128
    p1 = b"B" * 128
    with open(os.path.join(group_dir2, "0.paz"), "wb") as pf:
        pf.write(p0 + p1)
    dir_str = b"character/model/1_pc/2_phw/armor/9_upperbody"
    dir_tab = bytes([0, len(dir_str)]) + dir_str
    n0 = b"file_inplace"
    n1 = b"file_append"
    name_tab = bytes([0, len(n0)]) + n0 + bytes([0, len(n1)]) + n1
    n1_off = 2 + len(n0)
    ext_tab = b".pac\x00"
    buf = bytearray()
    buf.extend(struct.pack("<III", 0x12345678, 1, 1))
    buf.extend(struct.pack("<III", 0, 0, len(p0) + len(p1)))
    buf.extend(struct.pack("<I", len(dir_tab)) + dir_tab)
    buf.extend(struct.pack("<I", len(name_tab)) + name_tab)
    buf.extend(struct.pack("<I", 1))
    buf.extend(struct.pack("<IIII", 0xABCDEF01, 0, 0, 2))
    buf.extend(struct.pack("<I", 2))
    buf.extend(struct.pack("<IIIIHBB", 0, 0, 128, 128, 0, 1, 0))
    buf.extend(struct.pack("<IIIIHBB", n1_off, 128, 128, 128, 0, 1, 0))
    buf.extend(struct.pack("<I", len(ext_tab)) + ext_tab)
    with open(os.path.join(group_dir2, "0.pamt"), "wb") as mf:
        mf.write(buf)

    apply_inplace_patch(
        group_dir2,
        [ReplacementSpec("character/model/1_pc/2_phw/armor/9_upperbody/file_inplace.pac", b"Z" * 128)],
    )
    apply_append_paz_patch(
        group_dir2,
        [("character/model/1_pc/2_phw/armor/9_upperbody/file_append.pac", b"Q" * 300, 300, 0x01)],
    )
    info = inspect_patch_state(group_dir2, check_hashes=True)
    assert info["status"] == "installed"
    assert info["active_count"] == 1
    assert uninstall_append_paz_patch(group_dir2) is True
    assert uninstall_inplace_patch(group_dir2) is True


def test_append_then_inplace_then_uninstall_restores_both_modes(tmp_path):
    group_dir = str(tmp_path / "0009_order")
    os.makedirs(group_dir, exist_ok=True)
    p0 = b"A" * 128
    p1 = b"B" * 128
    with open(os.path.join(group_dir, "0.paz"), "wb") as pf:
        pf.write(p0 + p1)
    dir_str = b"character/model/1_pc/2_phw/armor/9_upperbody"
    dir_tab = bytes([0, len(dir_str)]) + dir_str
    n0, n1 = b"file_inplace", b"file_append"
    name_tab = bytes([0, len(n0)]) + n0 + bytes([0, len(n1)]) + n1
    ext_tab = b".pac\x00"
    buf = bytearray()
    buf.extend(struct.pack("<III", 0x12345678, 1, 1))
    buf.extend(struct.pack("<III", 0, 0, len(p0) + len(p1)))
    buf.extend(struct.pack("<I", len(dir_tab)) + dir_tab)
    buf.extend(struct.pack("<I", len(name_tab)) + name_tab)
    buf.extend(struct.pack("<I", 1))
    buf.extend(struct.pack("<IIII", 0xABCDEF01, 0, 0, 2))
    buf.extend(struct.pack("<I", 2))
    buf.extend(struct.pack("<IIIIHBB", 0, 0, 128, 128, 0, 1, 0))
    buf.extend(struct.pack("<IIIIHBB", 2 + len(n0), 128, 128, 128, 0, 1, 0))
    buf.extend(struct.pack("<I", len(ext_tab)) + ext_tab)
    pamt_path = os.path.join(group_dir, "0.pamt")
    with open(pamt_path, "wb") as mf:
        mf.write(buf)
    vanilla_pamt = bytes(buf)

    # Reverse order: append-paz FIRST, then in-place SECOND, then repeat append-paz for another entry
    apply_append_paz_patch(
        group_dir,
        [("character/model/1_pc/2_phw/armor/9_upperbody/file_append.pac", b"Q" * 300, 300, 0x01)],
    )
    apply_inplace_patch(
        group_dir,
        [ReplacementSpec("character/model/1_pc/2_phw/armor/9_upperbody/file_inplace.pac", b"Z" * 128)],
    )
    info = inspect_patch_state(group_dir, check_hashes=True)
    assert info["status"] == "installed"
    assert info["pamt_modified"] is True

    # Uninstall append-paz first, then in-place -> both must restore exact vanilla bytes!
    assert uninstall_append_paz_patch(group_dir) is True
    assert uninstall_inplace_patch(group_dir) is True
    with open(pamt_path, "rb") as f:
        assert f.read() == vanilla_pamt
    with open(os.path.join(group_dir, "0.paz"), "rb") as f:
        assert f.read() == p0 + p1


def test_repeat_append_paz_merges_existing_entries(tmp_path):
    group_dir = str(tmp_path / "0009_merge")
    os.makedirs(group_dir, exist_ok=True)
    p0, p1 = b"A" * 128, b"B" * 128
    with open(os.path.join(group_dir, "0.paz"), "wb") as pf:
        pf.write(p0 + p1)
    dir_str = b"character/model/1_pc/2_phw/armor/9_upperbody"
    dir_tab = bytes([0, len(dir_str)]) + dir_str
    n0, n1 = b"mesh_a", b"mesh_b"
    name_tab = bytes([0, len(n0)]) + n0 + bytes([0, len(n1)]) + n1
    ext_tab = b".pac\x00"
    buf = bytearray()
    buf.extend(struct.pack("<III", 0x12345678, 1, 1))
    buf.extend(struct.pack("<III", 0, 0, len(p0) + len(p1)))
    buf.extend(struct.pack("<I", len(dir_tab)) + dir_tab)
    buf.extend(struct.pack("<I", len(name_tab)) + name_tab)
    buf.extend(struct.pack("<I", 1))
    buf.extend(struct.pack("<IIII", 0xABCDEF01, 0, 0, 2))
    buf.extend(struct.pack("<I", 2))
    buf.extend(struct.pack("<IIIIHBB", 0, 0, 128, 128, 0, 1, 0))
    buf.extend(struct.pack("<IIIIHBB", 2 + len(n0), 128, 128, 128, 0, 1, 0))
    buf.extend(struct.pack("<I", len(ext_tab)) + ext_tab)
    with open(os.path.join(group_dir, "0.pamt"), "wb") as mf:
        mf.write(buf)

    vfs_a = "character/model/1_pc/2_phw/armor/9_upperbody/mesh_a.pac"
    vfs_b = "character/model/1_pc/2_phw/armor/9_upperbody/mesh_b.pac"
    apply_append_paz_patch(group_dir, [(vfs_a, b"X" * 250, 250, 0x01)])
    apply_append_paz_patch(group_dir, [(vfs_b, b"Y" * 310, 310, 0x01)])

    arc = PamtArchive(group_dir)
    assert arc.read_raw_entry(arc.find(vfs_a)) == b"X" * 250
    assert arc.read_raw_entry(arc.find(vfs_b)) == b"Y" * 310
    assert uninstall_append_paz_patch(group_dir) is True


_ENV_GAME_DIR = os.environ.get("CRIMSON_DESERT_DIR", "")
GAME_0009_DIR = os.path.join(_ENV_GAME_DIR, "0009") if _ENV_GAME_DIR else ""


@pytest.mark.skipif(not GAME_0009_DIR or not os.path.isfile(os.path.join(GAME_0009_DIR, "0.pamt")), reason="CRIMSON_DESERT_DIR not set")
def test_real_game_2phw_pac_lossless_roundtrip(tmp_path):
    import lz4.block

    arc = PamtArchive(GAME_0009_DIR)
    pab_entry = arc.find("character/model/1_pc/2_phw/phw_01.pab")
    assert pab_entry is not None
    raw_pab = arc.read_raw_entry(pab_entry)
    if pab_entry.compressed_size != pab_entry.uncompressed_size:
        raw_pab = lz4.block.decompress(raw_pab, uncompressed_size=pab_entry.uncompressed_size)
    bones = parse_pab_skeleton(raw_pab)
    assert len(bones) == 462
    bone_map = {b.bone_hash: b.name for b in bones}

    targets = [
        "character/model/1_pc/2_phw/armor/10_lowerbody/cd_phw_00_lb_00_0184.pac",
        "character/model/1_pc/2_phw/armor/9_upperbody/cd_phw_00_ub_00_0184.pac",
        "character/model/1_pc/2_phw/armor/9_upperbody/cd_phw_00_ub_00_0186.pac",
        "character/model/1_pc/2_phw/armor/9_upperbody/cd_phw_00_ub_0002.pac",
    ]
    for vfs_path in targets:
        entry = arc.find(vfs_path)
        assert entry is not None
        orig = arc.read_raw_entry(entry)
        pac = parse_pac(orig, bone_map=bone_map)
        repacked = serialize_pac(pac, exact_lz4_sizes=True)
        if entry.compressed_size == entry.uncompressed_size:
            assert repacked == orig
        else:
            assert len(repacked) == len(orig)
            assert parse_pac(repacked, bone_map=bone_map) == pac

    # Also verify real .pac -> .glb -> .pac round-trip on cd_phw_00_ub_00_0184.pac
    ub_entry = arc.find("character/model/1_pc/2_phw/armor/9_upperbody/cd_phw_00_ub_00_0184.pac")
    assert ub_entry is not None
    ub_pac = parse_pac(arc.read_raw_entry(ub_entry), bone_map=bone_map)
    glb_out = str(tmp_path / "cd_phw_00_ub_00_0184.glb")
    export_pac_to_glb(ub_pac, bones, glb_out)
    rebuilt = import_glb_to_pac(glb_out, bones, template_pac=ub_pac, generate_lods=True)
    rebuilt_raw = serialize_pac(rebuilt, recompute_offsets=True)
    reparsed = parse_pac(rebuilt_raw, bone_map=bone_map)
    assert len(reparsed.submeshes) == len(ub_pac.submeshes)
    assert len(reparsed.lod_buffers[-1].vertices) == len(ub_pac.lod_buffers[-1].vertices)
