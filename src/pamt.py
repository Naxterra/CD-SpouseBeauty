"""Pearl Abyss 0.pamt / .paz archive reader and writer for Crimson Desert.

Derived directly from the local Crimson Desert installation archives.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


@dataclass
class PazInfo:
    paz_id: int
    paz_hash: int
    paz_size: int


@dataclass
class FolderEntry:
    folder_hash: int
    name_offset: int
    first_file: int
    file_count: int
    path: str


@dataclass
class FileEntry:
    index: int
    folder: str
    name: str
    ext: str
    name_offset: int
    paz_offset: int
    compressed_size: int
    uncompressed_size: int
    paz_id: int
    flags: int
    ext_offset: int

    @property
    def full_path(self) -> str:
        if self.folder:
            return f"{self.folder}/{self.name}{self.ext}"
        return f"{self.name}{self.ext}"


def read_varint(buf: bytes, pos: int) -> Tuple[int, int]:
    val = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            break
        shift += 7
    return val, pos


def parse_trie_strtab(buf: bytes) -> Dict[int, str]:
    out: Dict[int, str] = {}
    pos = 0
    n = len(buf)
    while pos < n:
        off = pos
        back, pos = read_varint(buf, pos)
        slen, pos = read_varint(buf, pos)
        s = buf[pos : pos + slen].decode("utf-8", "replace")
        pos += slen
        if back == 0:
            out[off] = s
        else:
            out[off] = out.get(off - back, "") + s
    return out


class PamtArchive:
    """In-memory representation of a single <group>/0.pamt manifest."""

    def __init__(self, group_dir: str, pamt_path: Optional[str] = None) -> None:
        self.group_dir = group_dir
        self.pamt_path = pamt_path if pamt_path is not None else os.path.join(group_dir, "0.pamt")
        with open(self.pamt_path, "rb") as f:
            self.raw = bytearray(f.read())

        pos = 0
        self.group_hash, paz_cnt, self.version = struct.unpack_from("<III", self.raw, pos)
        pos += 12

        self.paz_table_offset = pos
        self.paz_list: List[PazInfo] = []
        for _ in range(paz_cnt):
            pid, phash, psize = struct.unpack_from("<III", self.raw, pos)
            pos += 12
            self.paz_list.append(PazInfo(pid, phash, psize))

        fdir_sz, = struct.unpack_from("<I", self.raw, pos)
        pos += 4
        self.dir_table_offset = pos
        self.dirs = parse_trie_strtab(bytes(self.raw[pos : pos + fdir_sz]))
        pos += fdir_sz

        fname_sz, = struct.unpack_from("<I", self.raw, pos)
        pos += 4
        self.name_table_offset = pos
        self.names = parse_trie_strtab(bytes(self.raw[pos : pos + fname_sz]))
        pos += fname_sz

        fcnt, = struct.unpack_from("<I", self.raw, pos)
        pos += 4
        self.folder_table_offset = pos
        self.folders: List[FolderEntry] = []
        for _ in range(fcnt):
            fh, noff, fidx, fnum = struct.unpack_from("<IIII", self.raw, pos)
            pos += 16
            self.folders.append(FolderEntry(fh, noff, fidx, fnum, self.dirs.get(noff, "")))

        total_files, = struct.unpack_from("<I", self.raw, pos)
        pos += 4
        self.file_table_offset = pos
        self.total_files = total_files

        ext_base = pos + total_files * 20
        ext_sz, = struct.unpack_from("<I", self.raw, ext_base)
        self.ext_buf = bytes(self.raw[ext_base + 4 : ext_base + 4 + ext_sz])
        # Extensions are stored as a null-separated list; ext_offset is a 0-based index into it.
        self.ext_list: List[str] = [
            part.decode("utf-8", "replace") for part in self.ext_buf.split(b"\x00")
        ]

        self._files: Optional[List[FileEntry]] = None
        self._by_path: Optional[Dict[str, FileEntry]] = None

    def get_ext(self, ext_index: int) -> str:
        if 0 <= ext_index < len(self.ext_list):
            return self.ext_list[ext_index]
        return ""

    def _ensure_files(self) -> None:
        if self._files is not None:
            return
        files: List[FileEntry] = [None] * self.total_files  # type: ignore[list-item]
        by_path: Dict[str, FileEntry] = {}
        raw = self.raw
        base = self.file_table_offset
        names = self.names

        for folder in self.folders:
            fpath = folder.path
            for idx in range(folder.first_file, folder.first_file + folder.file_count):
                noff, off, csz, usz, pid, flg, eoff = struct.unpack_from("<IIIIHBB", raw, base + idx * 20)
                nm = names.get(noff, "")
                ext = self.get_ext(eoff)
                entry = FileEntry(
                    index=idx,
                    folder=fpath,
                    name=nm,
                    ext=ext,
                    name_offset=noff,
                    paz_offset=off,
                    compressed_size=csz,
                    uncompressed_size=usz,
                    paz_id=pid,
                    flags=flg,
                    ext_offset=eoff,
                )
                files[idx] = entry
                by_path[entry.full_path.lower()] = entry

        self._files = files
        self._by_path = by_path

    @property
    def files(self) -> List[FileEntry]:
        self._ensure_files()
        return self._files  # type: ignore[return-value]

    def find(self, full_path: str) -> Optional[FileEntry]:
        self._ensure_files()
        return self._by_path.get(full_path.lower())  # type: ignore[union-attr]

    def list_folder(self, folder_path: str) -> List[FileEntry]:
        self._ensure_files()
        target = folder_path.lower()
        return [f for f in self.files if f is not None and f.folder.lower() == target]

    def read_raw_entry(self, entry: FileEntry) -> bytes:
        paz_path = os.path.join(self.group_dir, f"{entry.paz_id}.paz")
        with open(paz_path, "rb") as f:
            f.seek(entry.paz_offset)
            return f.read(entry.compressed_size)

    def read_uncompressed_dds(self, entry: FileEntry) -> bytes:
        """Read an uncompressed DDS entry (csz == usz and starts with 'DDS ')."""
        data = self.read_raw_entry(entry)
        if entry.compressed_size != entry.uncompressed_size:
            raise ValueError(
                f"Entry {entry.full_path} is compressed (csz={entry.compressed_size} != usz={entry.uncompressed_size}, flags={hex(entry.flags)})"
            )
        if not data.startswith(b"DDS "):
            raise ValueError(f"Entry {entry.full_path} does not start with DDS magic: {data[:8]!r}")
        return data

    def patch_file_record(
        self,
        entry: FileEntry,
        new_paz_id: int,
        new_paz_offset: int,
        new_csz: int,
        new_usz: int,
        new_flags: Optional[int] = None,
    ) -> None:
        """Update a single 20-byte file record in self.raw."""
        flg = entry.flags if new_flags is None else new_flags
        rec_off = self.file_table_offset + entry.index * 20
        struct.pack_into(
            "<IIIIHBB",
            self.raw,
            rec_off,
            entry.name_offset,
            new_paz_offset,
            new_csz,
            new_usz,
            new_paz_id,
            flg,
            entry.ext_offset,
        )
        entry.paz_id = new_paz_id
        entry.paz_offset = new_paz_offset
        entry.compressed_size = new_csz
        entry.uncompressed_size = new_usz
        entry.flags = flg

    def update_paz_size(self, paz_id: int, new_size: int, new_hash: Optional[int] = None) -> None:
        """Update paz_size (and optionally paz_hash) in the paz table."""
        for i, info in enumerate(self.paz_list):
            if info.paz_id == paz_id:
                ph = info.paz_hash if new_hash is None else new_hash
                struct.pack_into("<III", self.raw, self.paz_table_offset + i * 12, paz_id, ph, new_size)
                info.paz_size = new_size
                info.paz_hash = ph
                return
        raise KeyError(f"paz_id {paz_id} not found in {self.pamt_path}")

    def add_paz_entry(self, paz_id: int, paz_hash: int, paz_size: int) -> None:
        """Append a new 12-byte PazInfo record to the paz table and shift subsequent offsets."""
        for info in self.paz_list:
            if info.paz_id == paz_id:
                self.update_paz_size(paz_id, paz_size, paz_hash)
                return
        insert_pos = self.paz_table_offset + len(self.paz_list) * 12
        entry_bytes = struct.pack("<III", paz_id, paz_hash, paz_size)
        self.raw[insert_pos:insert_pos] = entry_bytes
        self.paz_list.append(PazInfo(paz_id, paz_hash, paz_size))
        struct.pack_into("<I", self.raw, 4, len(self.paz_list))
        self.dir_table_offset += 12
        self.name_table_offset += 12
        self.folder_table_offset += 12
        self.file_table_offset += 12
