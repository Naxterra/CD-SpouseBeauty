"""Nax-SpouseBeauty CLI: Photorealistic 4K female texture & beauty patcher for Crimson Desert.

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
import struct
import sys
import tempfile
import time
from typing import List, Tuple

import cv2

from enhance_textures import (
    decode_dds_to_png,
    encode_dds,
    enhance_body_diffuse,
    enhance_face_diffuse,
    enhance_face_normal,
    find_texconv,
)
from pamt import FileEntry, PamtArchive
from patcher import STATE_FILENAME, ReplacementSpec, apply_patch, uninstall_patch


def is_target_female_face_diffuse(name: str) -> bool:
    """Return True if a texture name is an adult female face diffuse map."""
    nl = name.lower()
    if "phw_00_head" not in nl:
        return False
    # Exclude non-diffuse maps by suffix or keyword
    if any(nl.endswith(s) for s in ("_n", "_sp", "_m", "_alpha", "_disp", "_f")):
        return False
    if any(k in nl for k in ("makeup", "eyebrow", "wrinkle", "_old_")):
        return False
    # Never touch male assets
    if "phm" in nl or "nhm" in nl:
        return False
    return True


def is_target_female_face_normal(name: str) -> bool:
    """Return True if a texture name is an adult female face normal map."""
    nl = name.lower()
    if "phw_00_head" not in nl or not nl.endswith("_n"):
        return False
    if any(k in nl for k in ("makeup", "eyebrow", "wrinkle", "_old_")):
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


def discover_target_textures(arc: PamtArchive) -> List[Tuple[FileEntry, str]]:
    """Return list of (FileEntry, kind) for all uncompressed RAW target female textures.

    kind is one of: 'face_diffuse', 'face_normal', 'body_diffuse', 'body_normal'.
    """
    results: List[Tuple[FileEntry, str]] = []
    for entry in arc.list_folder("character/texture"):
        if entry.ext.lower() != ".dds":
            continue
        # Only process raw uncompressed DDS entries (csz == usz)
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
    args: Tuple[str, str, bytes, str, int, str, str]
) -> Tuple[str, bytes]:
    """Worker: decode vanilla DDS -> enhance -> encode legacy DDS -> return (vfs_path, dds_bytes)."""
    vfs_path, name, vanilla_dds, kind, upscale, work_dir, texconv = args
    fmt = _detect_dds_format(vanilla_dds)

    in_dds = os.path.join(work_dir, f"{name}_in.dds")
    with open(in_dds, "wb") as f:
        f.write(vanilla_dds)

    in_png = decode_dds_to_png(in_dds, work_dir, texconv=texconv)
    bgr = cv2.imread(in_png, cv2.IMREAD_COLOR)
    if bgr is None:
        raise RuntimeError(f"Failed to read decoded PNG: {in_png}")

    if kind == "face_diffuse":
        out_bgr = enhance_face_diffuse(bgr, upscale=upscale)
    elif kind == "face_normal":
        out_bgr = enhance_face_normal(bgr, upscale=upscale)
    elif kind == "body_diffuse":
        out_bgr = enhance_body_diffuse(bgr, upscale=upscale)
    elif kind == "body_normal":
        out_bgr = enhance_face_normal(bgr, upscale=upscale)
    else:
        raise ValueError(f"Unknown texture kind: {kind}")

    out_png = os.path.join(work_dir, f"{name}.png")
    cv2.imwrite(out_png, out_bgr)
    out_dds_path = encode_dds(out_png, work_dir, fmt=fmt, texconv=texconv)
    with open(out_dds_path, "rb") as f:
        dds_bytes = f.read()

    # Clean up intermediate temp files immediately to keep disk usage tiny
    for p in (in_dds, in_png, out_png, out_dds_path):
        try:
            os.remove(p)
        except OSError:
            pass

    return vfs_path, dds_bytes


def run_install(game_dir: str, upscale: int = 2, workers: int = 4, limit: int = 0) -> None:
    group_dir = os.path.join(game_dir, "0009")
    texconv = find_texconv()

    # Always read targets from pristine vanilla 0.pamt if already installed
    bak_path = os.path.join(group_dir, "0.pamt.nax_beauty_bak")
    if os.path.isfile(bak_path):
        from patcher import _load_pamt_from_file

        arc = _load_pamt_from_file(group_dir, bak_path)
    else:
        arc = PamtArchive(group_dir)

    targets = discover_target_textures(arc)
    if limit > 0:
        targets = targets[:limit]

    counts = {}
    for _, k in targets:
        counts[k] = counts.get(k, 0) + 1
    print(f"Discovered {len(targets)} target female textures: {counts}")

    t0 = time.time()
    replacements: List[ReplacementSpec] = []
    with tempfile.TemporaryDirectory(prefix="nax_spousebeauty_") as tmpdir:
        jobs = []
        for entry, kind in targets:
            vanilla_dds = arc.read_uncompressed_dds(entry)
            jobs.append((entry.full_path, entry.name, vanilla_dds, kind, upscale, tmpdir, texconv))

        done = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            for vfs_path, dds_bytes in pool.map(_process_one_texture, jobs):
                replacements.append(ReplacementSpec(vfs_path=vfs_path, data=dds_bytes, flags=0x01))
                done += 1
                if done % 20 == 0 or done == len(jobs):
                    elapsed = time.time() - t0
                    print(f"  Processed {done}/{len(jobs)} textures ({elapsed:.1f}s)")

    print(f"Writing non-destructive mod archive and updating 0009/0.pamt...")
    state = apply_patch(group_dir, replacements)
    total_mb = state["mod_paz_size"] / (1024 * 1024)
    print(
        f"Installed Nax-SpouseBeauty: {len(replacements)} textures packed into "
        f"0009/{state['mod_paz_id']}.paz ({total_mb:.1f} MB). Vanilla archives untouched."
    )


def run_uninstall(game_dir: str) -> None:
    group_dir = os.path.join(game_dir, "0009")
    if uninstall_patch(group_dir):
        print("Uninstalled Nax-SpouseBeauty and restored exact byte-for-byte vanilla 0009/0.pamt.")
    else:
        print("Nax-SpouseBeauty is not currently installed in this game directory.")


def run_status(game_dir: str) -> None:
    group_dir = os.path.join(game_dir, "0009")
    state_path = os.path.join(group_dir, STATE_FILENAME)
    if not os.path.isfile(state_path):
        print("Status: NOT INSTALLED (vanilla).")
        return
    with open(state_path, "r", encoding="utf-8") as f:
        state = json.load(f)
    mb = state.get("mod_paz_size", 0) / (1024 * 1024)
    print(
        f"Status: INSTALLED -> 0009/{state['mod_paz_id']}.paz ({mb:.1f} MB), "
        f"{len(state.get('patched_files', []))} textures patched."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Nax-SpouseBeauty standalone patcher for Crimson Desert")
    parser.add_argument(
        "--game-dir",
        required=True,
        help="Path to Crimson Desert installation directory (containing 0009\\0.pamt)",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--install", action="store_true", help="Build and install photorealistic 4K female textures")
    group.add_argument("--uninstall", action="store_true", help="Restore exact vanilla 0.pamt and remove mod archive")
    group.add_argument("--status", action="store_true", help="Show current installation status")
    parser.add_argument("--upscale", type=int, default=2, choices=(1, 2), help="Resolution multiplier (default: 2 = 4K)")
    parser.add_argument("--workers", type=int, default=4, help="Parallel worker threads (default: 4)")
    parser.add_argument("--limit", type=int, default=0, help="Limit texture count (for quick smoke tests)")
    args = parser.parse_args()

    if args.install:
        run_install(args.game_dir, upscale=args.upscale, workers=args.workers, limit=args.limit)
    elif args.uninstall:
        run_uninstall(args.game_dir)
    elif args.status:
        run_status(args.game_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
