"""End-to-end tests for the native Windows Nax-SpouseBeauty.exe installer."""

import os
import struct
import subprocess
import sys
import tempfile

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
EXE_PATH = os.path.join(REPO_ROOT, "build", "Nax-SpouseBeauty.exe")
sys.path.insert(0, os.path.join(REPO_ROOT, "src"))

from outfit_patcher import build_outfit_delta_pack
from patcher import inspect_patch_state


def _enc_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _make_trie_strtab(strings):
    buf = bytearray()
    offsets = {}
    for s in strings:
        offsets[s] = len(buf)
        b = s.encode("utf-8")
        buf += _enc_varint(0) + _enc_varint(len(b)) + b
    return bytes(buf), offsets


def _build_synthetic_game(game_dir: str, files_spec):
    """Create a minimal valid 0009/0.pamt + .paz archive set."""
    group_dir = os.path.join(game_dir, "0009")
    os.makedirs(group_dir, exist_ok=True)

    paz_blobs = {}
    file_records = []
    folders_set = sorted({f[0] for f in files_spec})
    names_set = sorted({f[1] for f in files_spec})
    exts_set = sorted({f[2] for f in files_spec})

    dir_buf, dir_offs = _make_trie_strtab(folders_set)
    name_buf, name_offs = _make_trie_strtab(names_set)
    ext_buf = b"\x00".join(e.encode("utf-8") for e in exts_set) + b"\x00"
    ext_idx = {e: i for i, e in enumerate(exts_set)}

    by_folder = {fl: [] for fl in folders_set}
    for folder, name, ext, paz_id, flags, data in files_spec:
        buf = paz_blobs.setdefault(paz_id, bytearray())
        off = len(buf)
        buf += data
        by_folder[folder].append((name_offs[name], off, len(data), len(data), paz_id, flags, ext_idx[ext]))

    folder_recs = []
    cur_idx = 0
    for fl in folders_set:
        recs = by_folder[fl]
        folder_recs.append((0, dir_offs[fl], cur_idx, len(recs)))
        file_records.extend(recs)
        cur_idx += len(recs)

    for pid, blob in paz_blobs.items():
        with open(os.path.join(group_dir, f"{pid}.paz"), "wb") as pf:
            pf.write(blob)

    pamt = bytearray()
    pamt += struct.pack("<III", 9, len(paz_blobs), 1)
    for pid in sorted(paz_blobs):
        pamt += struct.pack("<III", pid, 0, len(paz_blobs[pid]))
    pamt += struct.pack("<I", len(dir_buf)) + dir_buf
    pamt += struct.pack("<I", len(name_buf)) + name_buf
    pamt += struct.pack("<I", len(folder_recs))
    for fh, noff, fidx, fnum in folder_recs:
        pamt += struct.pack("<IIII", fh, noff, fidx, fnum)
    pamt += struct.pack("<I", len(file_records))
    for noff, off, csz, usz, pid, flg, eidx in file_records:
        pamt += struct.pack("<IIIIHBB", noff, off, csz, usz, pid, flg, eidx)
    pamt += struct.pack("<I", len(ext_buf)) + ext_buf

    pamt_path = os.path.join(group_dir, "0.pamt")
    with open(pamt_path, "wb") as f:
        f.write(pamt)
    return bytes(pamt)


@pytest.mark.skipif(not os.path.isfile(EXE_PATH), reason="Nax-SpouseBeauty.exe not built")
def test_native_exe_install_status_and_exact_uninstall_roundtrip():
    vanilla_a = b"VANILLA_HEADER_" + bytes(range(256)) * 16
    patched_a = b"PATCHED_HEADER_" + bytes(reversed(range(256))) * 16
    vanilla_b = b"Upperbody_Chest01_DefaultSkin_" + b"X" * 512
    patched_b = b"NoShrink0_Chest01_DefaultSkin_" + b"Y" * 512

    with tempfile.TemporaryDirectory() as td:
        game_dir = os.path.join(td, "Game")
        pamt_orig = _build_synthetic_game(
            game_dir,
            [
                ("character/model", "test_a", ".pac", 1, 1, vanilla_a),
                ("character/bin__/prefab", "test_b", ".prefab", 2, 0, vanilla_b),
            ],
        )
        pack1 = os.path.join(td, "pack1.naxp")
        pack2 = os.path.join(td, "pack2.naxp")
        build_outfit_delta_pack([("character/model/test_a.pac", 1, vanilla_a, patched_a)], pack1)
        build_outfit_delta_pack([("character/bin__/prefab/test_b.prefab", 0, vanilla_b, patched_b)], pack2)

        # 1. Status before install -> not_installed
        r = subprocess.run([EXE_PATH, "--status", "--game-dir", game_dir], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout
        assert "STATUS=not_installed" in r.stdout

        # 2. Install pack1, then install pack1 + pack2 (tests backup preservation on re-install)
        r = subprocess.run([EXE_PATH, "--install", "--game-dir", game_dir, "--pack", pack1], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout
        assert "OK_INSTALLED=1" in r.stdout

        r = subprocess.run(
            [EXE_PATH, "--install", "--game-dir", game_dir, "--pack", pack1, "--pack", pack2],
            capture_output=True,
            text=True,
        )
        assert r.returncode == 0, r.stdout
        assert "OK_INSTALLED=2" in r.stdout

        # 3. Verify patched bytes, 0.pamt untouched, and Python inspect_patch_state compatibility
        assert open(os.path.join(game_dir, "0009", "0.pamt"), "rb").read() == pamt_orig
        assert open(os.path.join(game_dir, "0009", "1.paz"), "rb").read() == patched_a
        assert open(os.path.join(game_dir, "0009", "2.paz"), "rb").read() == patched_b
        py_info = inspect_patch_state(os.path.join(game_dir, "0009"), check_hashes=True)
        assert py_info["status"] == "installed" and py_info["active_count"] == 2

        r = subprocess.run([EXE_PATH, "--status", "--game-dir", game_dir], capture_output=True, text=True)
        assert r.returncode == 0 and "STATUS=installed" in r.stdout

        # 4. Uninstall restores exact vanilla bytes and removes backup files
        r = subprocess.run([EXE_PATH, "--uninstall", "--game-dir", game_dir], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout
        assert "OK_UNINSTALLED=1" in r.stdout
        assert open(os.path.join(game_dir, "0009", "1.paz"), "rb").read() == vanilla_a
        assert open(os.path.join(game_dir, "0009", "2.paz"), "rb").read() == vanilla_b
        assert open(os.path.join(game_dir, "0009", "0.pamt"), "rb").read() == pamt_orig
        assert not os.path.exists(os.path.join(game_dir, "0009", "nax_beauty_state.json"))
        assert not os.path.exists(os.path.join(game_dir, "0009", "nax_beauty_backup.bin"))


@pytest.mark.skipif(not os.path.isfile(EXE_PATH), reason="Nax-SpouseBeauty.exe not built")
def test_native_exe_rejects_wrong_vanilla_hash_leaves_paz_untouched():
    vanilla = b"VANILLA_BYTES_" + b"A" * 256
    corrupt = b"MODIFIED_FILE_" + b"C" * 256
    patched = b"PATCHED_BYTES_" + b"B" * 256

    with tempfile.TemporaryDirectory() as td:
        game_dir = os.path.join(td, "Game")
        _build_synthetic_game(game_dir, [("character/texture", "t", ".dds", 1, 1, corrupt)])
        pack = os.path.join(td, "pack.naxp")
        build_outfit_delta_pack([("character/texture/t.dds", 1, vanilla, patched)], pack)

        r = subprocess.run([EXE_PATH, "--install", "--game-dir", game_dir, "--pack", pack], capture_output=True, text=True)
        assert r.returncode != 0
        assert "SHA-256 mismatch" in r.stdout
        assert open(os.path.join(game_dir, "0009", "1.paz"), "rb").read() == corrupt


@pytest.mark.skipif(not os.path.isfile(EXE_PATH), reason="Nax-SpouseBeauty.exe not built")
def test_native_exe_skip_conflicts_installs_clean_files_and_skips_modified():
    vanilla_ok = b"VANILLA_OK_" + b"V" * 256
    patched_ok = b"PATCHED_OK_" + b"P" * 256
    vanilla_other = b"VANILLA_OTHER_" + b"O" * 256
    other_mod = b"OTHER_MOD_FILE" + b"M" * 256
    patched_other = b"PATCHED_OTHER_" + b"X" * 256

    with tempfile.TemporaryDirectory() as td:
        game_dir = os.path.join(td, "Game")
        _build_synthetic_game(
            game_dir,
            [
                ("character/texture", "clean", ".dds", 1, 1, vanilla_ok),
                ("character/texture", "conflict", ".dds", 2, 1, other_mod),
            ],
        )
        pack = os.path.join(td, "pack.naxp")
        build_outfit_delta_pack(
            [
                ("character/texture/clean.dds", 1, vanilla_ok, patched_ok),
                ("character/texture/conflict.dds", 1, vanilla_other, patched_other),
            ],
            pack,
        )

        r = subprocess.run(
            [EXE_PATH, "--install", "--skip-conflicts", "--game-dir", game_dir, "--pack", pack],
            capture_output=True,
            text=True,
        )
        assert r.returncode == 0, r.stdout
        assert "OK_INSTALLED=1 SKIPPED=1" in r.stdout
        assert open(os.path.join(game_dir, "0009", "1.paz"), "rb").read() == patched_ok
        assert open(os.path.join(game_dir, "0009", "2.paz"), "rb").read() == other_mod

        r = subprocess.run([EXE_PATH, "--uninstall", "--game-dir", game_dir], capture_output=True, text=True)
        assert r.returncode == 0 and "OK_UNINSTALLED=1" in r.stdout
        assert open(os.path.join(game_dir, "0009", "1.paz"), "rb").read() == vanilla_ok
        assert open(os.path.join(game_dir, "0009", "2.paz"), "rb").read() == other_mod


@pytest.mark.skipif(
    not (os.path.isfile(EXE_PATH) and os.path.isfile(r"E:\Steam\steamapps\common\Crimson Desert\0009\0.pamt")),
    reason="Real game or executable not present",
)
def test_native_exe_reads_real_crimson_desert_pamt_readonly():
    r = subprocess.run(
        [EXE_PATH, "--status", "--game-dir", r"E:\Steam\steamapps\common\Crimson Desert"],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, r.stdout
    assert "STATUS=installed" in r.stdout
