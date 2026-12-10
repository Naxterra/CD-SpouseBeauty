"""Safe in-place .paz byte-slice patcher and uninstaller for Nax-SpouseBeauty.

Design:
- Never modifies 0.pamt or meta/0.papgt (preserves signed manifest integrity 100%).
- Validates exact byte-length match (len(new_data) == entry.compressed_size == entry.uncompressed_size)
  for every replacement BEFORE modifying any .paz file on disk.
- Saves every overwritten vanilla byte slice with SHA-256 checksum into a pristine
  undo journal (nax_beauty_backup.bin + nax_beauty_state.json) on first install.
- Rolls back any already-written slices automatically if an error occurs midway.
- Restores exact byte-for-byte vanilla .paz contents on uninstall.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from typing import Dict, List, Tuple

from pamt import PamtArchive

BACKUP_BIN_FILENAME = "nax_beauty_backup.bin"
STATE_FILENAME = "nax_beauty_state.json"


@dataclass
class ReplacementSpec:
    vfs_path: str
    data: bytes
    flags: int = 0x01
    allow_compressed: bool = False


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def cleanup_stale_state(group_dir: str) -> None:
    """Remove stale backup/state files without touching any .paz archive."""
    for fname in (STATE_FILENAME, BACKUP_BIN_FILENAME):
        path = os.path.join(group_dir, fname)
        if os.path.isfile(path):
            os.remove(path)


def check_paz_writable(group_dir: str, paz_ids: List[int]) -> None:
    """Verify every target .paz archive can be opened for read/write before heavy work."""
    for paz_id in sorted(set(paz_ids)):
        paz_path = os.path.join(group_dir, f"{paz_id}.paz")
        try:
            with open(paz_path, "r+b"):
                pass
        except PermissionError as exc:
            raise PermissionError(
                f"Cannot write to {paz_path} (file is locked or read-only; close Crimson Desert before installing)."
            ) from exc


def inspect_patch_state(group_dir: str, check_hashes: bool = True) -> Dict[str, object]:
    """Inspect whether the in-place patch is installed, active, reverted, or stale after a game update."""
    pamt_path = os.path.join(group_dir, "0.pamt")
    backup_bin_path = os.path.join(group_dir, BACKUP_BIN_FILENAME)
    state_path = os.path.join(group_dir, STATE_FILENAME)

    has_state = os.path.isfile(state_path)
    has_backup = os.path.isfile(backup_bin_path)
    if not has_state and not has_backup:
        return {
            "status": "not_installed",
            "patched_count": 0,
            "active_count": 0,
            "vanilla_count": 0,
            "moved_count": 0,
            "reason": "Not installed.",
        }
    if not has_state or not has_backup:
        return {
            "status": "stale_corrupt",
            "patched_count": 0,
            "active_count": 0,
            "vanilla_count": 0,
            "moved_count": 0,
            "reason": "Incomplete backup/state files.",
        }

    with open(state_path, "r", encoding="utf-8") as f:
        state = json.load(f)
    entries = state.get("entries", [])

    if not os.path.isfile(pamt_path):
        raise FileNotFoundError(f"0.pamt not found in {group_dir}")

    current_pamt_sha = sha256_file(pamt_path)
    recorded_pamt_sha = state.get("pamt_sha256")
    if recorded_pamt_sha and recorded_pamt_sha != current_pamt_sha:
        return {
            "status": "stale_game_update",
            "patched_count": len(entries),
            "active_count": 0,
            "vanilla_count": 0,
            "moved_count": len(entries),
            "reason": "0.pamt changed since install (game updated).",
        }

    arc = PamtArchive(group_dir)
    moved_count = 0
    for item in entries:
        entry = arc.find(item["vfs_path"])
        if (
            entry is None
            or entry.paz_id != item["paz_id"]
            or entry.paz_offset != item["paz_offset"]
            or entry.compressed_size != item["size"]
        ):
            moved_count += 1

    if moved_count > 0:
        return {
            "status": "stale_game_update",
            "patched_count": len(entries),
            "active_count": 0,
            "vanilla_count": 0,
            "moved_count": moved_count,
            "reason": f"{moved_count}/{len(entries)} patched entries moved or changed in 0.pamt (game updated).",
        }

    if not check_hashes:
        return {
            "status": "installed",
            "patched_count": len(entries),
            "active_count": len(entries),
            "vanilla_count": 0,
            "moved_count": 0,
            "reason": "State matches 0.pamt layout.",
        }

    active_count = 0
    vanilla_count = 0
    other_count = 0
    by_paz: Dict[int, List[dict]] = {}
    for item in entries:
        by_paz.setdefault(item["paz_id"], []).append(item)

    for paz_id, items in by_paz.items():
        paz_path = os.path.join(group_dir, f"{paz_id}.paz")
        if not os.path.isfile(paz_path):
            other_count += len(items)
            continue
        with open(paz_path, "rb") as pf:
            for item in items:
                pf.seek(item["paz_offset"])
                cur_bytes = pf.read(item["size"])
                if len(cur_bytes) != item["size"]:
                    other_count += 1
                    continue
                cur_sha = sha256_bytes(cur_bytes)
                patched_sha = item.get("patched_sha256")
                if patched_sha and cur_sha == patched_sha:
                    active_count += 1
                elif cur_sha == item["vanilla_sha256"]:
                    vanilla_count += 1
                elif patched_sha is None:
                    active_count += 1
                else:
                    other_count += 1

    if len(entries) > 0 and active_count == len(entries):
        status = "installed"
        reason = f"All {active_count} patched assets are active."
    elif len(entries) > 0 and vanilla_count == len(entries):
        status = "reverted_vanilla"
        reason = f"All {vanilla_count} tracked slots currently hold vanilla bytes (reverted by game update or file verification)."
    else:
        status = "partial"
        reason = f"Active: {active_count}, vanilla: {vanilla_count}, other: {other_count} out of {len(entries)}."

    return {
        "status": status,
        "patched_count": len(entries),
        "active_count": active_count,
        "vanilla_count": vanilla_count,
        "moved_count": 0,
        "reason": reason,
    }


def apply_inplace_patch(
    group_dir: str,
    replacements: List[ReplacementSpec],
    _fail_after_count: int = -1,
) -> Dict[str, object]:
    """Patch exact-size uncompressed entries in-place inside existing .paz archives.

    Never touches 0.pamt or meta/0.papgt. Preserves pristine vanilla bytes in
    nax_beauty_backup.bin so uninstall restores exact byte-for-byte vanilla files.
    """
    if not replacements:
        raise ValueError("No replacements provided")

    pamt_path = os.path.join(group_dir, "0.pamt")
    if not os.path.isfile(pamt_path):
        raise FileNotFoundError(f"0.pamt not found in {group_dir}")

    # Discard stale backup/state automatically if the game was updated or verified
    prior_info = inspect_patch_state(group_dir, check_hashes=True)
    if prior_info["status"] in ("stale_game_update", "stale_corrupt", "reverted_vanilla"):
        cleanup_stale_state(group_dir)

    pamt_sha = sha256_file(pamt_path)
    arc = PamtArchive(group_dir)
    backup_bin_path = os.path.join(group_dir, BACKUP_BIN_FILENAME)
    state_path = os.path.join(group_dir, STATE_FILENAME)

    # 1. Resolve and strictly validate every replacement before touching disk
    resolved: List[Tuple[int, int, int, ReplacementSpec]] = []  # (paz_id, offset, size, spec)
    seen_keys = set()
    for spec in replacements:
        entry = arc.find(spec.vfs_path)
        if entry is None:
            raise KeyError(f"Target VFS path not found in 0.pamt: {spec.vfs_path}")
        if not spec.allow_compressed and entry.compressed_size != entry.uncompressed_size:
            raise ValueError(
                f"Target {spec.vfs_path} is compressed (csz={entry.compressed_size} != usz={entry.uncompressed_size}); in-place requires raw entry"
            )
        if len(spec.data) != entry.compressed_size:
            raise ValueError(
                f"Exact size mismatch for {spec.vfs_path}: replacement is {len(spec.data)} B, vanilla slot is {entry.compressed_size} B"
            )
        key = (entry.paz_id, entry.paz_offset)
        if key in seen_keys:
            raise ValueError(f"Duplicate replacement for VFS path: {spec.vfs_path}")
        seen_keys.add(key)
        resolved.append((entry.paz_id, entry.paz_offset, entry.compressed_size, spec))

    # 2. Load existing pristine backup index (if re-patching) or create a new one
    existing_entries: Dict[str, dict] = {}
    if os.path.isfile(state_path) and os.path.isfile(backup_bin_path):
        with open(state_path, "r", encoding="utf-8") as f:
            prev_state = json.load(f)
        for item in prev_state.get("entries", []):
            existing_entries[item["vfs_path"].lower()] = item
    else:
        # Start fresh backup binary
        with open(backup_bin_path, "wb"):
            pass

    # Append vanilla bytes for any newly-patched VFS paths into nax_beauty_backup.bin
    orig_slices: List[Tuple[int, int, bytes]] = []  # for immediate rollback if write fails
    new_backup_items: List[dict] = list(existing_entries.values())

    with open(backup_bin_path, "ab") as bf:
        backup_offset = bf.tell()
        for paz_id, offset, size, spec in resolved:
            paz_path = os.path.join(group_dir, f"{paz_id}.paz")
            with open(paz_path, "rb") as pf:
                pf.seek(offset)
                cur_bytes = pf.read(size)
            if len(cur_bytes) != size:
                raise IOError(f"Short read from {paz_path} at offset {offset}")
            orig_slices.append((paz_id, offset, cur_bytes))

            k = spec.vfs_path.lower()
            patched_sha = sha256_bytes(spec.data)
            if k not in existing_entries:
                bf.write(cur_bytes)
                item = {
                    "vfs_path": spec.vfs_path,
                    "paz_id": paz_id,
                    "paz_offset": offset,
                    "size": size,
                    "backup_offset": backup_offset,
                    "vanilla_sha256": sha256_bytes(cur_bytes),
                    "patched_sha256": patched_sha,
                }
                existing_entries[k] = item
                new_backup_items.append(item)
                backup_offset += size
            else:
                existing_entries[k]["patched_sha256"] = patched_sha

    # 3. Write replacements in-place, rolling back cleanly on any failure
    written_indices: List[int] = []
    try:
        # Group writes by paz_id to minimize file open/close churn
        by_paz: Dict[int, List[Tuple[int, int, bytes]]] = {}
        for idx, (paz_id, offset, _, spec) in enumerate(resolved):
            by_paz.setdefault(paz_id, []).append((idx, offset, spec.data))

        total_written = 0
        for paz_id, writes in by_paz.items():
            paz_path = os.path.join(group_dir, f"{paz_id}.paz")
            with open(paz_path, "r+b") as pf:
                for idx, offset, data in writes:
                    if _fail_after_count >= 0 and total_written >= _fail_after_count:
                        raise IOError("Injected test failure during in-place .paz write")
                    pf.seek(offset)
                    pf.write(data)
                    written_indices.append(idx)
                    total_written += 1

        state = {
            "mode": "inplace",
            "pamt_sha256": pamt_sha,
            "patched_count": len(new_backup_items),
            "entries": new_backup_items,
        }
        tmp_state = state_path + ".tmp"
        with open(tmp_state, "w", encoding="utf-8") as sf:
            json.dump(state, sf, indent=2)
        os.replace(tmp_state, state_path)
        return state
    except Exception:
        # Restore every slice written during this call
        for idx in written_indices:
            paz_id, offset, orig_data = orig_slices[idx]
            paz_path = os.path.join(group_dir, f"{paz_id}.paz")
            with open(paz_path, "r+b") as pf:
                pf.seek(offset)
                pf.write(orig_data)
        if not os.path.isfile(state_path) and os.path.isfile(backup_bin_path):
            try:
                os.remove(backup_bin_path)
            except OSError:
                pass
        raise


def uninstall_inplace_patch(group_dir: str) -> bool:
    """Restore exact byte-for-byte vanilla bytes into every patched .paz file.

    If a game update changed 0.pamt or moved .paz offsets, refuses to write old
    backup bytes into the updated .paz files and cleans up the stale backup instead.
    """
    backup_bin_path = os.path.join(group_dir, BACKUP_BIN_FILENAME)
    state_path = os.path.join(group_dir, STATE_FILENAME)

    info = inspect_patch_state(group_dir, check_hashes=True)
    if info["status"] == "not_installed":
        return False
    if info["status"] in ("stale_game_update", "stale_corrupt"):
        cleanup_stale_state(group_dir)
        return False
    if info["status"] == "reverted_vanilla":
        cleanup_stale_state(group_dir)
        return True

    with open(state_path, "r", encoding="utf-8") as f:
        state = json.load(f)
    entries = state.get("entries", [])

    # Verify backup integrity before writing anything back
    by_paz: Dict[int, List[Tuple[int, bytes, str]]] = {}
    with open(backup_bin_path, "rb") as bf:
        for item in entries:
            bf.seek(item["backup_offset"])
            raw = bf.read(item["size"])
            if len(raw) != item["size"]:
                raise RuntimeError(f"Backup truncated for {item['vfs_path']}")
            actual_sha = sha256_bytes(raw)
            if actual_sha != item["vanilla_sha256"]:
                raise RuntimeError(
                    f"Backup checksum mismatch for {item['vfs_path']}: expected {item['vanilla_sha256']}, got {actual_sha}"
                )
            by_paz.setdefault(item["paz_id"], []).append((item["paz_offset"], raw, item["vanilla_sha256"]))

    # Restore exact vanilla bytes
    for paz_id, restores in by_paz.items():
        paz_path = os.path.join(group_dir, f"{paz_id}.paz")
        with open(paz_path, "r+b") as pf:
            for offset, raw, _ in restores:
                pf.seek(offset)
                pf.write(raw)

    os.remove(state_path)
    os.remove(backup_bin_path)
    return True
