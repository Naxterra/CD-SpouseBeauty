"""Unit tests for Nax-SpouseBeauty texture enhancement pipeline and target filtering."""

from __future__ import annotations

import os
import sys

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from enhance_textures import enhance_body_diffuse, enhance_face_diffuse, enhance_face_normal
from nax_spousebeauty import (
    is_target_female_body_diffuse,
    is_target_female_body_normal,
    is_target_female_face_diffuse,
    is_target_female_face_normal,
)


def test_target_filter_excludes_male_old_and_wrinkle_textures():
    assert is_target_female_face_diffuse("phw_00_head_0001") is True
    assert is_target_female_face_diffuse("phw_00_head_0001_witchdrouthy") is True
    assert is_target_female_face_diffuse("cd_phw_00_head_middle_0001") is True
    assert is_target_female_face_diffuse("phw_00_head_0001_n") is False
    assert is_target_female_face_diffuse("cd_phw_00_head_old_0002") is False
    assert is_target_female_face_diffuse("phw_00_head_0001_wrinkle0") is False
    assert is_target_female_face_diffuse("phm_00_head_0001") is False

    assert is_target_female_face_normal("phw_00_head_0001_n") is True
    assert is_target_female_face_normal("phw_00_head_0001_witchdrouthy_n") is True
    assert is_target_female_face_normal("phw_00_head_0001") is False
    assert is_target_female_face_normal("phm_00_head_0001_n") is False

    assert is_target_female_body_diffuse("phw_00_nude_00_0001") is True
    assert is_target_female_body_diffuse("phw_00_nude_00_0001_n") is False
    assert is_target_female_body_diffuse("phm_00_nude_00_0001") is False
    assert is_target_female_body_normal("phw_00_nude_00_4001_n") is True


def test_face_diffuse_upscales_and_reduces_red_capillary_spikes():
    # Synthetic 256x128 warm skin canvas with bright red capillary noise spikes on cheek
    img = np.full((128, 256, 3), (125, 145, 185), dtype=np.uint8)  # BGR warm skin
    rng = np.random.default_rng(7)
    # Inject harsh red capillary streaks on cheeks (x=60..90, y=55..85)
    img[55:85, 60:90, 2] = np.clip(img[55:85, 60:90, 2].astype(int) + rng.integers(30, 60, (30, 30)), 0, 255)
    img[55:85, 60:90, 1] = np.clip(img[55:85, 60:90, 1].astype(int) - 25, 0, 255)

    out = enhance_face_diffuse(img, upscale=2)
    assert out.shape == (256, 512, 3)
    assert out.dtype == np.uint8

    # Both mean excess redness and capillary noise variance in the cheek region must drop sharply
    in_rg = img[55:85, 60:90, 2].astype(float) - img[55:85, 60:90, 1].astype(float)
    out_rg = out[110:170, 120:180, 2].astype(float) - out[110:170, 120:180, 1].astype(float)
    assert np.mean(out_rg) < np.mean(in_rg) * 0.70
    assert np.std(out_rg) < np.std(in_rg) * 0.70


def test_face_normal_preserves_bc5_rg_channels_and_zero_blue():
    # Synthetic 128x256 portrait normal map with coarse bump noise
    rng = np.random.default_rng(11)
    nrm = np.zeros((256, 128, 3), dtype=np.uint8)
    nrm[:, :, 1] = np.clip(128 + rng.integers(-35, 35, (256, 128)), 0, 255)
    nrm[:, :, 2] = np.clip(128 + rng.integers(-35, 35, (256, 128)), 0, 255)

    out = enhance_face_normal(nrm, upscale=2)
    assert out.shape == (512, 256, 3)
    assert int(out[:, :, 0].max()) == 0  # B channel stays zero for BC5
    # Coarse bump variance on skin should be reduced
    assert np.std(out[:, :, 2].astype(float)) < np.std(nrm[:, :, 2].astype(float))


def test_body_diffuse_upscales_cleanly():
    img = np.full((128, 128, 3), (120, 140, 175), dtype=np.uint8)
    out = enhance_body_diffuse(img, upscale=2)
    assert out.shape == (256, 256, 3)
    assert out.dtype == np.uint8
