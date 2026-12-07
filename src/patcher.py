"""Non-destructive standalone .paz / 0.pamt patcher and uninstaller for Nax-SpouseBeauty.

Design:
- Never modifies any vanilla .paz archive file (0.paz .. 48.paz stay 100% untouched).
- Packs all mod replacement files into a single new 16-byte-aligned <mod_paz_id>.paz file.
- Backs up the pristine vanilla 0.pamt once to 0.pamt.nax_beauty_bak (with SHA-256 manifest).
- Rewrites 0.pamt atomically via a temporary file, adding the new PazInfo entry and
  repointing only the targeted file records to <mod_paz_id>.paz.
- Automatically rolls back to exact vanilla bytes if any step fails midway.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import zlib
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from pamt import PamtArchive, PazInfo

BACKUP_SUFFIX = ".nax_beauty_bak"
STATE_FILENAME = "nax_beauty_state.json"
ALIGN_BYTES = 16


@dataclass
class ReplacementSpec:
    vfs_path: str
    data: bytes
    flags: int  # 0x01 for uncompressed DDS, 0x00 for raw binary (.paccd)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def align_up(value: int, alignment: int = ALIGN_BYTES) -> int:
    rem = value % alignment
    return value if rem == 0 else value + (alignment - rem)


def build_patched_pamt_bytes(
    vanilla_pamt_bytes: bytes,
    new_paz_id: int,
    new_paz_size: int,
    new_paz_hash: int,
    record_updates: Dict[int, Tuple[int, int, int, int, int]],
) -> bytes:
    """Return a new 0.pamt byte buffer with one added PazInfo and updated file records.

    record_updates maps file_index -> (paz_id, paz_offset, csz, usz, flags).
    """
    pos = 0
    group_hash, paz_cnt, version = struct.unpack_from("<III", vanilla_pamt_bytes, pos)
    pos += 12

    paz_table_start = pos
    paz_table_end = pos + paz_cnt * 12

    # Check if new_paz_id already exists
    for i in range(paz_cnt):
        pid, _, _ = struct.unpack_from("<III", vanilla_pamt_bytes, paz_table_start + i * 12)
        if pid == new_paz_id:
            raise ValueError(f"paz_id {new_paz_id} already exists in vanilla 0.pamt")

    # Locate file_table_offset inside the tail section (everything after paz_table_end)
    tpos = paz_table_end
    fdir_sz, = struct.unpack_from("<I", vanilla_pamt_bytes, tpos)
    tpos += 4 + fdir_sz
    fname_sz, = struct.unpack_from("<I", vanilla_pamt_bytes, tpos)
    tpos += 4 + fname_sz
    fcnt, = struct.unpack_from("<I", vanilla_pamt_bytes, tpos)
    tpos += 4 + fcnt * 16
    total_files, = struct.unpack_from("<I", vanilla_pamt_bytes, tpos)
    tpos += 4
    tail_file_table_rel = tpos - paz_table_end

    # Copy tail and apply file record updates
    tail = bytearray(vanilla_pamt_bytes[paz_table_end:])
    for file_idx, (pid, poff, csz, usz, flg) in record_updates.items():
        if not (0 <= file_idx < total_files):
            raise IndexError(f"file_index {file_idx} out of range [0, {total_files})")
        rec_off = tail_file_table_rel + file_idx * 20
        name_off, _, _, _, _, _, ext_idx = struct.unpack_from("<IIIIHBB", tail, rec_off)
        struct.pack_into(
            "<IIIIHBB",
            tail,
            rec_off,
            name_off,
            poff,
            csz,
            usz,
            pid,
            flg,
            ext_idx,
        )

    out = bytearray()
    out += struct.pack("<III", group_hash, paz_cnt + 1, version)
    out += vanilla_pamt_bytes[paz_table_start:paz_table_end]
    out += struct.pack("<III", new_paz_id, new_paz_hash & 0xFFFFFFFF, new_paz_size)
    out += tail
    return bytes(out)


def apply_patch(
    group_dir: str,
    replacements: List[ReplacementSpec],
    mod_paz_id: Optional[int] = None,
    _fail_after_paz_write: bool = False,
) -> Dict[str, object]:
    """Safely apply replacements to <group_dir> using a new <mod_paz_id>.paz.

    Always reads from the pristine vanilla 0.pamt (creating 0.pamt.nax_beauty_bak on first run).
    On any failure, rolls back 0.pamt and removes any partial mod .paz file.
    """
    if not replacements:
        raise ValueError("No replacements provided")

    pamt_path = os.path.join(group_dir, "0.pamt")
    bak_path = pamt_path + BACKUP_SUFFIX
    state_path = os.path.join(group_dir, STATE_FILENAME)

    if not os.path.isfile(pamt_path):
        raise FileNotFoundError(f"0.pamt not found in {group_dir}")

    # Preserve pristine vanilla backup on first install
    created_backup = False
    if not os.path.isfile(bak_path):
        shutil.copy2(pamt_path, bak_path)
        created_backup = True

    vanilla_sha = sha256_file(bak_path)
    with open(bak_path, "rb") as f:
        vanilla_bytes = f.read()

    # Parse pristine vanilla 0.pamt via a temp reference or direct parse
    # Temporarily read from bak_path by loading PamtArchive on a tiny wrapper
    arc = _load_pamt_from_file(group_dir, bak_path)

    existing_ids = {p.paz_id for p in arc.paz_list}
    if mod_paz_id is None:
        mod_paz_id = max(existing_ids) + 1
    if mod_paz_id in existing_ids:
        raise ValueError(f"Requested mod_paz_id {mod_paz_id} collides with vanilla paz")

    # Validate all target VFS paths exist before writing anything
    resolved: List[Tuple[int, ReplacementSpec]] = []
    seen_indices = set()
    for spec in replacements:
        entry = arc.find(spec.vfs_path)
        if entry is None:
            raise KeyError(f"Target VFS path not found in 0.pamt: {spec.vfs_path}")
        if entry.index in seen_indices:
            raise ValueError(f"Duplicate replacement for VFS path: {spec.vfs_path}")
        seen_indices.add(entry.index)
        resolved.append((entry.index, spec))

    # Clean up any previous mod paz if state exists with a different paz_id
    prev_paz_path = None
    if os.path.isfile(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                prev_state = json.load(f)
            prev_id = prev_state.get("mod_paz_id")
            if isinstance(prev_id, int) and prev_id != mod_paz_id:
                prev_paz_path = os.path.join(group_dir, f"{prev_id}.paz")
        except Exception:
            pass

    paz_path = os.path.join(group_dir, f"{mod_paz_id}.paz")
    paz_tmp = paz_path + ".tmp"
    pamt_tmp = pamt_path + ".tmp"

    try:
        # 1. Write 16-byte-aligned mod .paz file
        record_updates: Dict[int, Tuple[int, int, int, int, int]] = {}
        crc = 0
        offset = 0
        with open(paz_tmp, "wb") as pf:
            for file_idx, spec in resolved:
                data = spec.data
                sz = len(data)
                padded_sz = align_up(sz, ALIGN_BYTES)
                pad_len = padded_sz - sz
                pf.write(data)
                crc = zlib.crc32(data, crc)
                if pad_len:
                    zeros = b"\x00" * pad_len
                    pf.write(zeros)
                    crc = zlib.crc32(zeros, crc)
                record_updates[file_idx] = (mod_paz_id, offset, sz, sz, spec.flags)
                offset += padded_sz

        if _fail_after_paz_write:
            raise IOError("Injected test failure after writing mod .paz")

        # 2. Build patched 0.pamt bytes and write atomically
        patched_pamt = build_patched_pamt_bytes(
            vanilla_bytes,
            new_paz_id=mod_paz_id,
            new_paz_size=offset,
            new_paz_hash=crc & 0xFFFFFFFF,
            record_updates=record_updates,
        )
        with open(pamt_tmp, "wb") as mf:
            mf.write(patched_pamt)

        # Verify patched 0.pamt parses cleanly before swapping live files
        verify_arc = _load_pamt_from_file(group_dir, pamt_tmp)
        if len(verify_arc.paz_list) != len(arc.paz_list) + 1:
            raise RuntimeError("Verification failed: paz_list length mismatch")
        if verify_arc.total_files != arc.total_files:
            raise RuntimeError("Verification failed: total_files mismatch")

        # 3. Atomic swap into place
        os.replace(paz_tmp, paz_path)
        os.replace(pamt_tmp, pamt_path)

        if prev_paz_path and os.path.isfile(prev_paz_path):
            os.remove(prev_paz_path)

        state = {
            "mod_paz_id": mod_paz_id,
            "mod_paz_size": offset,
            "vanilla_pamt_sha256": vanilla_sha,
            "patched_files": [spec.vfs_path for _, spec in resolved],
        }
        with open(state_path, "w", encoding="utf-8") as sf:
            json.dump(state, sf, indent=2)

        return state
    except Exception:
        # Roll back cleanly
        for tmp in (paz_tmp, pamt_tmp):
            if os.path.isfile(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        if created_backup and os.path.isfile(bak_path):
            shutil.copy2(bak_path, pamt_path)
        raise


def uninstall_patch(group_dir: str) -> bool:
    """Restore exact byte-for-byte vanilla 0.pamt and delete the mod .paz file."""
    pamt_path = os.path.join(group_dir, "0.pamt")
    bak_path = pamt_path + BACKUP_SUFFIX
    state_path = os.path.join(group_dir, STATE_FILENAME)

    if not os.path.isfile(bak_path):
        return False

    expected_sha = None
    mod_paz_id = None
    if os.path.isfile(state_path):
        with open(state_path, "r", encoding="utf-8") as f:
            state = json.load(f)
        expected_sha = state.get("vanilla_pamt_sha256")
        mod_paz_id = state.get("mod_paz_id")

    bak_sha = sha256_file(bak_path)
    if expected_sha and bak_sha != expected_sha:
        raise RuntimeError(
            f"Backup integrity check failed: expected {expected_sha}, got {bak_sha}"
        )

    # Restore vanilla 0.pamt atomically
    tmp_restore = pamt_path + ".restore_tmp"
    shutil.copy2(bak_path, tmp_restore)
    os.replace(tmp_restore, pamt_path)

    if isinstance(mod_paz_id, int):
        paz_path = os.path.join(group_dir, f"{mod_paz_id}.paz")
        if os.path.isfile(paz_path):
            os.remove(paz_path)

    if os.path.isfile(state_path):
        os.remove(state_path)
    os.remove(bak_path)
    return True


def _load_pamt_from_file(group_dir: str, pamt_file: str) -> PamtArchive:
    """Load PamtArchive reading manifest bytes from an explicit file path."""
    arc = PamtArchive.__new__(PamtArchive)
    arc.group_dir = group_dir
    arc.pamt_path = pamt_file
    with open(pamt_file, "rb") as f:
        arc.raw = bytearray(f.read())

    pos = 0
    arc.group_hash, paz_cnt, arc.version = struct.unpack_from("<III", arc.raw, pos)
    pos += 12

    arc.paz_table_offset = pos
    arc.paz_list = []
    for _ in range(paz_cnt):
        pid, phash, psize = struct.unpack_from("<III", arc.raw, pos)
        pos += 12
        arc.paz_list.append(PazInfo(pid, phash, psize))

    from pamt import parse_trie_strtab

    fdir_sz, = struct.unpack_from("<I", arc.raw, pos)
    pos += 4
    arc.dir_table_offset = pos
    arc.dirs = parse_trie_strtab(bytes(arc.raw[pos : pos + fdir_sz]))
    pos += fdir_sz

    fname_sz, = struct.unpack_from("<I", arc.raw, pos)
    pos += 4
    arc.name_table_offset = pos
    arc.names = parse_trie_strtab(bytes(arc.raw[pos : pos + fname_sz]))
    pos += fname_sz

    fcnt, = struct.unpack_from("<I", arc.raw, pos)
    pos += 4
    arc.folder_table_offset = pos
    from pamt import FolderEntry

    arc.folders = []
    for _ in range(fcnt):
        fh, noff, fidx, fnum = struct.unpack_from("<IIII", arc.raw, pos)
        pos += 16
        arc.folders.append(FolderEntry(fh, noff, fidx, fnum, arc.dirs.get(noff, "")))

    total_files, = struct.unpack_from("<I", arc.raw, pos)
    pos += 4
    arc.file_table_offset = pos
    arc.total_files = total_files

    ext_base = pos + total_files * 20
    ext_sz, = struct.unpack_from("<I", arc.raw, ext_base)
    arc.ext_buf = bytes(arc.raw[ext_base + 4 : ext_base + 4 + ext_sz])
    arc.ext_list = [part.decode("utf-8", "replace") for part in arc.ext_buf.split(b"\x00")]
    arc._files = None
    arc._by_path = None
    return arc
