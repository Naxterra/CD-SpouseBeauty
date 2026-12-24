"""Nax-SpouseBeauty CLI: Photorealistic female texture & beauty patcher for Crimson Desert.

Patches female face and body DDS textures in-place at exact vanilla byte lengths so
0009/0.pamt and meta/0.papgt stay 100% byte-for-byte vanilla (zero integrity errors).

Usage:
    python src/nax_spousebeauty.py --game-dir "E:\\Steam\\steamapps\\common\\Crimson Desert" --install
    python src/nax_spousebeauty.py --game-dir "E:\\Steam\\steamapps\\common\\Crimson Desert" --uninstall
    python src/nax_spousebeauty.py --game-dir "E:\\Steam\\steamapps\\common\\Crimson Desert" --status
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import sys
import tempfile
import time
from typing import List, Tuple

import cv2
import lz4.block

from enhance_textures import (
    decode_dds_to_png,
    encode_dds,
    enhance_body_diffuse,
    enhance_body_normal,
    enhance_body_specular,
    enhance_face_diffuse,
    enhance_face_normal,
    enhance_head_specular,
    find_texconv,
)
from outfit_patcher import build_outfit_replacements, load_outfit_delta_pack
from pac_codec import (
    PAC_HEADER_SIZE,
    pack_pac_to_target_size,
    parse_pab_skeleton,
    parse_pac,
    serialize_pac,
)
from pac_gltf import export_pac_to_glb, import_glb_to_pac
from pamt import FileEntry, PamtArchive
from patcher import (
    APPEND_STATE_FILENAME,
    BACKUP_BIN_FILENAME,
    PAMT_BACKUP_FILENAME,
    STATE_FILENAME,
    ReplacementSpec,
    apply_append_paz_patch,
    apply_inplace_patch,
    check_paz_writable,
    cleanup_stale_state,
    inspect_patch_state,
    sha256_bytes,
    sha256_file,
    uninstall_append_paz_patch,
    uninstall_inplace_patch,
)
from skeleton_patcher import (
    TARGET_ADULT_PABC_PROFILES,
    compress_lz4_exact_size,
    enhance_pabc_proportions,
    is_target_adult_pabc,
    parse_pab_bone_hashes,
)


TARGET_HEAD_SPECULAR_NAMES = frozenset({
    "cd_phw_00_head_0001_sp",
    "phw_00_head_0001_sp",
})

TARGET_BODY_SPECULAR_NAMES = frozenset({
    "phw_00_nude_00_0001_sp",
})


def is_target_female_face_diffuse(name: str) -> bool:
    """Return True if a texture name is an adult female face diffuse map."""
    nl = name.lower()
    if "phw_00_head" not in nl:
        return False
    if any(nl.endswith(s) for s in ("_n", "_sp", "_m", "_alpha", "_disp", "_f")):
        return False
    if any(k in nl for k in ("makeup", "eyebrow", "wrinkle", "_old_", "_child_", "_girl_")):
        return False
    if "phm" in nl or "nhm" in nl:
        return False
    return True


def is_target_female_face_normal(name: str) -> bool:
    """Return True if a texture name is an adult female face normal map."""
    nl = name.lower()
    if "phw_00_head" not in nl or not nl.endswith("_n"):
        return False
    if any(k in nl for k in ("makeup", "eyebrow", "wrinkle", "_old_", "_child_", "_girl_")):
        return False
    if "phm" in nl or "nhm" in nl:
        return False
    return True


def is_target_female_body_diffuse(name: str) -> bool:
    """Return True if a texture name is a female body skin diffuse map."""
    nl = name.lower()
    if "phw_00_nude" not in nl:
        return False
    if any(nl.endswith(s) for s in ("_n", "_sp", "_m", "_disp", "_alpha")):
        return False
    if "phm" in nl or "nhm" in nl:
        return False
    return True


def is_target_female_body_normal(name: str) -> bool:
    """Return True if a texture name is a female body skin normal map."""
    nl = name.lower()
    if "phw_00_nude" not in nl or not nl.endswith("_n"):
        return False
    if "phm" in nl or "nhm" in nl:
        return False
    return True


def is_target_female_head_specular(name: str) -> bool:
    """Return True if a texture name is a target female head specular/roughness map."""
    return name.lower() in TARGET_HEAD_SPECULAR_NAMES


def is_target_female_body_specular(name: str) -> bool:
    """Return True if a texture name is a target female body specular/roughness map."""
    return name.lower() in TARGET_BODY_SPECULAR_NAMES


def discover_target_textures(arc: PamtArchive) -> List[Tuple[FileEntry, str]]:
    """Return list of (FileEntry, kind) for all uncompressed RAW target female textures."""
    results: List[Tuple[FileEntry, str]] = []
    for entry in arc.list_folder("character/texture"):
        if entry.ext.lower() != ".dds":
            continue
        if entry.compressed_size != entry.uncompressed_size:
            continue
        if is_target_female_face_diffuse(entry.name):
            results.append((entry, "face_diffuse"))
        elif is_target_female_face_normal(entry.name):
            results.append((entry, "face_normal"))
        elif is_target_female_body_diffuse(entry.name):
            results.append((entry, "body_diffuse"))
        elif is_target_female_body_normal(entry.name):
            results.append((entry, "body_normal"))
        elif is_target_female_head_specular(entry.name):
            results.append((entry, "head_specular"))
        elif is_target_female_body_specular(entry.name):
            results.append((entry, "body_specular"))
    return results


def _detect_dds_format(dds_bytes: bytes) -> str:
    """Return texconv format string matching the vanilla 128-byte DDS FourCC."""
    if not dds_bytes.startswith(b"DDS ") or len(dds_bytes) < 128:
        raise ValueError("Invalid DDS header")
    fcc = dds_bytes[84:88]
    if fcc == b"DXT1":
        return "BC1_UNORM"
    if fcc == b"DXT5":
        return "BC3_UNORM"
    if fcc == b"BC5U":
        return "BC5_UNORM"
    if fcc == b"BC4U":
        return "BC4_UNORM"
    raise ValueError(f"Unsupported vanilla DDS FourCC: {fcc!r}")


def _process_one_texture(
    args: Tuple[str, str, bytes, str, str, str]
) -> Tuple[str, bytes]:
    """Worker: decode vanilla DDS -> supersample enhance -> encode exact-size legacy DDS."""
    vfs_path, name, vanilla_dds, kind, work_dir, texconv = args
    fmt = _detect_dds_format(vanilla_dds)

    in_dds = os.path.join(work_dir, f"{name}_in.dds")
    with open(in_dds, "wb") as f:
        f.write(vanilla_dds)

    in_png = decode_dds_to_png(in_dds, work_dir, texconv=texconv)
    bgr = cv2.imread(in_png, cv2.IMREAD_COLOR)
    if bgr is None:
        raise RuntimeError(f"Failed to read decoded PNG: {in_png}")

    orig_h, orig_w = bgr.shape[:2]

    # Enhance at 2x supersampled internal resolution, then downsample cleanly to exact vanilla
    # dimensions so in-place DDS byte size matches 100% while preserving crisp micro-detail.
    if kind == "face_diffuse":
        hi = enhance_face_diffuse(bgr, upscale=2)
    elif kind == "face_normal":
        hi = enhance_face_normal(bgr, upscale=1)
    elif kind == "body_diffuse":
        hi = enhance_body_diffuse(bgr, upscale=1)
    elif kind == "body_normal":
        hi = enhance_body_normal(bgr, upscale=1)
    elif kind == "head_specular":
        hi = enhance_head_specular(bgr)
    elif kind == "body_specular":
        hi = enhance_body_specular(bgr)
    else:
        raise ValueError(f"Unknown texture kind: {kind}")

    if hi.shape[0] != orig_h or hi.shape[1] != orig_w:
        out_bgr = cv2.resize(hi, (orig_w, orig_h), interpolation=cv2.INTER_AREA)
    else:
        out_bgr = hi

    out_png = os.path.join(work_dir, f"{name}.png")
    cv2.imwrite(out_png, out_bgr)
    out_dds_path = encode_dds(out_png, work_dir, fmt=fmt, texconv=texconv)
    with open(out_dds_path, "rb") as f:
        dds_bytes = f.read()

    if len(dds_bytes) != len(vanilla_dds):
        raise RuntimeError(
            f"Encoded DDS size mismatch for {vfs_path}: got {len(dds_bytes)}, expected {len(vanilla_dds)}"
        )

    for p in (in_dds, in_png, out_png, out_dds_path):
        try:
            os.remove(p)
        except OSError:
            pass

    return vfs_path, dds_bytes


def _read_vanilla_bytes(group_dir: str, arc: PamtArchive, entry: FileEntry) -> bytes:
    """Read pristine vanilla bytes for an entry (from undo backup if already installed)."""
    state_path = os.path.join(group_dir, STATE_FILENAME)
    backup_bin_path = os.path.join(group_dir, BACKUP_BIN_FILENAME)
    if os.path.isfile(state_path) and os.path.isfile(backup_bin_path):
        with open(state_path, "r", encoding="utf-8") as f:
            state = json.load(f)
        for item in state.get("entries", []):
            if item["vfs_path"].lower() == entry.full_path.lower():
                with open(backup_bin_path, "rb") as bf:
                    bf.seek(item["backup_offset"])
                    data = bf.read(item["size"])
                if len(data) != item["size"]:
                    raise RuntimeError(f"Backup truncated for {item['vfs_path']}")
                actual_sha = sha256_bytes(data)
                if actual_sha != item["vanilla_sha256"]:
                    raise RuntimeError(
                        f"Backup checksum mismatch for {item['vfs_path']}: "
                        f"expected {item['vanilla_sha256']}, got {actual_sha}"
                    )
                return data
    paz_path = os.path.join(group_dir, f"{entry.paz_id}.paz")
    with open(paz_path, "rb") as pf:
        pf.seek(entry.paz_offset)
        return pf.read(entry.compressed_size)


def discover_target_body_pabcs(arc: PamtArchive) -> List[Tuple[FileEntry, str]]:
    """Return list of (FileEntry, profile_name) for adult female nude/*.pabc variations."""
    results: List[Tuple[FileEntry, str]] = []
    for entry in arc.list_folder("character/binary/skeletonvariation/1_pc/2_phw/nude"):
        if entry.ext.lower() != ".pabc":
            continue
        if is_target_adult_pabc(entry.name):
            results.append((entry, TARGET_ADULT_PABC_PROFILES[entry.name.lower()]))
    return results


def build_body_pabc_replacements(group_dir: str, arc: PamtArchive) -> List[ReplacementSpec]:
    """Build exact-size LZ4 replacements for all target adult female .pabc files."""
    pab_entry = arc.find("character/model/1_pc/2_phw/phw_01.pab")
    if pab_entry is None:
        raise FileNotFoundError("Master female skeleton phw_01.pab not found in 0.pamt")
    pab_comp = _read_vanilla_bytes(group_dir, arc, pab_entry)
    pab_raw = (
        lz4.block.decompress(pab_comp, uncompressed_size=pab_entry.uncompressed_size)
        if pab_entry.compressed_size != pab_entry.uncompressed_size
        else pab_comp
    )
    bone_hash_map = parse_pab_bone_hashes(pab_raw)

    targets = discover_target_body_pabcs(arc)
    print(f"Discovered {len(targets)} target adult female body .pabc files.", flush=True)
    replacements: List[ReplacementSpec] = []
    for entry, profile in targets:
        is_compressed = entry.compressed_size != entry.uncompressed_size
        vanilla_comp = _read_vanilla_bytes(group_dir, arc, entry)
        vanilla_raw = (
            lz4.block.decompress(vanilla_comp, uncompressed_size=entry.uncompressed_size)
            if is_compressed
            else vanilla_comp
        )
        new_raw = enhance_pabc_proportions(vanilla_raw, profile, bone_hash_map)
        new_data = compress_lz4_exact_size(new_raw, entry.compressed_size) if is_compressed else new_raw
        replacements.append(
            ReplacementSpec(
                vfs_path=entry.full_path,
                data=new_data,
                flags=entry.flags,
                allow_compressed=is_compressed,
            )
        )
    return replacements


def _default_outfit_pack_path() -> str:
    return os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "assets", "outfits_pack.naxp"))


def run_install(
    game_dir: str,
    workers: int = 6,
    limit: int = 0,
    include_textures: bool = True,
    include_body: bool = True,
    include_outfits: bool = True,
    outfit_pack_path: str | None = None,
) -> None:
    group_dir = os.path.join(game_dir, "0009")
    prior = inspect_patch_state(group_dir, check_hashes=True)
    if prior["status"] in ("stale_game_update", "stale_corrupt", "reverted_vanilla"):
        print(
            f"Detected stale backup state ({prior['reason']}). "
            f"Discarding old backup and reading fresh vanilla assets from current .paz archives.",
            flush=True,
        )
        cleanup_stale_state(group_dir)

    arc = PamtArchive(group_dir)
    replacements: List[ReplacementSpec] = []

    pack_path = outfit_pack_path or _default_outfit_pack_path()
    outfit_entries = load_outfit_delta_pack(pack_path) if (include_outfits and os.path.isfile(pack_path)) else []

    # Pre-flight check: verify all target .paz archives are writable before encoding textures
    tex_targets: List[Tuple[FileEntry, str]] = []
    if include_textures:
        tex_targets = discover_target_textures(arc)
        if limit > 0:
            tex_targets = tex_targets[:limit]
    pabc_targets = discover_target_body_pabcs(arc) if include_body else []
    outfit_paz_ids = []
    for oe in outfit_entries:
        fe = arc.find(oe.vfs_path)
        if fe is not None:
            outfit_paz_ids.append(fe.paz_id)
    target_paz_ids = [e.paz_id for e, _ in tex_targets] + [e.paz_id for e, _ in pabc_targets] + outfit_paz_ids
    if target_paz_ids:
        check_paz_writable(group_dir, target_paz_ids)

    if include_textures:
        texconv = find_texconv()
        targets = tex_targets

        counts = {}
        for _, k in targets:
            counts[k] = counts.get(k, 0) + 1
        print(f"Discovered {len(targets)} target female textures: {counts}", flush=True)

        t0 = time.time()
        with tempfile.TemporaryDirectory(prefix="nax_spousebeauty_") as tmpdir:
            jobs = []
            for entry, kind in targets:
                vanilla_dds = _read_vanilla_bytes(group_dir, arc, entry)
                jobs.append((entry.full_path, entry.name, vanilla_dds, kind, tmpdir, texconv))

            done = 0
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                for vfs_path, dds_bytes in pool.map(_process_one_texture, jobs):
                    replacements.append(ReplacementSpec(vfs_path=vfs_path, data=dds_bytes, flags=0x01))
                    done += 1
                    if done % 20 == 0 or done == len(jobs):
                        elapsed = time.time() - t0
                        print(f"  Processed {done}/{len(jobs)} textures ({elapsed:.1f}s)", flush=True)

    if include_body:
        replacements.extend(build_body_pabc_replacements(group_dir, arc))

    if outfit_entries:
        def _read_outfit_vanilla(vfs_path: str) -> bytes:
            fe = arc.find(vfs_path)
            if fe is None:
                raise KeyError(f"Outfit target VFS path not found in 0.pamt: {vfs_path}")
            return _read_vanilla_bytes(group_dir, arc, fe)

        outfit_specs = build_outfit_replacements(pack_path, _read_outfit_vanilla)
        print(f"Built {len(outfit_specs)} custom 3D outfit & boot assets from {os.path.basename(pack_path)}.", flush=True)
        replacements.extend(outfit_specs)

    print("Applying exact-size in-place patch (0009/0.pamt and meta/0.papgt untouched)...", flush=True)
    state = apply_inplace_patch(group_dir, replacements)
    print(
        f"Installed Nax-SpouseBeauty: {state['patched_count']} assets patched in-place. "
        f"0009/0.pamt and meta/0.papgt are 100% untouched.",
        flush=True,
    )


def _load_vanilla_archive(group_dir: str) -> PamtArchive:
    """Load PamtArchive from pristine 0.pamt.nax_beauty_bak when append-paz is active."""
    pamt_path = os.path.join(group_dir, "0.pamt")
    pamt_bak_path = os.path.join(group_dir, PAMT_BACKUP_FILENAME)
    append_state_path = os.path.join(group_dir, APPEND_STATE_FILENAME)
    if os.path.isfile(pamt_bak_path) and os.path.isfile(append_state_path):
        try:
            with open(append_state_path, "r", encoding="utf-8") as sf:
                st = json.load(sf)
            if sha256_file(pamt_path) == st.get("patched_pamt_sha256"):
                return PamtArchive(group_dir, pamt_path=pamt_bak_path)
        except (OSError, json.JSONDecodeError):
            pass
    return PamtArchive(group_dir)


def _load_phw_skeleton(group_dir: str, arc: PamtArchive):
    pab_entry = arc.find("character/model/1_pc/2_phw/phw_01.pab")
    if pab_entry is None:
        raise FileNotFoundError("Master female skeleton phw_01.pab not found in 0.pamt")
    pab_comp = _read_vanilla_bytes(group_dir, arc, pab_entry)
    pab_raw = (
        lz4.block.decompress(pab_comp, uncompressed_size=pab_entry.uncompressed_size)
        if pab_entry.compressed_size != pab_entry.uncompressed_size
        else pab_comp
    )
    return parse_pab_skeleton(pab_raw)


def run_export_pac(game_dir: str, vfs_path: str, out_glb: str) -> None:
    group_dir = os.path.join(game_dir, "0009")
    arc = _load_vanilla_archive(group_dir)
    entry = arc.find(vfs_path)
    if entry is None:
        raise KeyError(f"VFS path not found in 0.pamt: {vfs_path}")
    bones = _load_phw_skeleton(group_dir, arc)
    bone_map = {b.bone_hash: b.name for b in bones}
    raw_pac = _read_vanilla_bytes(group_dir, arc, entry)
    pac = parse_pac(raw_pac, bone_map=bone_map)
    export_pac_to_glb(pac, bones, out_glb)
    lod0 = max(pac.lod_buffers, key=lambda b: b.chunk_index)
    print(
        f"Exported {entry.full_path} -> {out_glb} "
        f"(submeshes={len(pac.submeshes)}, lod0_verts={len(lod0.vertices)}, "
        f"lod0_tris={len(lod0.indices) // 3}, bones={len(pac.bone_hashes)}).",
        flush=True,
    )


def run_import_pac(
    game_dir: str,
    glb_path: str,
    target_vfs_path: str,
    out_pac: str,
    keep_cloth: bool = False,
) -> None:
    group_dir = os.path.join(game_dir, "0009")
    arc = _load_vanilla_archive(group_dir)
    entry = arc.find(target_vfs_path)
    if entry is None:
        raise KeyError(f"Target VFS path not found in 0.pamt: {target_vfs_path}")
    bones = _load_phw_skeleton(group_dir, arc)
    bone_map = {b.bone_hash: b.name for b in bones}
    vanilla_raw = _read_vanilla_bytes(group_dir, arc, entry)
    template_pac = parse_pac(vanilla_raw, bone_map=bone_map)
    custom_pac = import_glb_to_pac(
        glb_path,
        bones,
        template_pac=template_pac,
        strip_cloth=not keep_cloth,
    )
    packed_uncomp = serialize_pac(custom_pac, exact_lz4_sizes=False, recompute_offsets=True)
    exact_fit = (
        pack_pac_to_target_size(custom_pac, entry.compressed_size, max_uncompressed_size=entry.uncompressed_size)
        if len(packed_uncomp) <= entry.uncompressed_size
        else None
    )
    os.makedirs(os.path.dirname(os.path.abspath(out_pac)), exist_ok=True)
    final_bytes = exact_fit if exact_fit is not None else packed_uncomp
    with open(out_pac, "wb") as f:
        f.write(final_bytes)
    mode = "exact-size in-place (.paz only)" if exact_fit is not None else "append-.paz + 0.pamt fallback"
    print(
        f"Imported {glb_path} -> {out_pac} ({len(final_bytes)} B, vanilla slot={entry.compressed_size} B, "
        f"uncompressed={len(packed_uncomp)} B vs vanilla usz={entry.uncompressed_size} B; patch mode: {mode}).",
        flush=True,
    )


def run_install_pac(game_dir: str, pac_path: str, target_vfs_path: str) -> None:
    group_dir = os.path.join(game_dir, "0009")
    arc = _load_vanilla_archive(group_dir)
    entry = arc.find(target_vfs_path)
    if entry is None:
        raise KeyError(f"Target VFS path not found in 0.pamt: {target_vfs_path}")
    with open(pac_path, "rb") as f:
        raw_bytes = f.read()

    # Verify the custom .pac parses cleanly before touching any game archive
    bones = _load_phw_skeleton(group_dir, arc)
    bone_map = {b.bone_hash: b.name for b in bones}
    custom_pac = parse_pac(raw_bytes, bone_map=bone_map)
    uncomp_total = PAC_HEADER_SIZE + sum(usz for _, usz in custom_pac.chunk_slots)

    # Prefer exact-size in-place .paz patching when uncompressed total fits vanilla usz
    exact_bytes: bytes | None = None
    if len(raw_bytes) == entry.compressed_size and uncomp_total <= entry.uncompressed_size:
        exact_bytes = raw_bytes
    elif uncomp_total <= entry.uncompressed_size:
        exact_bytes = pack_pac_to_target_size(
            custom_pac, entry.compressed_size, max_uncompressed_size=entry.uncompressed_size
        )

    if exact_bytes is not None:
        check_paz_writable(group_dir, [entry.paz_id])
        apply_inplace_patch(
            group_dir,
            [
                ReplacementSpec(
                    vfs_path=entry.full_path,
                    data=exact_bytes,
                    flags=entry.flags,
                    allow_compressed=True,
                )
            ],
        )
        print(
            f"Installed {pac_path} in-place for {entry.full_path} ({len(exact_bytes)} B; 0.pamt untouched).",
            flush=True,
        )
    else:
        state = apply_append_paz_patch(
            group_dir,
            [(entry.full_path, raw_bytes, uncomp_total, entry.flags)],
        )
        print(
            f"Installed {pac_path} via append-paz ({state['custom_paz_id']}.paz) for {entry.full_path} "
            f"(csz={len(raw_bytes)} B, usz={uncomp_total} B; pristine 0.pamt backup saved).",
            flush=True,
        )


def run_uninstall(game_dir: str) -> None:
    group_dir = os.path.join(game_dir, "0009")
    reverted_append = uninstall_append_paz_patch(group_dir)
    info = inspect_patch_state(group_dir, check_hashes=True)
    if info["status"] in ("stale_game_update", "stale_corrupt"):
        cleanup_stale_state(group_dir)
        print(
            f"Game update detected ({info['reason']}). "
            f"Removed stale backup files without modifying updated .paz archives.",
            flush=True,
        )
        return
    reverted_inplace = uninstall_inplace_patch(group_dir)
    if reverted_inplace or reverted_append:
        print("Uninstalled Nax-SpouseBeauty and restored exact byte-for-byte vanilla archives.", flush=True)
    else:
        print("Nax-SpouseBeauty is not currently installed in this game directory.", flush=True)


def run_status(game_dir: str) -> None:
    group_dir = os.path.join(game_dir, "0009")
    info = inspect_patch_state(group_dir, check_hashes=True)
    status = info["status"]
    if status == "not_installed":
        print("Status: NOT INSTALLED (vanilla).", flush=True)
    elif status == "installed":
        pamt_note = (
            f"0.pamt patched via append-paz ({info.get('append_count', 0)} custom asset(s))."
            if info.get("pamt_modified")
            else "0.pamt untouched."
        )
        print(
            f"Status: INSTALLED (active) -> "
            f"{info['active_count']}/{info['patched_count']} assets verified active; {pamt_note}",
            flush=True,
        )
    elif status == "stale_game_update":
        print(
            f"Status: STALE (game updated) -> {info['reason']} "
            f"Mod is not active in-game. Run --install to re-apply cleanly.",
            flush=True,
        )
    elif status == "reverted_vanilla":
        print(
            f"Status: REVERTED (vanilla on disk) -> {info['reason']} "
            f"Run --install to re-apply cleanly.",
            flush=True,
        )
    else:
        print(f"Status: {status.upper()} -> {info['reason']}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Nax-SpouseBeauty standalone patcher for Crimson Desert")
    parser.add_argument(
        "--game-dir",
        required=True,
        help="Path to Crimson Desert installation directory (containing 0009\\0.pamt)",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--install", action="store_true", help="Build and install photorealistic female textures in-place")
    group.add_argument("--uninstall", action="store_true", help="Restore exact byte-for-byte vanilla .paz data")
    group.add_argument("--status", action="store_true", help="Show current installation status")
    group.add_argument("--export-pac", metavar="VFS_PATH", help="Export a 2_phw .pac mesh to rigged glTF 2.0 (.glb)")
    group.add_argument("--import-pac", metavar="GLB_PATH", help="Import a rigged .glb mesh back into a .pac file")
    group.add_argument("--install-pac", metavar="PAC_PATH", help="Install a custom .pac mesh reversibly into 0009")
    parser.add_argument("--target-pac", metavar="VFS_PATH", help="Target VFS .pac path for --import-pac or --install-pac")
    parser.add_argument("--out", metavar="PATH", help="Output file path for --export-pac or --import-pac")
    parser.add_argument("--keep-cloth", action="store_true", help="Preserve vanilla cloth flags on --import-pac")
    parser.add_argument("--workers", type=int, default=6, help="Parallel worker threads (default: 6)")
    parser.add_argument("--limit", type=int, default=0, help="Limit texture count (for quick smoke tests)")
    body_group = parser.add_mutually_exclusive_group()
    body_group.add_argument("--no-body", action="store_true", help="Skip adult female body proportion .pabc patches")
    body_group.add_argument("--body-only", action="store_true", help="Patch only adult female body proportion .pabc files")
    outfit_group = parser.add_mutually_exclusive_group()
    outfit_group.add_argument("--no-outfits", action="store_true", help="Skip custom 3D Witch & Heroine outfits and stiletto boots")
    outfit_group.add_argument("--outfits-only", action="store_true", help="Patch only custom 3D Witch & Heroine outfits and stiletto boots")
    args = parser.parse_args()

    if args.install:
        run_install(
            args.game_dir,
            workers=args.workers,
            limit=args.limit,
            include_textures=not (args.body_only or args.outfits_only),
            include_body=(not args.no_body) and (not args.outfits_only),
            include_outfits=(not args.no_outfits) and (not args.body_only),
        )
    elif args.uninstall:
        run_uninstall(args.game_dir)
    elif args.status:
        run_status(args.game_dir)
    elif args.export_pac:
        if not args.out:
            parser.error("--export-pac requires --out <path.glb>")
        run_export_pac(args.game_dir, args.export_pac, args.out)
    elif args.import_pac:
        if not args.target_pac or not args.out:
            parser.error("--import-pac requires --target-pac <vfs_path> and --out <path.pac>")
        run_import_pac(args.game_dir, args.import_pac, args.target_pac, args.out, keep_cloth=args.keep_cloth)
    elif args.install_pac:
        if not args.target_pac:
            parser.error("--install-pac requires --target-pac <vfs_path>")
        run_install_pac(args.game_dir, args.install_pac, args.target_pac)
    return 0


if __name__ == "__main__":
    sys.exit(main())
