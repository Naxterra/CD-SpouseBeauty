"""glTF 2.0 (.glb) <-> Crimson Desert .pac mesh exporter and importer.

Zero external glTF dependencies (uses Python stdlib + numpy).
Exports rigged 2_phw .pac outfits with the phw_01.pab armature and 6-bone
skinning (JOINTS_0/WEIGHTS_0 + JOINTS_1/WEIGHTS_1) for Blender editing, and
imports Blender-exported .glb meshes back into valid Crimson Desert .pac files.
"""

from __future__ import annotations

import base64
import json
import math
import os
import struct
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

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
    recompute_lod_offsets,
)

GLB_MAGIC = 0x46546C67       # b"glTF"
GLB_VERSION = 2
GLB_CHUNK_JSON = 0x4E4F534A  # b"JSON"
GLB_CHUNK_BIN = 0x004E4942   # b"BIN\x00"

# glTF 2.0 componentType constants
COMP_BYTE = 5120
COMP_UBYTE = 5121
COMP_SHORT = 5122
COMP_USHORT = 5123
COMP_UINT = 5125
COMP_FLOAT = 5126

_COMP_DTYPE = {
    COMP_BYTE: np.int8,
    COMP_UBYTE: np.uint8,
    COMP_SHORT: np.int16,
    COMP_USHORT: np.uint16,
    COMP_UINT: np.uint32,
    COMP_FLOAT: np.float32,
}

_TYPE_COUNT = {
    "SCALAR": 1,
    "VEC2": 2,
    "VEC3": 3,
    "VEC4": 4,
    "MAT2": 4,
    "MAT3": 9,
    "MAT4": 16,
}


def _mat4_to_trs(m16: Sequence[float]) -> Tuple[List[float], List[float], List[float]]:
    """Decompose a glTF column-major (PA row-major) 4x4 matrix into (T, R_xyzw, S)."""
    # Columns 0, 1, 2 are rows 0, 1, 2 in PA row-major layout; translation is indices 12..14
    tx, ty, tz = float(m16[12]), float(m16[13]), float(m16[14])
    r00, r10, r20 = float(m16[0]), float(m16[1]), float(m16[2])
    r01, r11, r21 = float(m16[4]), float(m16[5]), float(m16[6])
    r02, r12, r22 = float(m16[8]), float(m16[9]), float(m16[10])

    sx = math.sqrt(r00 * r00 + r10 * r10 + r20 * r20) or 1.0
    sy = math.sqrt(r01 * r01 + r11 * r11 + r21 * r21) or 1.0
    sz = math.sqrt(r02 * r02 + r12 * r12 + r22 * r22) or 1.0

    # Normalize rotation basis
    m00, m10, m20 = r00 / sx, r10 / sx, r20 / sx
    m01, m11, m21 = r01 / sy, r11 / sy, r21 / sy
    m02, m12, m22 = r02 / sz, r12 / sz, r22 / sz

    # Check determinant for reflection
    det = (
        m00 * (m11 * m22 - m12 * m21)
        - m01 * (m10 * m22 - m12 * m20)
        + m02 * (m10 * m21 - m11 * m20)
    )
    if det < 0.0:
        sx = -sx
        m00, m10, m20 = -m00, -m10, -m20

    # Rotation matrix to unit quaternion (x, y, z, w)
    trace = m00 + m11 + m22
    if trace > 0.0:
        s = math.sqrt(trace + 1.0) * 2.0
        qw = 0.25 * s
        qx = (m21 - m12) / s
        qy = (m02 - m20) / s
        qz = (m10 - m01) / s
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(max(1e-12, 1.0 + m00 - m11 - m22)) * 2.0
        qw = (m21 - m12) / s
        qx = 0.25 * s
        qy = (m01 + m10) / s
        qz = (m02 + m20) / s
    elif m11 > m22:
        s = math.sqrt(max(1e-12, 1.0 + m11 - m00 - m22)) * 2.0
        qw = (m02 - m20) / s
        qx = (m01 + m10) / s
        qy = 0.25 * s
        qz = (m12 + m21) / s
    else:
        s = math.sqrt(max(1e-12, 1.0 + m22 - m00 - m11)) * 2.0
        qw = (m10 - m01) / s
        qx = (m02 + m20) / s
        qy = (m12 + m21) / s
        qz = 0.25 * s

    ql = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw) or 1.0
    return [tx, ty, tz], [qx / ql, qy / ql, qz / ql, qw / ql], [sx, sy, sz]


def _normalize_weights_u8(raw_weights: Sequence[float]) -> Tuple[int, ...]:
    """Quantize up to 6 non-negative float weights into uint8[8] summing to exact 255."""
    w6 = [max(0.0, float(raw_weights[i])) if i < len(raw_weights) else 0.0 for i in range(6)]
    total = sum(w6)
    if total <= 1e-9:
        return (255, 0, 0, 0, 0, 0, 0, 0)
    scaled = [(w / total) * 255.0 for w in w6]
    floors = [int(math.floor(x)) for x in scaled]
    rem = 255 - sum(floors)
    # Largest-remainder distribution
    fracs = sorted(range(6), key=lambda i: scaled[i] - floors[i], reverse=True)
    for k in range(rem):
        floors[fracs[k % 6]] += 1
    return (floors[0], floors[1], floors[2], floors[3], floors[4], floors[5], 0, 0)


def _compute_vertex_normals_and_tangents(
    positions: np.ndarray,
    uvs: np.ndarray,
    indices: np.ndarray,
    normals: Optional[np.ndarray] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """Compute smooth vertex normals (if absent) and Mikk-style UV tangents (VEC4)."""
    nv = len(positions)
    tris = indices.reshape(-1, 3)

    if normals is None:
        acc_n = np.zeros((nv, 3), dtype=np.float64)
        p0 = positions[tris[:, 0]]
        p1 = positions[tris[:, 1]]
        p2 = positions[tris[:, 2]]
        fn = np.cross(p1 - p0, p2 - p0)
        np.add.at(acc_n, tris[:, 0], fn)
        np.add.at(acc_n, tris[:, 1], fn)
        np.add.at(acc_n, tris[:, 2], fn)
        lens = np.linalg.norm(acc_n, axis=1, keepdims=True)
        normals_out = np.where(lens > 1e-9, acc_n / np.maximum(lens, 1e-9), np.array([0.0, 0.0, 1.0]))
    else:
        normals_out = normals.astype(np.float64, copy=False)

    acc_t = np.zeros((nv, 3), dtype=np.float64)
    acc_b = np.zeros((nv, 3), dtype=np.float64)
    p0 = positions[tris[:, 0]]
    p1 = positions[tris[:, 1]]
    p2 = positions[tris[:, 2]]
    uv0 = uvs[tris[:, 0]]
    uv1 = uvs[tris[:, 1]]
    uv2 = uvs[tris[:, 2]]
    e1 = p1 - p0
    e2 = p2 - p0
    du1 = uv1[:, 0] - uv0[:, 0]
    dv1 = uv1[:, 1] - uv0[:, 1]
    du2 = uv2[:, 0] - uv0[:, 0]
    dv2 = uv2[:, 1] - uv0[:, 1]
    det = du1 * dv2 - du2 * dv1
    safe_det = np.where(np.abs(det) > 1e-8, det, 1.0)
    mask = (np.abs(det) > 1e-8)[:, None]
    t_tri = np.where(mask, (dv2[:, None] * e1 - dv1[:, None] * e2) / safe_det[:, None], 0.0)
    b_tri = np.where(mask, (-du2[:, None] * e1 + du1[:, None] * e2) / safe_det[:, None], 0.0)
    for col in range(3):
        np.add.at(acc_t, tris[:, col], t_tri)
        np.add.at(acc_b, tris[:, col], b_tri)

    tangents_out = np.zeros((nv, 4), dtype=np.float32)
    for i in range(nv):
        n = normals_out[i]
        t = acc_t[i] - n * float(np.dot(n, acc_t[i]))
        tl = float(np.linalg.norm(t))
        if tl > 1e-7:
            t = t / tl
            handed = -1.0 if float(np.dot(np.cross(n, t), acc_b[i])) < 0.0 else 1.0
        else:
            t = np.array([1.0, 0.0, 0.0]) if abs(n[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
            t = t - n * float(np.dot(n, t))
            t = t / max(float(np.linalg.norm(t)), 1e-9)
            handed = 1.0
        tangents_out[i, 0:3] = t
        tangents_out[i, 3] = handed

    return normals_out.astype(np.float32), tangents_out


def export_pac_to_glb(
    pac: PacFile,
    bones: Sequence[PabBone],
    out_glb_path: str,
    meta_path: Optional[str] = None,
) -> str:
    """Export LOD 0 of a parsed PacFile to a rigged glTF 2.0 .glb file + .pacmeta.json sidecar."""
    if not pac.lod_buffers:
        raise ValueError("PacFile contains no LOD geometry buffers")

    bone_by_hash: Dict[int, PabBone] = {b.bone_hash: b for b in bones}
    bone_by_idx: Dict[int, PabBone] = {b.index: b for b in bones}

    # Build minimal connected skeleton subset: all bones in pac.bone_hashes + their ancestors
    needed_pab_indices = set()
    for bh in pac.bone_hashes:
        b = bone_by_hash.get(bh)
        while b is not None and b.index not in needed_pab_indices:
            needed_pab_indices.add(b.index)
            b = bone_by_idx.get(b.parent_index) if b.parent_index >= 0 else None

    # Sort by original phw_01.pab index so parents always precede children
    ordered_bones = [bone_by_idx[i] for i in sorted(needed_pab_indices)]
    pab_idx_to_joint_idx = {b.index: ji for ji, b in enumerate(ordered_bones)}

    # Map .pac local bone palette index -> glTF joint index
    palette_to_joint: List[int] = []
    for bh in pac.bone_hashes:
        b = bone_by_hash.get(bh)
        palette_to_joint.append(pab_idx_to_joint_idx[b.index] if b is not None else 0)

    bin_buf = bytearray()
    buffer_views: List[dict] = []
    accessors: List[dict] = []

    def append_accessor(
        arr: np.ndarray,
        comp_type: int,
        acc_type: str,
        target: Optional[int] = None,
        normalized: bool = False,
        include_minmax: bool = False,
    ) -> int:
        # 4-byte align every bufferView
        while len(bin_buf) % 4 != 0:
            bin_buf.append(0)
        raw = np.ascontiguousarray(arr).tobytes()
        bv_offset = len(bin_buf)
        bin_buf.extend(raw)
        bv = {
            "buffer": 0,
            "byteOffset": bv_offset,
            "byteLength": len(raw),
        }
        if target is not None:
            bv["target"] = target
        bv_idx = len(buffer_views)
        buffer_views.append(bv)

        acc: dict = {
            "bufferView": bv_idx,
            "componentType": comp_type,
            "count": int(arr.shape[0]),
            "type": acc_type,
        }
        if normalized:
            acc["normalized"] = True
        if include_minmax and arr.shape[0] > 0:
            if arr.ndim == 1:
                acc["min"] = [float(arr.min())]
                acc["max"] = [float(arr.max())]
            else:
                acc["min"] = [float(x) for x in arr.min(axis=0)]
                acc["max"] = [float(x) for x in arr.max(axis=0)]
        acc_idx = len(accessors)
        accessors.append(acc)
        return acc_idx

    # Build glTF materials (deduplicated by material name)
    materials: List[dict] = []
    mat_index_by_name: Dict[str, int] = {}
    for sm in pac.submeshes:
        if sm.material not in mat_index_by_name:
            mat_index_by_name[sm.material] = len(materials)
            materials.append(
                {
                    "name": sm.material,
                    "pbrMetallicRoughness": {
                        "baseColorFactor": [0.85, 0.85, 0.85, 1.0],
                        "metallicFactor": 0.0,
                        "roughnessFactor": 0.7,
                    },
                    "doubleSided": True,
                }
            )

    # Extract LOD 0 (highest chunk_index)
    lod0 = max(pac.lod_buffers, key=lambda b: b.chunk_index)
    primitives: List[dict] = []
    v_cursor = 0
    i_cursor = 0

    for sm in pac.submeshes:
        vc = sm.vcounts[0]
        ic = sm.icounts[0]
        verts = lod0.vertices[v_cursor : v_cursor + vc]
        idxs = lod0.indices[i_cursor : i_cursor + ic]
        v_cursor += vc
        i_cursor += ic

        pos_arr = np.zeros((vc, 3), dtype=np.float32)
        nrm_arr = np.zeros((vc, 3), dtype=np.float32)
        tan_arr = np.zeros((vc, 4), dtype=np.float32)
        uv0_arr = np.zeros((vc, 2), dtype=np.float32)
        uv1_arr = np.zeros((vc, 2), dtype=np.float32)
        col_arr = np.zeros((vc, 4), dtype=np.uint8)
        j0_arr = np.zeros((vc, 4), dtype=np.uint16)
        w0_arr = np.zeros((vc, 4), dtype=np.float32)
        j1_arr = np.zeros((vc, 4), dtype=np.uint16)
        w1_arr = np.zeros((vc, 4), dtype=np.float32)

        for vi, v in enumerate(verts):
            pos_arr[vi] = decode_position(v.px_u16, v.py_u16, v.pz_u16, sm.bbox_params)
            nrm, tan = decode_tbn(v.tbn_u32)
            nrm_arr[vi] = nrm
            tan_arr[vi] = tan
            uv0_arr[vi] = (float16_bits_to_float(v.uv0_u), float16_bits_to_float(v.uv0_v))
            uv1_arr[vi] = (float16_bits_to_float(v.uv1_u), float16_bits_to_float(v.uv1_v))
            col_arr[vi] = v.color

            b_idxs = decode_bone_indices(v.bone_w0, v.bone_w1)
            # Standard skinned mesh uses weights[0..5]
            raw_w = list(v.weights[:6])
            wsum = sum(raw_w)
            if wsum > 0:
                wf = [x / float(wsum) for x in raw_w]
            else:
                wf = [1.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            mapped_j = [
                palette_to_joint[bi] if 0 <= bi < len(palette_to_joint) else 0
                for bi in b_idxs
            ]
            j0_arr[vi] = (mapped_j[0], mapped_j[1], mapped_j[2], mapped_j[3])
            w0_arr[vi] = (wf[0], wf[1], wf[2], wf[3])
            j1_arr[vi] = (mapped_j[4], mapped_j[5], 0, 0)
            w1_arr[vi] = (wf[4], wf[5], 0.0, 0.0)

        idx_arr = np.array(idxs, dtype=np.uint16)

        attrs = {
            "POSITION": append_accessor(pos_arr, COMP_FLOAT, "VEC3", target=34962, include_minmax=True),
            "NORMAL": append_accessor(nrm_arr, COMP_FLOAT, "VEC3", target=34962),
            "TANGENT": append_accessor(tan_arr, COMP_FLOAT, "VEC4", target=34962),
            "TEXCOORD_0": append_accessor(uv0_arr, COMP_FLOAT, "VEC2", target=34962),
            "TEXCOORD_1": append_accessor(uv1_arr, COMP_FLOAT, "VEC2", target=34962),
            "COLOR_0": append_accessor(col_arr, COMP_UBYTE, "VEC4", target=34962, normalized=True),
        }
        if ordered_bones:
            attrs["JOINTS_0"] = append_accessor(j0_arr, COMP_USHORT, "VEC4", target=34962)
            attrs["WEIGHTS_0"] = append_accessor(w0_arr, COMP_FLOAT, "VEC4", target=34962)
            attrs["JOINTS_1"] = append_accessor(j1_arr, COMP_USHORT, "VEC4", target=34962)
            attrs["WEIGHTS_1"] = append_accessor(w1_arr, COMP_FLOAT, "VEC4", target=34962)

        idx_acc = append_accessor(idx_arr, COMP_USHORT, "SCALAR", target=34963)
        primitives.append(
            {
                "attributes": attrs,
                "indices": idx_acc,
                "material": mat_index_by_name[sm.material],
                "extras": {
                    "pac_submesh_name": sm.name,
                    "pac_submesh_flags": sm.flags.hex(),
                    "pac_bbox_f01": [float(sm.bbox_params[0]), float(sm.bbox_params[1])],
                },
            }
        )

    # Build glTF nodes: node 0 = mesh node, nodes 1..K = skeleton joints
    nodes: List[dict] = []
    mesh_node: dict = {"name": os.path.splitext(os.path.basename(out_glb_path))[0], "mesh": 0}
    if ordered_bones:
        mesh_node["skin"] = 0
    nodes.append(mesh_node)

    joint_node_indices: List[int] = []
    root_joint_nodes: List[int] = []
    children_map: Dict[int, List[int]] = {}

    for ji, b in enumerate(ordered_bones):
        node_idx = 1 + ji
        joint_node_indices.append(node_idx)
        t, r, s = _mat4_to_trs(b.local_matrix)
        jnode: dict = {
            "name": b.name,
            "translation": t,
            "rotation": r,
            "scale": s,
        }
        nodes.append(jnode)
        if b.parent_index in pab_idx_to_joint_idx:
            p_node_idx = 1 + pab_idx_to_joint_idx[b.parent_index]
            children_map.setdefault(p_node_idx, []).append(node_idx)
        else:
            root_joint_nodes.append(node_idx)

    for p_node_idx, ch_list in children_map.items():
        nodes[p_node_idx]["children"] = ch_list

    skins: List[dict] = []
    if ordered_bones:
        ibm_arr = np.array([b.inv_bind_matrix for b in ordered_bones], dtype=np.float32)
        ibm_acc = append_accessor(ibm_arr, COMP_FLOAT, "MAT4")
        skin_obj: dict = {
            "name": "phw_01",
            "inverseBindMatrices": ibm_acc,
            "joints": joint_node_indices,
        }
        if root_joint_nodes:
            skin_obj["skeleton"] = root_joint_nodes[0]
        skins.append(skin_obj)

    while len(bin_buf) % 4 != 0:
        bin_buf.append(0)

    gltf: dict = {
        "asset": {"version": "2.0", "generator": "Nax-SpouseBeauty pac_gltf"},
        "scene": 0,
        "scenes": [{"name": "Scene", "nodes": [0] + root_joint_nodes}],
        "nodes": nodes,
        "meshes": [{"name": mesh_node["name"], "primitives": primitives}],
        "materials": materials,
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"byteLength": len(bin_buf)}],
    }
    if skins:
        gltf["skins"] = skins

    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    while len(json_bytes) % 4 != 0:
        json_bytes += b" "

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_buf)
    glb = bytearray()
    glb.extend(struct.pack("<III", GLB_MAGIC, GLB_VERSION, total_len))
    glb.extend(struct.pack("<II", len(json_bytes), GLB_CHUNK_JSON))
    glb.extend(json_bytes)
    glb.extend(struct.pack("<II", len(bin_buf), GLB_CHUNK_BIN))
    glb.extend(bin_buf)

    os.makedirs(os.path.dirname(os.path.abspath(out_glb_path)), exist_ok=True)
    with open(out_glb_path, "wb") as f:
        f.write(glb)

    # Write sidecar .pacmeta.json for lossless metadata round-trip
    if meta_path is None:
        meta_path = os.path.splitext(out_glb_path)[0] + ".pacmeta.json"
    meta = {
        "version_bytes": pac.version_bytes.hex(),
        "timestamp": pac.timestamp,
        "hdr_flags": pac.hdr_flags,
        "lod_count": pac.lod_count,
        "lod_chunk_indices": [lb.chunk_index for lb in sorted(pac.lod_buffers, key=lambda b: b.chunk_index)],
        "submeshes": [
            {
                "name": sm.name,
                "material": sm.material,
                "flags": sm.flags.hex(),
                "bbox_f01": [float(sm.bbox_params[0]), float(sm.bbox_params[1])],
            }
            for sm in pac.submeshes
        ],
        "post_aabb_blob_b64": base64.b64encode(pac.post_aabb_blob).decode("ascii"),
    }
    with open(meta_path, "w", encoding="utf-8") as mf:
        json.dump(meta, mf, indent=2)

    return out_glb_path


def _read_glb(glb_path: str) -> Tuple[dict, bytes]:
    with open(glb_path, "rb") as f:
        data = f.read()
    if len(data) < 20:
        raise ValueError("Truncated GLB file")
    magic, version, total_len = struct.unpack_from("<III", data, 0)
    if magic != GLB_MAGIC or version != GLB_VERSION:
        raise ValueError(f"Unsupported GLB header: magic=0x{magic:08x}, version={version}")
    pos = 12
    gltf_json: Optional[dict] = None
    bin_data = b""
    while pos + 8 <= min(len(data), total_len):
        clen, ctype = struct.unpack_from("<II", data, pos)
        pos += 8
        chunk = data[pos : pos + clen]
        pos += clen
        if ctype == GLB_CHUNK_JSON:
            gltf_json = json.loads(chunk.decode("utf-8"))
        elif ctype == GLB_CHUNK_BIN:
            bin_data = chunk
    if gltf_json is None:
        raise ValueError("GLB missing JSON chunk")
    return gltf_json, bin_data


def _read_accessor(gltf: dict, bin_data: bytes, acc_idx: int) -> np.ndarray:
    acc = gltf["accessors"][acc_idx]
    bv = gltf["bufferViews"][acc["bufferView"]]
    dtype = _COMP_DTYPE[acc["componentType"]]
    ncomp = _TYPE_COUNT[acc["type"]]
    count = acc["count"]
    byte_off = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    byte_stride = bv.get("byteStride")
    item_size = np.dtype(dtype).itemsize * ncomp

    if byte_stride and byte_stride != item_size:
        out = np.empty((count, ncomp), dtype=dtype)
        for i in range(count):
            off = byte_off + i * byte_stride
            out[i] = np.frombuffer(bin_data, dtype=dtype, count=ncomp, offset=off)
        return out.reshape(count) if ncomp == 1 else out

    arr = np.frombuffer(bin_data, dtype=dtype, count=count * ncomp, offset=byte_off)
    return arr.reshape((count, ncomp)) if ncomp > 1 else arr.copy()


def _simplify_submesh_lod(
    vertices: Sequence[PacVertex],
    indices: Sequence[int],
    grid_divisions: int,
) -> Tuple[List[PacVertex], List[int]]:
    """Fast deterministic spatial vertex-clustering LOD decimator.

    Clusters vertices within a uniform 3D quantization grid over UNORM15 space
    [0..32767] and drops degenerate triangles, preserving valid skinning weights,
    normals, UVs, and 0-based uint16 indices. Falls back to original geometry if
    decimation would remove all triangles.
    """
    if len(vertices) <= 48 or len(indices) < 9 or grid_divisions <= 1:
        return list(vertices), list(indices)

    step = max(1, 32768 // grid_divisions)
    cell_to_new: Dict[Tuple[int, int, int], int] = {}
    old_to_new: List[int] = [0] * len(vertices)
    new_verts: List[PacVertex] = []

    for old_idx, v in enumerate(vertices):
        key = (v.px_u16 // step, v.py_u16 // step, v.pz_u16 // step)
        ni = cell_to_new.get(key)
        if ni is None:
            ni = len(new_verts)
            cell_to_new[key] = ni
            new_verts.append(v)
        old_to_new[old_idx] = ni

    new_indices: List[int] = []
    seen_tris = set()
    for t in range(0, len(indices), 3):
        a = old_to_new[indices[t]]
        b = old_to_new[indices[t + 1]]
        c = old_to_new[indices[t + 2]]
        if a == b or b == c or a == c:
            continue
        tri_key = (a, b, c)
        if tri_key in seen_tris:
            continue
        seen_tris.add(tri_key)
        new_indices.extend((a, b, c))

    if not new_indices:
        return list(vertices), list(indices)

    # Compact away any unreferenced vertices
    used = sorted(set(new_indices))
    if len(used) < len(new_verts):
        remap = {old: idx for idx, old in enumerate(used)}
        new_verts = [new_verts[old] for old in used]
        new_indices = [remap[i] for i in new_indices]

    return new_verts, new_indices


def import_glb_to_pac(
    glb_path: str,
    bones: Sequence[PabBone],
    template_pac: Optional[PacFile] = None,
    meta_path: Optional[str] = None,
    strip_cloth: bool = True,
    generate_lods: bool = True,
) -> PacFile:
    """Import a Blender-edited or custom rigged glTF 2.0 .glb into a valid Crimson Desert PacFile."""
    gltf, bin_data = _read_glb(glb_path)

    # Load metadata from sidecar .pacmeta.json or template_pac
    if meta_path is None:
        cand_meta = os.path.splitext(glb_path)[0] + ".pacmeta.json"
        if os.path.isfile(cand_meta):
            meta_path = cand_meta

    meta: Optional[dict] = None
    if meta_path and os.path.isfile(meta_path):
        with open(meta_path, "r", encoding="utf-8") as mf:
            meta = json.load(mf)

    if template_pac is not None:
        version_bytes = template_pac.version_bytes
        timestamp = template_pac.timestamp
        hdr_flags = template_pac.hdr_flags
        lod_count = template_pac.lod_count
        lod_chunk_indices = [lb.chunk_index for lb in sorted(template_pac.lod_buffers, key=lambda b: b.chunk_index)]
        post_aabb_blob = template_pac.post_aabb_blob
    elif meta is not None:
        version_bytes = bytes.fromhex(meta["version_bytes"])
        timestamp = int(meta["timestamp"])
        hdr_flags = int(meta["hdr_flags"])
        lod_count = int(meta["lod_count"])
        lod_chunk_indices = [int(x) for x in meta["lod_chunk_indices"]]
        post_aabb_blob = base64.b64decode(meta["post_aabb_blob_b64"])
    else:
        version_bytes = b"\x03\x09\x00\x01"
        timestamp = 0
        hdr_flags = 0x00002000
        lod_count = 4
        lod_chunk_indices = [1, 2, 3, 4]
        post_aabb_blob = b"\x00\x00\x00\x00"

    if strip_cloth:
        # Clear cloth pre-bone simulation flags so pure 6-bone skinning drives custom meshes cleanly
        hdr_flags &= ~0x01001300

    # Map bone names (case-insensitive) -> phw_01.pab bone hash
    bone_by_name_lower: Dict[str, PabBone] = {b.name.lower(): b for b in bones}
    nodes = gltf.get("nodes", [])
    skins = gltf.get("skins", [])
    materials = gltf.get("materials", [])
    meshes = gltf.get("meshes", [])
    if not meshes:
        raise ValueError("GLB contains no meshes")

    # Resolve skin joint index -> phw_01.pab bone hash
    joint_to_bone_hash: List[int] = []
    if skins:
        for node_idx in skins[0].get("joints", []):
            jname = nodes[node_idx].get("name", "")
            b = bone_by_name_lower.get(jname.lower())
            if b is None:
                # Blender sometimes appends .001 to duplicate names
                base_name = jname.split(".")[0].lower()
                b = bone_by_name_lower.get(base_name)
            joint_to_bone_hash.append(b.bone_hash if b is not None else 0)

    # Collect all primitives across all meshes in the GLB
    all_prims: List[Tuple[str, dict]] = []
    for m in meshes:
        mname = m.get("name", "CustomMesh")
        for pi, prim in enumerate(m.get("primitives", [])):
            all_prims.append((f"{mname}_{pi}" if len(m.get("primitives", [])) > 1 else mname, prim))
    if not all_prims:
        raise ValueError("GLB meshes contain no primitives")

    # Dynamic bone palette: collect every bone hash with nonzero weight
    palette_hashes: List[int] = []
    hash_to_palette_idx: Dict[int, int] = {}

    def get_palette_index(bhash: int) -> int:
        if bhash == 0:
            return 0
        idx = hash_to_palette_idx.get(bhash)
        if idx is None:
            idx = len(palette_hashes)
            hash_to_palette_idx[bhash] = idx
            palette_hashes.append(bhash)
        return idx

    # Ensure at least Bip01 Pelvis or first bone in palette if skinning exists
    submeshes: List[PacSubmesh] = []
    sorted_cidx = sorted(lod_chunk_indices)
    num_lods = len(sorted_cidx)
    # Per-global-LOD concatenated vertex & index lists (index 0 = LOD 0, index num_lods-1 = coarsest)
    lod_verts_by_level: List[List[PacVertex]] = [[] for _ in range(num_lods)]
    lod_idxs_by_level: List[List[int]] = [[] for _ in range(num_lods)]
    all_positions: List[Tuple[float, float, float]] = []

    # Grid divisions for LOD 1, LOD 2, LOD 3 spatial clustering (matches vanilla ~40% / ~14% / ~4% LOD ratios)
    lod_grid_divs = (0, 36, 18, 10)

    meta_subs = meta.get("submeshes", []) if meta else []
    for s_idx, (default_name, prim) in enumerate(all_prims):
        attrs = prim.get("attributes", {})
        if "POSITION" not in attrs:
            raise ValueError(f"Primitive {s_idx} missing POSITION attribute")

        pos_arr = _read_accessor(gltf, bin_data, attrs["POSITION"]).astype(np.float32)
        nv = len(pos_arr)
        if nv > 65535:
            raise ValueError(f"Submesh {s_idx} exceeds uint16 vertex limit ({nv} > 65535)")

        if "indices" in prim:
            idx_arr = _read_accessor(gltf, bin_data, prim["indices"]).astype(np.uint32)
        else:
            idx_arr = np.arange(nv, dtype=np.uint32)
        if len(idx_arr) % 3 != 0:
            raise ValueError(f"Submesh {s_idx} index count {len(idx_arr)} is not a multiple of 3")

        uv0_arr = (
            _read_accessor(gltf, bin_data, attrs["TEXCOORD_0"]).astype(np.float32)
            if "TEXCOORD_0" in attrs
            else np.zeros((nv, 2), dtype=np.float32)
        )
        uv1_arr = (
            _read_accessor(gltf, bin_data, attrs["TEXCOORD_1"]).astype(np.float32)
            if "TEXCOORD_1" in attrs
            else np.tile(np.array([[0.0, 1.0]], dtype=np.float32), (nv, 1))
        )

        nrm_in = _read_accessor(gltf, bin_data, attrs["NORMAL"]).astype(np.float32) if "NORMAL" in attrs else None
        if "TANGENT" in attrs and nrm_in is not None:
            nrm_arr = nrm_in
            tan_arr = _read_accessor(gltf, bin_data, attrs["TANGENT"]).astype(np.float32)
        else:
            nrm_arr, tan_arr = _compute_vertex_normals_and_tangents(pos_arr, uv0_arr, idx_arr, normals=nrm_in)

        if "COLOR_0" in attrs:
            raw_col = _read_accessor(gltf, bin_data, attrs["COLOR_0"])
            if raw_col.dtype == np.uint8:
                col_arr = raw_col.copy()
            elif raw_col.dtype == np.uint16:
                col_arr = (raw_col >> 8).astype(np.uint8)
            else:
                col_arr = np.clip(np.round(raw_col * 255.0), 0, 255).astype(np.uint8)
            if col_arr.shape[1] == 3:
                col_arr = np.hstack([col_arr, np.full((nv, 1), 255, dtype=np.uint8)])
        else:
            col_arr = np.full((nv, 4), 255, dtype=np.uint8)

        if strip_cloth:
            col_arr[:, 3] = 255

        j0_arr = _read_accessor(gltf, bin_data, attrs["JOINTS_0"]).astype(np.int32) if "JOINTS_0" in attrs else None
        if "WEIGHTS_0" in attrs:
            raw_w0 = _read_accessor(gltf, bin_data, attrs["WEIGHTS_0"])
            if raw_w0.dtype == np.uint8:
                w0_arr = raw_w0.astype(np.float32) / 255.0
            elif raw_w0.dtype == np.uint16:
                w0_arr = raw_w0.astype(np.float32) / 65535.0
            else:
                w0_arr = raw_w0.astype(np.float32)
        else:
            w0_arr = None
        j1_arr = _read_accessor(gltf, bin_data, attrs["JOINTS_1"]).astype(np.int32) if "JOINTS_1" in attrs else None
        if "WEIGHTS_1" in attrs:
            raw_w1 = _read_accessor(gltf, bin_data, attrs["WEIGHTS_1"])
            if raw_w1.dtype == np.uint8:
                w1_arr = raw_w1.astype(np.float32) / 255.0
            elif raw_w1.dtype == np.uint16:
                w1_arr = raw_w1.astype(np.float32) / 65535.0
            else:
                w1_arr = raw_w1.astype(np.float32)
        else:
            w1_arr = None

        extras = prim.get("extras", {})
        mat_idx = prim.get("material")
        mat_name = materials[mat_idx].get("name", default_name) if (mat_idx is not None and mat_idx < len(materials)) else default_name
        if s_idx < len(meta_subs):
            sm_name = str(extras.get("pac_submesh_name", meta_subs[s_idx]["name"]))
            sm_flags = bytes.fromhex(extras.get("pac_submesh_flags", meta_subs[s_idx]["flags"]))
            f01 = tuple(extras.get("pac_bbox_f01", meta_subs[s_idx]["bbox_f01"]))
        else:
            sm_name = str(extras.get("pac_submesh_name", default_name))
            sm_flags = bytes.fromhex(extras.get("pac_submesh_flags", "010001"))
            f01 = tuple(extras.get("pac_bbox_f01", [1.0, 1.0]))

        pos_list = [(float(p[0]), float(p[1]), float(p[2])) for p in pos_arr]
        all_positions.extend(pos_list)
        bbox_params = compute_bbox_params(pos_list, preserve_f01=(float(f01[0]), float(f01[1])))

        sm_lod0_verts: List[PacVertex] = []
        for vi in range(nv):
            qx, qy, qz = encode_position(pos_list[vi][0], pos_list[vi][1], pos_list[vi][2], bbox_params)
            tbn = encode_tbn(nrm_arr[vi], tan_arr[vi])
            u0 = float_to_float16_bits(float(uv0_arr[vi, 0]))
            v0 = float_to_float16_bits(float(uv0_arr[vi, 1]))
            u1 = float_to_float16_bits(float(uv1_arr[vi, 0]))
            v1 = float_to_float16_bits(float(uv1_arr[vi, 1]))

            pairs: List[Tuple[float, int]] = []
            if j0_arr is not None and w0_arr is not None:
                for k in range(4):
                    w = float(w0_arr[vi, k])
                    ji = int(j0_arr[vi, k])
                    if w > 1e-6 and 0 <= ji < len(joint_to_bone_hash) and joint_to_bone_hash[ji] != 0:
                        pairs.append((w, joint_to_bone_hash[ji]))
            if j1_arr is not None and w1_arr is not None:
                for k in range(4):
                    w = float(w1_arr[vi, k])
                    ji = int(j1_arr[vi, k])
                    if w > 1e-6 and 0 <= ji < len(joint_to_bone_hash) and joint_to_bone_hash[ji] != 0:
                        pairs.append((w, joint_to_bone_hash[ji]))

            merged: Dict[int, float] = {}
            for w, bh in pairs:
                merged[bh] = merged.get(bh, 0.0) + w
            top6 = sorted(merged.items(), key=lambda kv: kv[1], reverse=True)[:6]
            if top6:
                pal_idxs = [get_palette_index(bh) for bh, _ in top6]
                raw_ws = [w for _, w in top6]
            else:
                pelvis = bone_by_name_lower.get("bip01 pelvis")
                fallback_hash = pelvis.bone_hash if pelvis else (bones[0].bone_hash if bones else 0)
                pal_idxs = [get_palette_index(fallback_hash)]
                raw_ws = [1.0]

            bw0, bw1 = encode_bone_indices(pal_idxs)
            w_u8 = _normalize_weights_u8(raw_ws)
            rgba = (int(col_arr[vi, 0]), int(col_arr[vi, 1]), int(col_arr[vi, 2]), int(col_arr[vi, 3]))

            sm_lod0_verts.append(
                PacVertex(
                    px_u16=qx,
                    py_u16=qy,
                    pz_u16=qz,
                    pw_u16=0,
                    uv0_u=u0,
                    uv0_v=v0,
                    uv1_u=u1,
                    uv1_v=v1,
                    tbn_u32=tbn,
                    bone_w0=bw0,
                    bone_w1=bw1,
                    weights=w_u8,
                    color=rgba,
                )
            )

        sm_lod0_idxs = [int(x) for x in idx_arr]
        sm_vcounts: List[int] = []
        sm_icounts: List[int] = []

        for lvl in range(num_lods):
            if lvl == 0 or not generate_lods:
                lv, li = sm_lod0_verts, sm_lod0_idxs
            else:
                div = lod_grid_divs[lvl] if lvl < len(lod_grid_divs) else 12
                lv, li = _simplify_submesh_lod(sm_lod0_verts, sm_lod0_idxs, div)
            lod_verts_by_level[lvl].extend(lv)
            lod_idxs_by_level[lvl].extend(li)
            sm_vcounts.append(len(lv))
            sm_icounts.append(len(li))

        lod_map = tuple(min(i, num_lods - 1) for i in range(4))
        submeshes.append(
            PacSubmesh(
                name=sm_name,
                material=mat_name,
                flags=sm_flags,
                bbox_params=bbox_params,
                lod_count=num_lods,
                lod_map=lod_map,  # type: ignore[arg-type]
                vcounts=tuple(sm_vcounts),
                icounts=tuple(sm_icounts),
            )
        )

    # Compute global AABB
    xs = [p[0] for p in all_positions]
    ys = [p[1] for p in all_positions]
    zs = [p[2] for p in all_positions]
    aabb = (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))

    # Build LOD buffers ordered by chunk_index ascending (rank 0 = coarsest LOD, rank num_lods-1 = LOD 0)
    lod_buffers: List[PacLodBuffer] = []
    for rank, cidx in enumerate(sorted_cidx):
        glob_lod = (num_lods - 1) - rank
        lod_buffers.append(
            PacLodBuffer(
                cidx,
                0,
                0,
                lod_verts_by_level[glob_lod],
                tuple(lod_idxs_by_level[glob_lod]),
            )
        )

    pre_bone_blob = b""
    if not strip_cloth and template_pac is not None and template_pac.pre_bone_blob:
        pre_bone_blob = template_pac.pre_bone_blob
    elif not strip_cloth:
        # No pre_bone_blob available; clear cloth pre-bone flags to keep Chunk 0 consistent
        hdr_flags &= ~0x01001300

    pac = PacFile(
        version_bytes=version_bytes,
        timestamp=timestamp,
        chunk_slots=[(0, 0)] * PAC_MAX_CHUNKS,
        hdr_flags=hdr_flags,
        lod_count=len(sorted_cidx),
        lod_vb_offsets=(0,) * len(sorted_cidx),
        lod_ib_offsets=(0,) * len(sorted_cidx),
        submeshes=submeshes,
        pre_bone_blob=pre_bone_blob,
        bone_hashes=tuple(palette_hashes),
        aabb=aabb,
        post_aabb_blob=post_aabb_blob,
        lod_buffers=lod_buffers,
    )
    recompute_lod_offsets(pac)
    return pac
