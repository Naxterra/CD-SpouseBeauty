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
from pamt import FileEntry, PamtArchive
from patcher import (
    BACKUP_BIN_FILENAME,
    STATE_FILENAME,
    ReplacementSpec,
    apply_inplace_patch,
    check_paz_writable,
    cleanup_stale_state,
    inspect_patch_state,
    sha256_bytes,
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


def run_install(
    game_dir: str,
    workers: int = 6,
    limit: int = 0,
    include_textures: bool = True,
    include_body: bool = True,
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

    # Pre-flight check: verify all target .paz archives are writable before encoding textures
    tex_targets: List[Tuple[FileEntry, str]] = []
    if include_textures:
        tex_targets = discover_target_textures(arc)
        if limit > 0:
            tex_targets = tex_targets[:limit]
    pabc_targets = discover_target_body_pabcs(arc) if include_body else []
    target_paz_ids = [e.paz_id for e, _ in tex_targets] + [e.paz_id for e, _ in pabc_targets]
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

    print("Applying exact-size in-place patch (0009/0.pamt and meta/0.papgt untouched)...", flush=True)
    state = apply_inplace_patch(group_dir, replacements)
    print(
        f"Installed Nax-SpouseBeauty: {state['patched_count']} assets patched in-place. "
        f"0009/0.pamt and meta/0.papgt are 100% untouched.",
        flush=True,
    )


def run_uninstall(game_dir: str) -> None:
    group_dir = os.path.join(game_dir, "0009")
    info = inspect_patch_state(group_dir, check_hashes=True)
    if info["status"] in ("stale_game_update", "stale_corrupt"):
        cleanup_stale_state(group_dir)
        print(
            f"Game update detected ({info['reason']}). "
            f"Removed stale backup files without modifying updated .paz archives.",
            flush=True,
        )
        return
    if uninstall_inplace_patch(group_dir):
        print("Uninstalled Nax-SpouseBeauty and restored exact byte-for-byte vanilla .paz data.", flush=True)
    else:
        print("Nax-SpouseBeauty is not currently installed in this game directory.", flush=True)


def run_status(game_dir: str) -> None:
    group_dir = os.path.join(game_dir, "0009")
    info = inspect_patch_state(group_dir, check_hashes=True)
    status = info["status"]
    if status == "not_installed":
        print("Status: NOT INSTALLED (vanilla).", flush=True)
    elif status == "installed":
        print(
            f"Status: INSTALLED (active) -> "
            f"{info['active_count']}/{info['patched_count']} assets verified active; 0.pamt untouched.",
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
    parser.add_argument("--workers", type=int, default=6, help="Parallel worker threads (default: 6)")
    parser.add_argument("--limit", type=int, default=0, help="Limit texture count (for quick smoke tests)")
    body_group = parser.add_mutually_exclusive_group()
    body_group.add_argument("--no-body", action="store_true", help="Skip adult female body proportion .pabc patches")
    body_group.add_argument("--body-only", action="store_true", help="Patch only adult female body proportion .pabc files")
    args = parser.parse_args()

    if args.install:
        run_install(
            args.game_dir,
            workers=args.workers,
            limit=args.limit,
            include_textures=not args.body_only,
            include_body=not args.no_body,
        )
    elif args.uninstall:
        run_uninstall(args.game_dir)
    elif args.status:
        run_status(args.game_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
