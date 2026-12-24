"""Exact-size XOR-delta outfit pack builder and applier for Nax-SpouseBeauty.

Format (NAXOBP01):
  - 8-byte magic: b"NAXOBP01"
  - uint32 entry_count
  - For each entry:
      - uint16 path_len + utf-8 vfs_path
      - uint32 flags
      - uint32 raw_size
      - 32-byte vanilla_sha256
      - 32-byte patched_sha256
      - uint32 zdelta_len + zlib-compressed XOR delta (vanilla ^ patched)

Zero raw game asset bytes are stored or redistributed: applying an entry requires the user's
exact vanilla game bytes from 0009/*.paz (verified by SHA-256) and produces an exact-size
in-place replacement verified by patched_sha256.
"""

from __future__ import annotations

import hashlib
import os
import struct
import zlib
from dataclasses import dataclass
from typing import Callable, List, Sequence

from patcher import ReplacementSpec

PACK_MAGIC = b"NAXOBP01"


@dataclass(frozen=True)
class OutfitDeltaEntry:
    vfs_path: str
    flags: int
    raw_size: int
    vanilla_sha256: bytes
    patched_sha256: bytes
    zdelta: bytes


def _xor_bytes(a: bytes, b: bytes) -> bytes:
    if len(a) != len(b):
        raise ValueError(f"XOR length mismatch: {len(a)} != {len(b)}")
    # Fast C-level int XOR for exact-size buffers
    n = len(a)
    if n == 0:
        return b""
    return (int.from_bytes(a, "little") ^ int.from_bytes(b, "little")).to_bytes(n, "little")


def build_outfit_delta_pack(
    entries: Sequence[tuple[str, int, bytes, bytes]],
    out_path: str,
) -> int:
    """Build a NAXOBP01 XOR-delta pack from (vfs_path, flags, vanilla_bytes, patched_bytes)."""
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    parts: List[bytes] = [PACK_MAGIC, struct.pack("<I", len(entries))]
    for vfs_path, flags, vanilla_bytes, patched_bytes in entries:
        if len(vanilla_bytes) != len(patched_bytes):
            raise ValueError(
                f"Size mismatch for {vfs_path}: vanilla={len(vanilla_bytes)} patched={len(patched_bytes)}"
            )
        p_enc = vfs_path.encode("utf-8")
        v_sha = hashlib.sha256(vanilla_bytes).digest()
        p_sha = hashlib.sha256(patched_bytes).digest()
        delta = _xor_bytes(vanilla_bytes, patched_bytes)
        zdelta = zlib.compress(delta, level=9)
        parts.append(struct.pack("<H", len(p_enc)))
        parts.append(p_enc)
        parts.append(struct.pack("<II", flags, len(vanilla_bytes)))
        parts.append(v_sha)
        parts.append(p_sha)
        parts.append(struct.pack("<I", len(zdelta)))
        parts.append(zdelta)
    blob = b"".join(parts)
    with open(out_path, "wb") as f:
        f.write(blob)
    return len(blob)


def load_outfit_delta_pack(pack_path: str) -> List[OutfitDeltaEntry]:
    """Parse a NAXOBP01 XOR-delta pack file."""
    with open(pack_path, "rb") as f:
        data = f.read()
    if len(data) < 12 or data[:8] != PACK_MAGIC:
        raise ValueError(f"Invalid outfit delta pack header in {pack_path}")
    (count,) = struct.unpack_from("<I", data, 8)
    off = 12
    out: List[OutfitDeltaEntry] = []
    for _ in range(count):
        (plen,) = struct.unpack_from("<H", data, off)
        off += 2
        vfs_path = data[off : off + plen].decode("utf-8")
        off += plen
        flags, raw_size = struct.unpack_from("<II", data, off)
        off += 8
        v_sha = data[off : off + 32]
        off += 32
        p_sha = data[off : off + 32]
        off += 32
        (zlen,) = struct.unpack_from("<I", data, off)
        off += 4
        zdelta = data[off : off + zlen]
        off += zlen
        out.append(OutfitDeltaEntry(vfs_path, flags, raw_size, v_sha, p_sha, zdelta))
    if off != len(data):
        raise ValueError(f"Trailing bytes in outfit delta pack {pack_path}: {len(data) - off}")
    return out


def apply_outfit_delta_entry(entry: OutfitDeltaEntry, vanilla_bytes: bytes) -> bytes:
    """Apply one verified XOR-delta entry against vanilla_bytes, returning exact patched bytes."""
    if len(vanilla_bytes) != entry.raw_size:
        raise ValueError(
            f"Vanilla size mismatch for {entry.vfs_path}: got {len(vanilla_bytes)}, expected {entry.raw_size}"
        )
    if hashlib.sha256(vanilla_bytes).digest() != entry.vanilla_sha256:
        raise ValueError(
            f"Vanilla SHA-256 mismatch for {entry.vfs_path} (game file may have been updated or modified)"
        )
    delta = zlib.decompress(entry.zdelta)
    if len(delta) != entry.raw_size:
        raise ValueError(f"Decompressed delta length mismatch for {entry.vfs_path}")
    patched = _xor_bytes(vanilla_bytes, delta)
    if hashlib.sha256(patched).digest() != entry.patched_sha256:
        raise ValueError(f"Patched SHA-256 verification failed for {entry.vfs_path}")
    return patched


def build_outfit_replacements(
    pack_path: str,
    read_vanilla_fn: Callable[[str], bytes],
) -> List[ReplacementSpec]:
    """Load an outfit delta pack and produce exact-size ReplacementSpec objects."""
    entries = load_outfit_delta_pack(pack_path)
    specs: List[ReplacementSpec] = []
    for ent in entries:
        vanilla_bytes = read_vanilla_fn(ent.vfs_path)
        patched_bytes = apply_outfit_delta_entry(ent, vanilla_bytes)
        specs.append(
            ReplacementSpec(
                vfs_path=ent.vfs_path,
                data=patched_bytes,
                flags=ent.flags,
                allow_compressed=True,
            )
        )
    return specs
