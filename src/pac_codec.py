"""Native Crimson Desert .pac mesh and .pab skeleton binary codec.

Derived directly from local Crimson Desert 0009/0.pamt archives.
Supports 100% lossless round-trip parsing and serialization of 2_phw armor .pac
files (both uncompressed and LZ4-chunk-compressed), 40-byte vertex attribute
packing/unpacking, phw_01.pab skeleton hierarchy decoding, and exact-size LZ4
repacking for in-place .paz patching.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import lz4.block

from skeleton_patcher import compress_lz4_exact_size

PAC_HEADER_SIZE = 80
PAC_VERTEX_STRIDE = 40
PAC_MAX_CHUNKS = 8
VERT_STRUCT = struct.Struct("<4H4HIII8B4B")
assert VERT_STRUCT.size == PAC_VERTEX_STRIDE


@dataclass
class PabBone:
    """Single bone record parsed from phw_01.pab."""

    index: int
    bone_hash: int
    name: str
    parent_index: int
    model_matrix: Tuple[float, ...]     # 16 floats (row-major with translation in row 3 = glTF column-major)
    inv_bind_matrix: Tuple[float, ...]  # 16 floats (inverse of model_matrix)
    local_matrix: Tuple[float, ...]     # 16 floats (local transform relative to parent)


def parse_pab_skeleton(raw_pab: bytes) -> List[PabBone]:
    """Parse full bone hierarchy and bind-pose matrices from uncompressed phw_01.pab."""
    if len(raw_pab) < 22 or not raw_pab.startswith(b"PAR "):
        raise ValueError("Invalid .pab header")
    bone_count = struct.unpack_from("<H", raw_pab, 20)[0]
    pos = 22
    bones: List[PabBone] = []
    for idx in range(bone_count):
        if pos + 5 > len(raw_pab):
            raise ValueError(f"Truncated .pab bone record at offset {pos}")
        bhash = struct.unpack_from("<I", raw_pab, pos)[0]
        nlen = raw_pab[pos + 4]
        name_end = pos + 5 + nlen
        if name_end + 4 + 296 > len(raw_pab):
            raise ValueError(f"Truncated .pab bone payload at offset {pos}")
        bname = raw_pab[pos + 5 : name_end].decode("ascii", errors="replace")
        parent_idx, _ = struct.unpack_from("<hh", raw_pab, name_end)
        payload_off = name_end + 4
        m0 = struct.unpack_from("<16f", raw_pab, payload_off)
        m1 = struct.unpack_from("<16f", raw_pab, payload_off + 64)
        m2 = struct.unpack_from("<16f", raw_pab, payload_off + 128)
        bones.append(
            PabBone(
                index=idx,
                bone_hash=bhash,
                name=bname,
                parent_index=parent_idx,
                model_matrix=m0,
                inv_bind_matrix=m1,
                local_matrix=m2,
            )
        )
        pos = payload_off + 296
    return bones


@dataclass
class PacSubmesh:
    name: str
    material: str
    flags: bytes                        # 3 bytes
    bbox_params: Tuple[float, ...]      # 8 floats: (f0, f1, ox, oy, oz, ex, ey, ez)
    lod_count: int
    lod_map: Tuple[int, int, int, int]  # fixed 4-byte global LOD -> submesh LOD map
    vcounts: Tuple[int, ...]            # uint16[lod_count]
    icounts: Tuple[int, ...]            # uint32[lod_count]


@dataclass
class PacVertex:
    px_u16: int
    py_u16: int
    pz_u16: int
    pw_u16: int
    uv0_u: int                          # raw IEEE-754 float16 bits
    uv0_v: int
    uv1_u: int
    uv1_v: int
    tbn_u32: int
    bone_w0: int                        # 3x 10-bit bone palette indices (slots 0..2)
    bone_w1: int                        # 3x 10-bit bone palette indices (slots 3..5)
    weights: Tuple[int, ...]            # 8x uint8 (slots 0..5 sum to 255 on standard skinned meshes)
    color: Tuple[int, ...]              # 4x uint8 RGBA (alpha < 255 marks cloth blend)


@dataclass
class PacLodBuffer:
    chunk_index: int
    orig_csz: int
    orig_usz: int
    vertices: List[PacVertex]
    indices: Tuple[int, ...]


@dataclass
class PacFile:
    version_bytes: bytes                # 4 bytes, e.g. b"\x03\x09\x00\x01"
    timestamp: int                      # uint64 FILETIME
    chunk_slots: List[Tuple[int, int]]  # 8x (csz, usz)
    hdr_flags: int
    lod_count: int
    lod_vb_offsets: Tuple[int, ...]     # uncompressed file offsets of each LOD vertex buffer (LOD 0 first)
    lod_ib_offsets: Tuple[int, ...]     # uncompressed file offsets of each LOD index buffer (LOD 0 first)
    submeshes: List[PacSubmesh]
    pre_bone_blob: bytes                # optional cloth/shadow mesh before bone palette
    bone_hashes: Tuple[int, ...]
    aabb: Optional[Tuple[float, ...]]   # 6 floats (min_x, min_y, min_z, max_x, max_y, max_z)
    post_aabb_blob: bytes               # bone colliders + Havok Tagfile + tail
    lod_buffers: List[PacLodBuffer]     # sorted by chunk_index ascending (coarsest LOD -> LOD 0)


def float16_bits_to_float(bits: int) -> float:
    return struct.unpack("<e", struct.pack("<H", bits & 0xFFFF))[0]


def float_to_float16_bits(val: float) -> int:
    # Clamp to safe finite float16 range to avoid overflow exceptions on degenerate UVs
    clamped = max(-65504.0, min(65504.0, float(val)))
    return struct.unpack("<H", struct.pack("<e", clamped))[0]


def decode_position(
    px_u16: int,
    py_u16: int,
    pz_u16: int,
    bbox_params: Sequence[float],
) -> Tuple[float, float, float]:
    """Decode UNORM15 quantized position using submesh bbox_params[2..8]."""
    ox, oy, oz, ex, ey, ez = bbox_params[2:8]
    return (
        ox + ((px_u16 & 0x7FFF) / 32767.0) * ex,
        oy + ((py_u16 & 0x7FFF) / 32767.0) * ey,
        oz + ((pz_u16 & 0x7FFF) / 32767.0) * ez,
    )


def encode_position(
    x: float,
    y: float,
    z: float,
    bbox_params: Sequence[float],
) -> Tuple[int, int, int]:
    """Quantize a 3D position into UNORM15 [0..32767] coordinates."""
    ox, oy, oz, ex, ey, ez = bbox_params[2:8]
    qx = int(round(((x - ox) / ex) * 32767.0)) if ex > 1e-9 else 0
    qy = int(round(((y - oy) / ey) * 32767.0)) if ey > 1e-9 else 0
    qz = int(round(((z - oz) / ez) * 32767.0)) if ez > 1e-9 else 0
    return (
        max(0, min(32767, qx)),
        max(0, min(32767, qy)),
        max(0, min(32767, qz)),
    )


def compute_bbox_params(
    positions: Sequence[Tuple[float, float, float]],
    preserve_f01: Tuple[float, float] = (1.0, 1.0),
) -> Tuple[float, ...]:
    """Compute 8-float submesh quantization bbox_params with a small safety margin."""
    if not positions:
        return (preserve_f01[0], preserve_f01[1], 0.0, 0.0, 0.0, 1.0, 1.0, 1.0)
    xs = [p[0] for p in positions]
    ys = [p[1] for p in positions]
    zs = [p[2] for p in positions]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    min_z, max_z = min(zs), max(zs)
    # Pad by 2% (minimum 1 mm) so boundary vertices stay strictly inside [0..32767]
    pad_x = max(0.001, (max_x - min_x) * 0.02)
    pad_y = max(0.001, (max_y - min_y) * 0.02)
    pad_z = max(0.001, (max_z - min_z) * 0.02)
    ox = min_x - pad_x
    oy = min_y - pad_y
    oz = min_z - pad_z
    ex = max(0.002, (max_x - min_x) + 2.0 * pad_x)
    ey = max(0.002, (max_y - min_y) + 2.0 * pad_y)
    ez = max(0.002, (max_z - min_z) + 2.0 * pad_z)
    return (preserve_f01[0], preserve_f01[1], ox, oy, oz, ex, ey, ez)


def _tangent_reference_basis(nx: float, ny: float, nz: float) -> Tuple[Tuple[float, float, float], Tuple[float, float, float]]:
    """Build deterministic orthonormal tangent basis (e1, e2) around unit normal N."""
    # e1 = normalize(cross(N, (0, 1, 0))) = (-nz, 0, nx)
    l1 = math.hypot(nx, nz)
    if l1 > 1e-5:
        e1 = (-nz / l1, 0.0, nx / l1)
    else:
        # Pole fallback when normal is parallel to +/-Y
        e1 = (1.0, 0.0, 0.0)
    # e2 = cross(N, e1)
    e2 = (
        ny * e1[2] - nz * e1[1],
        nz * e1[0] - nx * e1[2],
        nx * e1[1] - ny * e1[0],
    )
    l2 = math.sqrt(e2[0] * e2[0] + e2[1] * e2[1] + e2[2] * e2[2])
    if l2 > 1e-9:
        e2 = (e2[0] / l2, e2[1] / l2, e2[2] / l2)
    return e1, e2


def decode_tbn(tbn_u32: int) -> Tuple[Tuple[float, float, float], Tuple[float, float, float, float]]:
    """Decode packed tbn_u32 into unit (nx, ny, nz) and (tx, ty, tz, handedness)."""
    r0 = tbn_u32 & 0x3FF
    r1 = (tbn_u32 >> 10) & 0x3FF
    r2 = (tbn_u32 >> 20) & 0x3FF
    sign_z = -1.0 if ((tbn_u32 >> 30) & 1) else 1.0
    handedness = -1.0 if ((tbn_u32 >> 31) & 1) else 1.0

    nx = (r1 / 1023.0) * 2.0 - 1.0
    ny = (r2 / 1023.0) * 2.0 - 1.0
    nz_sq = max(0.0, 1.0 - nx * nx - ny * ny)
    nz = sign_z * math.sqrt(nz_sq)
    nl = math.sqrt(nx * nx + ny * ny + nz * nz)
    if nl > 1e-9:
        nx, ny, nz = nx / nl, ny / nl, nz / nl
    else:
        nx, ny, nz = 0.0, 0.0, 1.0

    e1, e2 = _tangent_reference_basis(nx, ny, nz)
    angle = (r0 / 1023.0) * (2.0 * math.pi)
    ca = math.cos(angle)
    sa = math.sin(angle)
    tx = ca * e1[0] + sa * e2[0]
    ty = ca * e1[1] + sa * e2[1]
    tz = ca * e1[2] + sa * e2[2]
    tl = math.sqrt(tx * tx + ty * ty + tz * tz)
    if tl > 1e-9:
        tx, ty, tz = tx / tl, ty / tl, tz / tl
    else:
        tx, ty, tz = e1
    return (nx, ny, nz), (tx, ty, tz, handedness)


def encode_tbn(
    normal: Sequence[float],
    tangent: Sequence[float],
) -> int:
    """Encode unit normal (nx, ny, nz) and tangent (tx, ty, tz, handedness) into tbn_u32."""
    nx, ny, nz = float(normal[0]), float(normal[1]), float(normal[2])
    nl = math.sqrt(nx * nx + ny * ny + nz * nz)
    if nl > 1e-9:
        nx, ny, nz = nx / nl, ny / nl, nz / nl
    else:
        nx, ny, nz = 0.0, 0.0, 1.0

    r1 = max(0, min(1023, int(round((nx * 0.5 + 0.5) * 1023.0))))
    r2 = max(0, min(1023, int(round((ny * 0.5 + 0.5) * 1023.0))))
    bit30 = 1 if nz < 0.0 else 0

    tx, ty, tz = float(tangent[0]), float(tangent[1]), float(tangent[2])
    handedness = float(tangent[3]) if len(tangent) >= 4 else 1.0
    # Gram-Schmidt orthogonalize tangent against normal
    dot_nt = nx * tx + ny * ty + nz * tz
    tx -= dot_nt * nx
    ty -= dot_nt * ny
    tz -= dot_nt * nz
    tl = math.sqrt(tx * tx + ty * ty + tz * tz)
    e1, e2 = _tangent_reference_basis(nx, ny, nz)
    if tl > 1e-6:
        tx, ty, tz = tx / tl, ty / tl, tz / tl
        c_e1 = tx * e1[0] + ty * e1[1] + tz * e1[2]
        c_e2 = tx * e2[0] + ty * e2[1] + tz * e2[2]
        ang = math.atan2(c_e2, c_e1) % (2.0 * math.pi)
        r0 = max(0, min(1023, int(round((ang / (2.0 * math.pi)) * 1023.0))))
    else:
        r0 = 0
    bit31 = 1 if handedness < 0.0 else 0
    return (bit31 << 31) | (bit30 << 30) | (r2 << 20) | (r1 << 10) | r0


def decode_bone_indices(w0: int, w1: int) -> Tuple[int, int, int, int, int, int]:
    """Unpack 6 10-bit bone palette indices from two uint32 words."""
    return (
        w0 & 0x3FF,
        (w0 >> 10) & 0x3FF,
        (w0 >> 20) & 0x3FF,
        w1 & 0x3FF,
        (w1 >> 10) & 0x3FF,
        (w1 >> 20) & 0x3FF,
    )


def encode_bone_indices(indices: Sequence[int]) -> Tuple[int, int]:
    """Pack up to 6 10-bit bone palette indices into two uint32 words."""
    vals = [int(indices[i]) & 0x3FF if i < len(indices) else 0 for i in range(6)]
    w0 = vals[0] | (vals[1] << 10) | (vals[2] << 20)
    w1 = vals[3] | (vals[4] << 10) | (vals[5] << 20)
    return w0, w1


def _find_bone_palette_offset(
    c0: bytes,
    start_pos: int,
    bone_map: Optional[Dict[int, str]],
) -> Optional[Tuple[int, int]]:
    """Locate (offset, bone_count) of the bone hash palette inside Chunk 0."""
    if bone_map is None:
        return None
    # Fast path: immediately after submesh table
    if start_pos + 2 <= len(c0):
        cnt = struct.unpack_from("<H", c0, start_pos)[0]
        if 1 <= cnt <= 512 and start_pos + 2 + cnt * 4 + 24 <= len(c0):
            hashes = struct.unpack_from(f"<{cnt}I", c0, start_pos + 2)
            if sum(1 for h in hashes if h in bone_map) == cnt:
                return start_pos, cnt
    # Cloth/shadow pre-blob path: scan forward for matching bone hash sequence
    for off in range(start_pos + 2, len(c0) - 26):
        h0 = struct.unpack_from("<I", c0, off)[0]
        if h0 in bone_map:
            cnt = struct.unpack_from("<H", c0, off - 2)[0]
            if 1 <= cnt <= 512 and off + cnt * 4 + 24 <= len(c0):
                hashes = struct.unpack_from(f"<{cnt}I", c0, off)
                if sum(1 for h in hashes if h in bone_map) >= max(1, cnt - 1):
                    return off - 2, cnt
    return None


def parse_pac(raw: bytes, bone_map: Optional[Dict[int, str]] = None) -> PacFile:
    """Parse a Crimson Desert .pac mesh binary into a structured PacFile."""
    if len(raw) < PAC_HEADER_SIZE or raw[0:4] != b"PAR ":
        raise ValueError("Invalid .pac header magic")
    ver = raw[4:8]
    ts = struct.unpack_from("<Q", raw, 8)[0]
    chunk_slots = [struct.unpack_from("<II", raw, 16 + i * 8) for i in range(PAC_MAX_CHUNKS)]

    chunks_raw: Dict[int, Tuple[int, int, bytes]] = {}
    pos = PAC_HEADER_SIZE
    for idx, (csz, usz) in enumerate(chunk_slots):
        if usz == 0 and csz == 0:
            continue
        actual = csz if csz > 0 else usz
        if pos + actual > len(raw):
            raise ValueError(f"Truncated .pac chunk {idx} at offset {pos} (need {actual} B)")
        blob = raw[pos : pos + actual]
        if csz > 0:
            blob = lz4.block.decompress(blob, uncompressed_size=usz)
        chunks_raw[idx] = (csz, usz, blob)
        pos += actual
    if pos != len(raw):
        raise ValueError(f"Unexpected trailing bytes in .pac: parsed {pos} != {len(raw)}")
    if 0 not in chunks_raw:
        raise ValueError("Missing Chunk 0 metadata in .pac")

    c0 = chunks_raw[0][2]
    p = 0
    hdr_flags = struct.unpack_from("<I", c0, p)[0]
    p += 4
    lod_count = c0[p]
    p += 1
    lod_vb_offsets = struct.unpack_from(f"<{lod_count}I", c0, p)
    p += 4 * lod_count
    lod_ib_offsets = struct.unpack_from(f"<{lod_count}I", c0, p)
    p += 4 * lod_count
    submesh_count = struct.unpack_from("<H", c0, p)[0]
    p += 2

    submeshes: List[PacSubmesh] = []
    for _ in range(submesh_count):
        nlen = c0[p]
        p += 1
        sname = c0[p : p + nlen].decode("ascii")
        p += nlen
        mlen = c0[p]
        p += 1
        mname = c0[p : p + mlen].decode("ascii")
        p += mlen
        sflags = c0[p : p + 3]
        p += 3
        bbox_params = struct.unpack_from("<8f", c0, p)
        p += 32
        slc = c0[p]
        p += 1
        lod_map = struct.unpack_from("<4B", c0, p)
        p += 4
        vcounts = struct.unpack_from(f"<{slc}H", c0, p)
        p += 2 * slc
        icounts = struct.unpack_from(f"<{slc}I", c0, p)
        p += 4 * slc
        submeshes.append(PacSubmesh(sname, mname, sflags, bbox_params, slc, lod_map, vcounts, icounts))

    bp = _find_bone_palette_offset(c0, p, bone_map)
    if bp is not None:
        bp_off, bone_cnt = bp
        pre_bone_blob = c0[p:bp_off]
        bone_hashes = struct.unpack_from(f"<{bone_cnt}I", c0, bp_off + 2)
        after_bones = bp_off + 2 + bone_cnt * 4
        aabb = struct.unpack_from("<6f", c0, after_bones)
        post_aabb_blob = c0[after_bones + 24 :]
    else:
        pre_bone_blob = b""
        bone_hashes = ()
        aabb = None
        post_aabb_blob = c0[p:]

    geo_indices = sorted(idx for idx in chunks_raw if idx > 0)
    if len(geo_indices) != lod_count:
        raise ValueError(f"LOD chunk count mismatch: header says {lod_count}, found {len(geo_indices)}")

    lod_buffers: List[PacLodBuffer] = []
    for rank, cidx in enumerate(geo_indices):
        glob_lod = (len(geo_indices) - 1) - rank
        csz, usz, blob = chunks_raw[cidx]
        tot_v = sum(sm.vcounts[glob_lod] for sm in submeshes if glob_lod < sm.lod_count)
        tot_i = sum(sm.icounts[glob_lod] for sm in submeshes if glob_lod < sm.lod_count)
        expected_len = tot_v * PAC_VERTEX_STRIDE + tot_i * 2
        if expected_len != len(blob):
            raise ValueError(
                f"LOD {glob_lod} (chunk {cidx}) size mismatch: {tot_v}*40 + {tot_i}*2 = {expected_len} != {len(blob)}"
            )
        verts: List[PacVertex] = []
        for vi in range(tot_v):
            u = VERT_STRUCT.unpack_from(blob, vi * PAC_VERTEX_STRIDE)
            verts.append(PacVertex(*u[:11], u[11:19], u[19:23]))
        idxs = struct.unpack_from(f"<{tot_i}H", blob, tot_v * PAC_VERTEX_STRIDE)
        lod_buffers.append(PacLodBuffer(cidx, csz, usz, verts, idxs))

    return PacFile(
        version_bytes=ver,
        timestamp=ts,
        chunk_slots=chunk_slots,
        hdr_flags=hdr_flags,
        lod_count=lod_count,
        lod_vb_offsets=lod_vb_offsets,
        lod_ib_offsets=lod_ib_offsets,
        submeshes=submeshes,
        pre_bone_blob=pre_bone_blob,
        bone_hashes=bone_hashes,
        aabb=aabb,
        post_aabb_blob=post_aabb_blob,
        lod_buffers=lod_buffers,
    )


def _build_chunk0_bytes(pac: PacFile) -> bytes:
    c0 = bytearray()
    c0.extend(struct.pack("<IB", pac.hdr_flags, pac.lod_count))
    c0.extend(struct.pack(f"<{pac.lod_count}I", *pac.lod_vb_offsets))
    c0.extend(struct.pack(f"<{pac.lod_count}I", *pac.lod_ib_offsets))
    c0.extend(struct.pack("<H", len(pac.submeshes)))
    for sm in pac.submeshes:
        nb = sm.name.encode("ascii")
        mb = sm.material.encode("ascii")
        c0.append(len(nb))
        c0.extend(nb)
        c0.append(len(mb))
        c0.extend(mb)
        c0.extend(sm.flags)
        c0.extend(struct.pack("<8f", *sm.bbox_params))
        c0.append(sm.lod_count)
        c0.extend(struct.pack("<4B", *sm.lod_map))
        c0.extend(struct.pack(f"<{sm.lod_count}H", *sm.vcounts))
        c0.extend(struct.pack(f"<{sm.lod_count}I", *sm.icounts))
    if pac.aabb is not None:
        c0.extend(pac.pre_bone_blob)
        c0.extend(struct.pack("<H", len(pac.bone_hashes)))
        c0.extend(struct.pack(f"<{len(pac.bone_hashes)}I", *pac.bone_hashes))
        c0.extend(struct.pack("<6f", *pac.aabb))
        c0.extend(pac.post_aabb_blob)
    else:
        c0.extend(pac.post_aabb_blob)
    return bytes(c0)


def _build_lod_bytes(lb: PacLodBuffer) -> bytes:
    buf = bytearray(len(lb.vertices) * PAC_VERTEX_STRIDE + len(lb.indices) * 2)
    for vi, v in enumerate(lb.vertices):
        VERT_STRUCT.pack_into(
            buf,
            vi * PAC_VERTEX_STRIDE,
            v.px_u16,
            v.py_u16,
            v.pz_u16,
            v.pw_u16,
            v.uv0_u,
            v.uv0_v,
            v.uv1_u,
            v.uv1_v,
            v.tbn_u32,
            v.bone_w0,
            v.bone_w1,
            *v.weights,
            *v.color,
        )
    struct.pack_into(f"<{len(lb.indices)}H", buf, len(lb.vertices) * PAC_VERTEX_STRIDE, *lb.indices)
    return bytes(buf)


def recompute_lod_offsets(pac: PacFile) -> None:
    """Recompute uncompressed lod_vb_offsets and lod_ib_offsets in Chunk 0."""
    # Chunk 0 length does not depend on the values of lod_vb_offsets/lod_ib_offsets
    c0_len = len(_build_chunk0_bytes(pac))
    # Sort lod_buffers by chunk_index ascending (coarsest -> LOD 0)
    sorted_lods = sorted(pac.lod_buffers, key=lambda b: b.chunk_index)
    running_off = PAC_HEADER_SIZE + c0_len
    vb_by_rank: List[int] = []
    ib_by_rank: List[int] = []
    for lb in sorted_lods:
        vb_by_rank.append(running_off)
        ib_by_rank.append(running_off + len(lb.vertices) * PAC_VERTEX_STRIDE)
        running_off += len(lb.vertices) * PAC_VERTEX_STRIDE + len(lb.indices) * 2
    # Chunk 0 stores LOD 0 first, coarsest LOD last (reverse of chunk_index order)
    pac.lod_vb_offsets = tuple(reversed(vb_by_rank))
    pac.lod_ib_offsets = tuple(reversed(ib_by_rank))


def serialize_pac(
    pac: PacFile,
    exact_lz4_sizes: bool = False,
    recompute_offsets: bool = False,
) -> bytes:
    """Serialize a PacFile back into Crimson Desert .pac binary format."""
    if recompute_offsets:
        recompute_lod_offsets(pac)

    chunk_blobs: Dict[int, bytes] = {0: _build_chunk0_bytes(pac)}
    for lb in pac.lod_buffers:
        chunk_blobs[lb.chunk_index] = _build_lod_bytes(lb)

    out_chunks: List[bytes] = []
    new_slots: List[Tuple[int, int]] = []
    for idx in range(PAC_MAX_CHUNKS):
        orig_csz, _ = pac.chunk_slots[idx]
        if idx not in chunk_blobs:
            new_slots.append((0, 0))
            continue
        raw_chunk = chunk_blobs[idx]
        if orig_csz > 0:
            if exact_lz4_sizes:
                comp = compress_lz4_exact_size(raw_chunk, orig_csz)
            else:
                comp = lz4.block.compress(raw_chunk, mode="high_compression", compression=12, store_size=False)
            new_slots.append((len(comp), len(raw_chunk)))
            out_chunks.append(comp)
        else:
            new_slots.append((0, len(raw_chunk)))
            out_chunks.append(raw_chunk)

    out = bytearray()
    out.extend(b"PAR ")
    out.extend(pac.version_bytes)
    out.extend(struct.pack("<Q", pac.timestamp))
    for csz, usz in new_slots:
        out.extend(struct.pack("<II", csz, usz))
    for ch in out_chunks:
        out.extend(ch)
    return bytes(out)


def pack_pac_to_target_size(
    pac: PacFile,
    target_size: int,
    max_uncompressed_size: Optional[int] = None,
) -> Optional[bytes]:
    """Pack a PacFile to exact target_size bytes using selective LZ4 chunk compression.

    Returns exact target_size bytes when achievable (enabling zero-pamt-touch in-place
    .paz patching), or None if the uncompressed size exceeds max_uncompressed_size
    (which would overflow the engine's 0.pamt-allocated buffer at runtime) or if even
    full LZ4-HC compression exceeds target_size.
    """
    recompute_lod_offsets(pac)
    raw_blobs: Dict[int, bytes] = {0: _build_chunk0_bytes(pac)}
    for lb in pac.lod_buffers:
        raw_blobs[lb.chunk_index] = _build_lod_bytes(lb)

    present = sorted(raw_blobs.keys())
    uncomp_total = PAC_HEADER_SIZE + sum(len(raw_blobs[i]) for i in present)
    uncomp_limit = target_size if max_uncompressed_size is None else max_uncompressed_size
    if uncomp_total > uncomp_limit:
        return None
    if uncomp_total <= target_size:
        # Exact uncompressed match (or pad trailing zero bytes onto Chunk 0's post_aabb_blob
        # and recompute LOD offsets so csz == usz == target_size with 0.pamt 100% untouched).
        pad_bytes = target_size - uncomp_total
        if pad_bytes > 0:
            orig_post = pac.post_aabb_blob
            try:
                pac.post_aabb_blob = orig_post + (b"\x00" * pad_bytes)
                recompute_lod_offsets(pac)
                raw_blobs[0] = _build_chunk0_bytes(pac)
            finally:
                pac.post_aabb_blob = orig_post
                recompute_lod_offsets(pac)
        slots = [(0, len(raw_blobs[i])) if i in raw_blobs else (0, 0) for i in range(PAC_MAX_CHUNKS)]
        out = bytearray(b"PAR " + pac.version_bytes + struct.pack("<Q", pac.timestamp))
        for csz, usz in slots:
            out.extend(struct.pack("<II", csz, usz))
        for i in present:
            out.extend(raw_blobs[i])
        result = bytes(out)
        if len(result) != target_size:
            raise RuntimeError(f"Internal uncompressed pad mismatch: {len(result)} != {target_size}")
        return result

    # Pre-compute LZ4-HC compressed sizes for all present chunks
    hc_blobs: Dict[int, bytes] = {
        i: lz4.block.compress(raw_blobs[i], mode="high_compression", compression=12, store_size=False)
        for i in present
    }
    min_total = PAC_HEADER_SIZE + sum(min(len(raw_blobs[i]), len(hc_blobs[i])) for i in present)
    if min_total > target_size:
        return None

    # Compress chunks from largest to smallest until total <= target_size, then pad one compressed chunk
    chosen: Dict[int, Tuple[bool, bytes]] = {i: (False, raw_blobs[i]) for i in present}
    cur_total = uncomp_total

    # Order candidates by best compression savings (largest first)
    by_savings = sorted(present, key=lambda i: len(raw_blobs[i]) - len(hc_blobs[i]), reverse=True)
    compressed_indices: List[int] = []
    for idx in by_savings:
        if cur_total <= target_size:
            break
        if len(hc_blobs[idx]) < len(raw_blobs[idx]):
            cur_total -= len(raw_blobs[idx]) - len(hc_blobs[idx])
            chosen[idx] = (True, hc_blobs[idx])
            compressed_indices.append(idx)

    # If cur_total < target_size, expand one compressed chunk to hit target_size
    if cur_total < target_size:
        if not compressed_indices:
            # Uncompressed file is already smaller than target_size; cannot inflate raw chunks without padding
            return None
        delta = target_size - cur_total
        padded = False
        for pad_idx in reversed(compressed_indices):
            new_csz = len(chosen[pad_idx][1]) + delta
            if new_csz == len(raw_blobs[pad_idx]):
                chosen[pad_idx] = (False, raw_blobs[pad_idx])
                cur_total = target_size
                padded = True
                break
            if new_csz < len(raw_blobs[pad_idx]):
                try:
                    chosen[pad_idx] = (True, compress_lz4_exact_size(raw_blobs[pad_idx], new_csz))
                    cur_total = target_size
                    padded = True
                    break
                except (RuntimeError, ValueError):
                    continue
        if not padded:
            return None

    if cur_total != target_size:
        return None

    out = bytearray(b"PAR " + pac.version_bytes + struct.pack("<Q", pac.timestamp))
    for i in range(PAC_MAX_CHUNKS):
        if i not in chosen:
            out.extend(struct.pack("<II", 0, 0))
        else:
            is_comp, blob = chosen[i]
            csz = len(blob) if is_comp else 0
            usz = len(raw_blobs[i])
            out.extend(struct.pack("<II", csz, usz))
    for i in present:
        out.extend(chosen[i][1])

    result = bytes(out)
    if len(result) != target_size:
        raise RuntimeError(f"Internal pack_pac_to_target_size mismatch: {len(result)} != {target_size}")
    return result
