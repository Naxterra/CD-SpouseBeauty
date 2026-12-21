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
PAMT_BACKUP_FILENAME = "0.pamt.nax_beauty_bak"
APPEND_STATE_FILENAME = "nax_beauty_append_state.json"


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


def _inspect_append_paz_state(group_dir: str) -> Dict[str, object]:
    """Inspect append-paz patch state (if any)."""
    pamt_path = os.path.join(group_dir, "0.pamt")
    pamt_bak_path = os.path.join(group_dir, PAMT_BACKUP_FILENAME)
    append_state_path = os.path.join(group_dir, APPEND_STATE_FILENAME)
    has_state = os.path.isfile(append_state_path)
    has_bak = os.path.isfile(pamt_bak_path)
    if not has_state and not has_bak:
        return {"status": "not_installed", "count": 0, "custom_paz_id": None}
    if not has_state or not has_bak:
        return {"status": "stale_corrupt", "count": 0, "custom_paz_id": None}
    try:
        with open(append_state_path, "r", encoding="utf-8") as sf:
            st = json.load(sf)
    except (OSError, json.JSONDecodeError):
        return {"status": "stale_corrupt", "count": 0, "custom_paz_id": None}
    if not os.path.isfile(pamt_path):
        return {"status": "stale_corrupt", "count": 0, "custom_paz_id": None}
    cur_sha = sha256_file(pamt_path)
    if cur_sha != st.get("patched_pamt_sha256"):
        return {
            "status": "stale_game_update",
            "count": len(st.get("entries", [])),
            "custom_paz_id": st.get("custom_paz_id"),
            "vanilla_pamt_sha256": st.get("vanilla_pamt_sha256"),
        }
    return {
        "status": "installed",
        "count": len(st.get("entries", [])),
        "custom_paz_id": st.get("custom_paz_id"),
        "vanilla_pamt_sha256": st.get("vanilla_pamt_sha256"),
        "patched_pamt_sha256": st.get("patched_pamt_sha256"),
    }


def inspect_patch_state(group_dir: str, check_hashes: bool = True) -> Dict[str, object]:
    """Inspect whether in-place and/or append-paz patches are installed, active, reverted, or stale."""
    pamt_path = os.path.join(group_dir, "0.pamt")
    backup_bin_path = os.path.join(group_dir, BACKUP_BIN_FILENAME)
    state_path = os.path.join(group_dir, STATE_FILENAME)
    append_info = _inspect_append_paz_state(group_dir)

    has_state = os.path.isfile(state_path)
    has_backup = os.path.isfile(backup_bin_path)
    if not has_state and not has_backup:
        if append_info["status"] == "installed":
            return {
                "status": "installed",
                "patched_count": append_info["count"],
                "active_count": append_info["count"],
                "vanilla_count": 0,
                "moved_count": 0,
                "append_count": append_info["count"],
                "pamt_modified": True,
                "reason": f"{append_info['count']} custom asset(s) active via append-paz ({append_info['custom_paz_id']}.paz).",
            }
        if append_info["status"] in ("stale_game_update", "stale_corrupt"):
            return {
                "status": append_info["status"],
                "patched_count": append_info["count"],
                "active_count": 0,
                "vanilla_count": 0,
                "moved_count": append_info["count"],
                "append_count": append_info["count"],
                "pamt_modified": False,
                "reason": "0.pamt changed since append-paz install (game updated)."
                if append_info["status"] == "stale_game_update"
                else "Incomplete append-paz backup/state files.",
            }
        return {
            "status": "not_installed",
            "patched_count": 0,
            "active_count": 0,
            "vanilla_count": 0,
            "moved_count": 0,
            "append_count": 0,
            "pamt_modified": False,
            "reason": "Not installed.",
        }
    if not has_state or not has_backup:
        return {
            "status": "stale_corrupt",
            "patched_count": 0,
            "active_count": 0,
            "vanilla_count": 0,
            "moved_count": 0,
            "append_count": append_info["count"],
            "pamt_modified": append_info["status"] == "installed",
            "reason": "Incomplete backup/state files.",
        }

    with open(state_path, "r", encoding="utf-8") as f:
        state = json.load(f)
    entries = state.get("entries", [])

    if not os.path.isfile(pamt_path):
        raise FileNotFoundError(f"0.pamt not found in {group_dir}")

    current_pamt_sha = sha256_file(pamt_path)
    recorded_pamt_sha = state.get("pamt_sha256")
    own_append_active = (
        append_info["status"] == "installed"
        and append_info.get("patched_pamt_sha256") == current_pamt_sha
        and append_info.get("vanilla_pamt_sha256") == recorded_pamt_sha
    )
    if recorded_pamt_sha and recorded_pamt_sha != current_pamt_sha and not own_append_active:
        return {
            "status": "stale_game_update",
            "patched_count": len(entries),
            "active_count": 0,
            "vanilla_count": 0,
            "moved_count": len(entries),
            "append_count": append_info["count"],
            "pamt_modified": False,
            "reason": "0.pamt changed since install (game updated).",
        }

    arc = (
        PamtArchive(group_dir, pamt_path=os.path.join(group_dir, PAMT_BACKUP_FILENAME))
        if own_append_active
        else PamtArchive(group_dir)
    )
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
            "append_count": append_info["count"],
            "pamt_modified": own_append_active,
            "reason": f"{moved_count}/{len(entries)} patched entries moved or changed in 0.pamt (game updated).",
        }

    if not check_hashes:
        return {
            "status": "installed",
            "patched_count": len(entries),
            "active_count": len(entries),
            "vanilla_count": 0,
            "moved_count": 0,
            "append_count": append_info["count"] if own_append_active else 0,
            "pamt_modified": own_append_active,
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
        "append_count": append_info["count"] if own_append_active else 0,
        "pamt_modified": own_append_active,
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

    # Always anchor pamt_sha and vanilla FileEntry lookups to the pristine vanilla 0.pamt
    # (never write in-place into a custom append-paz archive).
    append_info = _inspect_append_paz_state(group_dir)
    if append_info["status"] == "installed":
        vanilla_pamt_path = os.path.join(group_dir, PAMT_BACKUP_FILENAME)
        pamt_sha = sha256_file(vanilla_pamt_path)
        arc = PamtArchive(group_dir, pamt_path=vanilla_pamt_path)
        forbidden_paz_id = append_info.get("custom_paz_id")
    else:
        pamt_sha = sha256_file(pamt_path)
        arc = PamtArchive(group_dir)
        forbidden_paz_id = None
    backup_bin_path = os.path.join(group_dir, BACKUP_BIN_FILENAME)
    state_path = os.path.join(group_dir, STATE_FILENAME)

    # 1. Resolve and strictly validate every replacement before touching disk
    resolved: List[Tuple[int, int, int, ReplacementSpec]] = []  # (paz_id, offset, size, spec)
    seen_keys = set()
    for spec in replacements:
        entry = arc.find(spec.vfs_path)
        if entry is None:
            raise KeyError(f"Target VFS path not found in 0.pamt: {spec.vfs_path}")
        if forbidden_paz_id is not None and entry.paz_id == forbidden_paz_id:
            raise ValueError(f"Refusing to apply in-place patch into custom append-paz {forbidden_paz_id}.paz")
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


def apply_append_paz_patch(
    group_dir: str,
    replacements: List[Tuple[str, bytes, int, Optional[int]]],
    _fail_before_swap: bool = False,
) -> Dict[str, object]:
    """Safely patch oversized assets by writing a new 16-byte-aligned .paz and updating 0.pamt.

    Each item in replacements is (vfs_path, data_bytes, uncompressed_size, optional_flags).
    Never modifies vanilla 0.paz..N.paz files. Preserves a pristine 0.pamt.nax_beauty_bak
    with SHA-256 verification, merges previously append-patched entries on repeat installs,
    resets stale backup state after a game update, and rolls back completely on any failure.
    """
    if not replacements:
        raise ValueError("No replacements provided")

    pamt_path = os.path.join(group_dir, "0.pamt")
    pamt_bak_path = os.path.join(group_dir, PAMT_BACKUP_FILENAME)
    append_state_path = os.path.join(group_dir, APPEND_STATE_FILENAME)
    if not os.path.isfile(pamt_path):
        raise FileNotFoundError(f"0.pamt not found in {group_dir}")

    # Pre-check 0.pamt writability before doing any work
    try:
        with open(pamt_path, "r+b"):
            pass
    except PermissionError as exc:
        raise PermissionError(
            f"Cannot write to {pamt_path} (file is locked or read-only; close Crimson Desert before installing)."
        ) from exc

    # Detect stale append-paz state after a game update and discard it before reading fresh vanilla 0.pamt
    prior_append = _inspect_append_paz_state(group_dir)
    if prior_append["status"] in ("stale_game_update", "stale_corrupt"):
        if prior_append.get("custom_paz_id") is not None:
            stale_paz = os.path.join(group_dir, f"{prior_append['custom_paz_id']}.paz")
            if os.path.isfile(stale_paz):
                os.remove(stale_paz)
        for p in (pamt_bak_path, append_state_path):
            if os.path.isfile(p):
                os.remove(p)
        prior_append = {"status": "not_installed", "count": 0, "custom_paz_id": None}

    # Create pristine 0.pamt backup on first append-paz install
    created_backup = False
    if not os.path.isfile(pamt_bak_path):
        with open(pamt_path, "rb") as src:
            vanilla_pamt = src.read()
        with open(pamt_bak_path, "wb") as dst:
            dst.write(vanilla_pamt)
        vanilla_pamt_sha = sha256_bytes(vanilla_pamt)
        created_backup = True
    else:
        vanilla_pamt_sha = sha256_file(pamt_bak_path)

    # Always base new 0.pamt on the pristine vanilla backup
    arc = PamtArchive(group_dir, pamt_path=pamt_bak_path)

    # Collect existing append-paz entries to preserve unreplaced assets on repeat installs
    merged_map: Dict[str, Tuple[str, bytes, int, Optional[int]]] = {}
    prev_custom_paz_id: Optional[int] = None
    if prior_append["status"] == "installed":
        with open(append_state_path, "r", encoding="utf-8") as sf:
            prev_state = json.load(sf)
        prev_custom_paz_id = int(prev_state["custom_paz_id"])
        prev_paz_path = os.path.join(group_dir, f"{prev_custom_paz_id}.paz")
        if os.path.isfile(prev_paz_path):
            with open(prev_paz_path, "rb") as pf:
                for item in prev_state.get("entries", []):
                    pf.seek(item["paz_offset"])
                    old_bytes = pf.read(item["compressed_size"])
                    if len(old_bytes) == item["compressed_size"]:
                        merged_map[item["vfs_path"].lower()] = (
                            item["vfs_path"],
                            old_bytes,
                            int(item["uncompressed_size"]),
                            item.get("flags"),
                        )

    # Validate incoming replacements and merge over any prior entries for the same path
    seen_new = set()
    for vfs_path, data, usz, opt_flags in replacements:
        key = vfs_path.lower()
        if key in seen_new:
            raise ValueError(f"Duplicate replacement for VFS path: {vfs_path}")
        seen_new.add(key)
        if usz < len(data):
            raise ValueError(f"Invalid uncompressed_size ({usz}) < compressed_size ({len(data)}) for {vfs_path}")
        merged_map[key] = (vfs_path, data, usz, opt_flags)

    max_vanilla_id = max(info.paz_id for info in arc.paz_list)
    custom_paz_id = prev_custom_paz_id if prev_custom_paz_id is not None else (max_vanilla_id + 1)
    custom_paz_path = os.path.join(group_dir, f"{custom_paz_id}.paz")
    tmp_paz_path = custom_paz_path + ".tmp"
    bak_paz_path = custom_paz_path + ".bak_tmp"
    tmp_pamt_path = pamt_path + ".tmp"
    bak_pamt_cur_path = pamt_path + ".cur_tmp"

    resolved = []
    for vfs_path, data, usz, opt_flags in merged_map.values():
        entry = arc.find(vfs_path)
        if entry is None:
            raise KeyError(f"Target VFS path not found in 0.pamt: {vfs_path}")
        resolved.append((entry, data, usz, opt_flags))

    # Build 16-byte-aligned custom .paz payload
    paz_buf = bytearray()
    entry_records = []
    for entry, data, usz, opt_flags in resolved:
        while len(paz_buf) % 16 != 0:
            paz_buf.append(0)
        offset = len(paz_buf)
        paz_buf.extend(data)
        entry_records.append((entry, offset, len(data), usz, opt_flags))
    while len(paz_buf) % 16 != 0:
        paz_buf.append(0)

    arc.add_paz_entry(custom_paz_id, 0, len(paz_buf))
    state_entries = []
    for entry, offset, csz, usz, opt_flags in entry_records:
        effective_flags = entry.flags if opt_flags is None else opt_flags
        arc.patch_file_record(entry, custom_paz_id, offset, csz, usz, new_flags=effective_flags)
        state_entries.append(
            {
                "vfs_path": entry.full_path,
                "paz_id": custom_paz_id,
                "paz_offset": offset,
                "compressed_size": csz,
                "uncompressed_size": usz,
                "flags": effective_flags,
                "patched_sha256": sha256_bytes(paz_buf[offset : offset + csz]),
            }
        )

    paz_swapped = False
    pamt_swapped = False
    had_prev_paz = os.path.isfile(custom_paz_path)
    try:
        with open(tmp_paz_path, "wb") as pf:
            pf.write(paz_buf)
        with open(tmp_pamt_path, "wb") as mf:
            mf.write(arc.raw)

        # Round-trip verify the new 0.pamt before atomic swap
        check_arc = PamtArchive(group_dir, pamt_path=tmp_pamt_path)
        if check_arc.total_files != arc.total_files:
            raise RuntimeError("Round-trip 0.pamt total_files mismatch")
        paz_sizes = {info.paz_id: info.paz_size for info in check_arc.paz_list}
        if paz_sizes.get(custom_paz_id) != len(paz_buf):
            raise RuntimeError("Round-trip 0.pamt custom paz_size mismatch")
        for item in state_entries:
            ce = check_arc.find(item["vfs_path"])
            if ce is None or ce.paz_id != custom_paz_id or ce.paz_offset != item["paz_offset"]:
                raise RuntimeError(f"Round-trip 0.pamt entry mismatch for {item['vfs_path']}")

        if _fail_before_swap:
            raise IOError("Injected test failure before atomic 0.pamt swap")

        # Snapshot current files for full rollback if either replace fails
        if had_prev_paz:
            with open(custom_paz_path, "rb") as src, open(bak_paz_path, "wb") as dst:
                dst.write(src.read())
        with open(pamt_path, "rb") as src, open(bak_pamt_cur_path, "wb") as dst:
            dst.write(src.read())

        os.replace(tmp_paz_path, custom_paz_path)
        paz_swapped = True
        os.replace(tmp_pamt_path, pamt_path)
        pamt_swapped = True

        state = {
            "mode": "append_paz",
            "custom_paz_id": custom_paz_id,
            "custom_paz_size": len(paz_buf),
            "vanilla_pamt_sha256": vanilla_pamt_sha,
            "patched_pamt_sha256": sha256_file(pamt_path),
            "patched_count": len(state_entries),
            "entries": state_entries,
        }
        tmp_state = append_state_path + ".tmp"
        with open(tmp_state, "w", encoding="utf-8") as sf:
            json.dump(state, sf, indent=2)
        os.replace(tmp_state, append_state_path)

        for cleanup_p in (bak_paz_path, bak_pamt_cur_path):
            if os.path.isfile(cleanup_p):
                os.remove(cleanup_p)
        return state
    except Exception:
        if pamt_swapped and os.path.isfile(bak_pamt_cur_path):
            try:
                os.replace(bak_pamt_cur_path, pamt_path)
            except OSError:
                pass
        if paz_swapped:
            if had_prev_paz and os.path.isfile(bak_paz_path):
                try:
                    os.replace(bak_paz_path, custom_paz_path)
                except OSError:
                    pass
            elif os.path.isfile(custom_paz_path):
                try:
                    os.remove(custom_paz_path)
                except OSError:
                    pass
        for p in (tmp_paz_path, tmp_pamt_path, bak_paz_path, bak_pamt_cur_path):
            if os.path.isfile(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        if created_backup and os.path.isfile(pamt_bak_path):
            try:
                os.remove(pamt_bak_path)
            except OSError:
                pass
        raise


def uninstall_append_paz_patch(group_dir: str) -> bool:
    """Restore exact byte-for-byte vanilla 0.pamt and remove custom appended .paz.

    Returns True only when vanilla 0.pamt was actually restored; returns False if not
    installed or if a game update already replaced 0.pamt (after cleaning up stale files).
    """
    pamt_path = os.path.join(group_dir, "0.pamt")
    pamt_bak_path = os.path.join(group_dir, PAMT_BACKUP_FILENAME)
    append_state_path = os.path.join(group_dir, APPEND_STATE_FILENAME)

    if not os.path.isfile(append_state_path) and not os.path.isfile(pamt_bak_path):
        return False
    if not os.path.isfile(append_state_path) or not os.path.isfile(pamt_bak_path):
        for p in (pamt_bak_path, append_state_path):
            if os.path.isfile(p):
                os.remove(p)
        return False

    with open(append_state_path, "r", encoding="utf-8") as sf:
        state = json.load(sf)

    actual_bak_sha = sha256_file(pamt_bak_path)
    if actual_bak_sha != state["vanilla_pamt_sha256"]:
        raise RuntimeError(
            f"0.pamt backup checksum mismatch: expected {state['vanilla_pamt_sha256']}, got {actual_bak_sha}"
        )

    restored = False
    current_pamt_sha = sha256_file(pamt_path)
    if current_pamt_sha == state.get("patched_pamt_sha256"):
        with open(pamt_bak_path, "rb") as bf:
            vanilla_pamt = bf.read()
        tmp_pamt = pamt_path + ".restore_tmp"
        with open(tmp_pamt, "wb") as tf:
            tf.write(vanilla_pamt)
        os.replace(tmp_pamt, pamt_path)
        restored = True

    custom_paz_path = os.path.join(group_dir, f"{state['custom_paz_id']}.paz")
    if os.path.isfile(custom_paz_path):
        os.remove(custom_paz_path)
    os.remove(pamt_bak_path)
    os.remove(append_state_path)
    return restored
