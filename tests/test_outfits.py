"""Unit tests for the NAXOBP01 XOR-delta outfit pack builder and applier."""

import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from outfit_patcher import (
    apply_outfit_delta_entry,
    build_outfit_delta_pack,
    build_outfit_replacements,
    load_outfit_delta_pack,
)


def test_outfit_delta_pack_roundtrip_restores_exact_patched_bytes():
    vanilla_a = b"VANILLA_PAC_HEADER_" + bytes(range(256)) * 4
    patched_a = b"PATCHED_PAC_HEADER_" + bytes(reversed(range(256))) * 4
    vanilla_b = b"Upperbody_Lowerbody_Chest01"
    patched_b = b"NoShrink0_NoShrink0_Chest01"

    with tempfile.TemporaryDirectory() as td:
        pack_p = os.path.join(td, "outfits_pack.naxp")
        sz = build_outfit_delta_pack(
            [
                ("character/model/test_a.pac", 1, vanilla_a, patched_a),
                ("character/bin__/prefab/test_b.prefab", 0, vanilla_b, patched_b),
            ],
            pack_p,
        )
        assert sz > 0
        vmap = {
            "character/model/test_a.pac": vanilla_a,
            "character/bin__/prefab/test_b.prefab": vanilla_b,
        }
        specs = build_outfit_replacements(pack_p, lambda vp: vmap[vp])
        assert len(specs) == 2
        assert specs[0].data == patched_a and specs[0].flags == 1 and specs[0].allow_compressed
        assert specs[1].data == patched_b and specs[1].flags == 0


def test_outfit_delta_rejects_wrong_vanilla_hash_and_size():
    vanilla = b"A" * 128
    patched = b"B" * 128
    with tempfile.TemporaryDirectory() as td:
        pack_p = os.path.join(td, "test.naxp")
        build_outfit_delta_pack([("character/test.dds", 0, vanilla, patched)], pack_p)
        ent = load_outfit_delta_pack(pack_p)[0]

        with pytest.raises(ValueError, match="SHA-256 mismatch"):
            apply_outfit_delta_entry(ent, b"C" * 128)

        with pytest.raises(ValueError, match="size mismatch"):
            apply_outfit_delta_entry(ent, b"A" * 64)
