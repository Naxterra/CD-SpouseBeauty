"""Unit tests for Nax-SpouseBeauty texture enhancement pipeline and target filtering."""

from __future__ import annotations

import os
import sys

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from enhance_textures import (
    enhance_body_diffuse,
    enhance_body_normal,
    enhance_body_specular,
    enhance_face_diffuse,
    enhance_face_normal,
    enhance_head_specular,
)
from nax_spousebeauty import (
    is_target_female_body_diffuse,
    is_target_female_body_normal,
    is_target_female_body_specular,
    is_target_female_face_diffuse,
    is_target_female_face_normal,
    is_target_female_head_specular,
)


def test_target_filter_excludes_male_old_wrinkle_child_and_girl_textures():
    assert is_target_female_face_diffuse("phw_00_head_0001") is True
    assert is_target_female_face_diffuse("phw_00_head_0001_witchdrouthy") is True
    assert is_target_female_face_diffuse("cd_phw_00_head_middle_0001") is True
    assert is_target_female_face_diffuse("phw_00_head_0001_n") is False
    assert is_target_female_face_diffuse("cd_phw_00_head_old_0002") is False
    assert is_target_female_face_diffuse("phw_00_head_0001_wrinkle0") is False
    assert is_target_female_face_diffuse("phw_00_head_child_0001") is False
    assert is_target_female_face_diffuse("phw_00_head_base_child_0003") is False
    assert is_target_female_face_diffuse("phw_00_head_girl_0002") is False
    assert is_target_female_face_diffuse("phw_00_head_base_girl_0005") is False
    assert is_target_female_face_diffuse("phm_00_head_0001") is False

    assert is_target_female_face_normal("phw_00_head_0001_n") is True
    assert is_target_female_face_normal("phw_00_head_0001_witchdrouthy_n") is True
    assert is_target_female_face_normal("phw_00_head_0001") is False
    assert is_target_female_face_normal("phw_00_head_child_0001_n") is False
    assert is_target_female_face_normal("cd_phw_00_head_girl_0001_n") is False
    assert is_target_female_face_normal("phw_00_head_base_girl_0005_n") is False
    assert is_target_female_face_normal("phm_00_head_0001_n") is False

    assert is_target_female_body_diffuse("phw_00_nude_00_0001") is True
    assert is_target_female_body_diffuse("phw_00_nude_00_0001_n") is False
    assert is_target_female_body_diffuse("phm_00_nude_00_0001") is False
    assert is_target_female_body_normal("phw_00_nude_00_4001_n") is True

    # Exact 3 RAW specular targets
    assert is_target_female_head_specular("cd_phw_00_head_0001_sp") is True
    assert is_target_female_head_specular("phw_00_head_0001_sp") is True
    assert is_target_female_head_specular("phw_00_head_00_0001_01_sp") is False
    assert is_target_female_head_specular("phw_00_eyecovermaterial_0001_sp") is False
    assert is_target_female_head_specular("phw_00_head_0001_makeup_lip01_sp") is False

    assert is_target_female_body_specular("phw_00_nude_00_0001_sp") is True
    assert is_target_female_body_specular("phw_00_nude_00_0001_hand_sp") is False
    assert is_target_female_body_specular("phm_00_nude_00_0001_sp") is False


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

    # Measure inside the cheek capillary patch core (away from the synthetic box boundary)
    in_rg = img[60:80, 65:85, 2].astype(float) - img[60:80, 65:85, 1].astype(float)
    out_rg = out[120:160, 130:170, 2].astype(float) - out[120:160, 130:170, 1].astype(float)
    assert np.mean(out_rg) < np.mean(in_rg) * 0.90
    assert np.std(out_rg) < np.std(in_rg) * 0.65


def test_face_diffuse_evens_midscale_blotches_protects_freckles_and_compensates_warmth():
    import cv2

    # 256x512 canvas with rosy warm skin (a* > 144 so excess_red > 0)
    h, w = 256, 512
    img = np.full((h, w, 3), (125, 138, 198), dtype=np.uint8)  # rosy warm skin in BGR

    # Add a mid-scale (~10px radius) dark greyish-brown blotch on left cheek (u=0.28, v=0.55)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    blotch = np.exp(-0.5 * (((xx - w * 0.28) / 8.0) ** 2 + ((yy - h * 0.55) / 8.0) ** 2))
    lab_in = cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab_in[:, :, 0] = np.clip(lab_in[:, :, 0] - blotch * 14.0, 0, 255)

    # Add a small sharp dark freckle (1.5px radius) on right cheek (u=0.72, v=0.55)
    freckle = np.exp(-0.5 * (((xx - w * 0.72) / 1.5) ** 2 + ((yy - h * 0.55) / 1.5) ** 2))
    lab_in[:, :, 0] = np.clip(lab_in[:, :, 0] - freckle * 24.0, 0, 255)
    img_test = cv2.cvtColor(lab_in.astype(np.uint8), cv2.COLOR_LAB2BGR)

    out = enhance_face_diffuse(img_test, upscale=1)
    lab_out = cv2.cvtColor(out, cv2.COLOR_BGR2LAB).astype(np.float32)

    # 1. Mid-scale blotch depth should be noticeably reduced
    bx, by = int(w * 0.28), int(h * 0.55)
    in_blotch_depth = float(lab_in[by, bx - 25, 0] - lab_in[by, bx, 0])
    out_blotch_depth = float(lab_out[by, bx - 25, 0] - lab_out[by, bx, 0])
    assert out_blotch_depth < in_blotch_depth * 0.75

    # 2. Small sharp freckle should remain clearly visible
    fx, fy = int(w * 0.72), int(h * 0.55)
    out_freckle_depth = float(lab_out[fy, fx - 12, 0] - lab_out[fy, fx, 0])
    assert out_freckle_depth > 8.0

    # 3. Warmth compensation prevents cool/ashy b* drop when redness is removed on rosy skin
    in_b_mean = float(np.mean(lab_in[110:150, 220:290, 2]))
    out_b_mean = float(np.mean(lab_out[110:150, 220:290, 2]))
    assert out_b_mean >= in_b_mean + 0.5


def test_face_normal_3band_preserves_fine_pores_and_dampens_mid_bumps():
    import cv2

    # Portrait 512x256 normal map (matching Crimson Desert 1:2 portrait aspect)
    h, w = 512, 256
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)

    # Fine pores: period ~3px (sigma < 1.5px), amplitude 8
    fine_wave = 8.0 * np.sin(2.0 * np.pi * xx / 3.0) * np.sin(2.0 * np.pi * yy / 3.0)
    # Mid-frequency orange-peel bumps: period ~20px (between 1.5px and 6px Gaussian), amplitude 16
    mid_wave = 16.0 * np.sin(2.0 * np.pi * xx / 20.0) * np.sin(2.0 * np.pi * yy / 20.0)

    nrm = np.zeros((h, w, 3), dtype=np.uint8)
    nrm[:, :, 1] = np.clip(np.round(128.0 + fine_wave + mid_wave), 0, 255).astype(np.uint8)
    nrm[:, :, 2] = np.clip(np.round(128.0 + fine_wave + mid_wave), 0, 255).astype(np.uint8)

    out = enhance_face_normal(nrm, upscale=1)
    assert out.shape == (h, w, 3)
    assert int(out[:, :, 0].max()) == 0  # B channel stays zero for BC5U

    # Measure on cheek skin ROI (away from eyes/brows/nostrils/lips/undereye): u=0.20..0.35, v=0.52..0.62
    y0, y1 = int(h * 0.52), int(h * 0.62)
    x0, x1 = int(w * 0.18), int(w * 0.34)
    in_r = nrm[:, :, 2].astype(np.float32)
    out_r = out[:, :, 2].astype(np.float32)

    in_fine = in_r - cv2.GaussianBlur(in_r, (0, 0), sigmaX=1.5)
    out_fine = out_r - cv2.GaussianBlur(out_r, (0, 0), sigmaX=1.5)
    fine_retention = float(np.std(out_fine[y0:y1, x0:x1]) / (np.std(in_fine[y0:y1, x0:x1]) + 1e-6))
    assert 0.98 <= fine_retention <= 1.20, f"Expected crisp 98-120% fine pore relief, got {fine_retention:.3f}"

    in_mid = cv2.GaussianBlur(in_r, (0, 0), sigmaX=1.5) - cv2.GaussianBlur(in_r, (0, 0), sigmaX=6.0)
    out_mid = cv2.GaussianBlur(out_r, (0, 0), sigmaX=1.5) - cv2.GaussianBlur(out_r, (0, 0), sigmaX=6.0)
    mid_retention = float(np.std(out_mid[y0:y1, x0:x1]) / (np.std(in_mid[y0:y1, x0:x1]) + 1e-6))
    assert 0.45 <= mid_retention <= 0.65, f"Expected ~50-60% mid-band retention (40-50% dampened), got {mid_retention:.3f}"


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


def test_body_normal_has_no_face_uv_masks_and_preserves_fine_pores():
    import cv2

    h, w = 256, 256
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    # Periodic pattern across entire UV space so face-UV coordinates (eyes/undereye/lips) and corners are identical
    pattern = 8.0 * np.sin(2.0 * np.pi * xx / 3.0) + 14.0 * np.sin(2.0 * np.pi * xx / 16.0)
    nrm = np.zeros((h, w, 3), dtype=np.uint8)
    nrm[:, :, 1] = np.clip(np.round(128.0 + pattern), 0, 255).astype(np.uint8)
    nrm[:, :, 2] = np.clip(np.round(128.0 + pattern), 0, 255).astype(np.uint8)

    out = enhance_body_normal(nrm, upscale=1)
    assert out.shape == (h, w, 3)
    assert int(out[:, :, 0].max()) == 0  # B=0 for BC5U

    # Row at eye UV (v=0.365), under-eye UV (v=0.415), lip UV (v=0.665), and torso corner (v=0.15)
    # must all be identical because body_normal applies NO face UV masks!
    row_corner = out[int(h * 0.15), 32:224, 2]
    row_eye = out[int(h * 0.365), 32:224, 2]
    row_undereye = out[int(h * 0.415), 32:224, 2]
    row_lip = out[int(h * 0.665), 32:224, 2]
    assert np.array_equal(row_corner, row_eye)
    assert np.array_equal(row_corner, row_undereye)
    assert np.array_equal(row_corner, row_lip)

    # Fine pore retention 85-95%, mid-band dampened ~35%
    in_r = nrm[:, :, 2].astype(np.float32)
    out_r = out[:, :, 2].astype(np.float32)
    in_fine = in_r - cv2.GaussianBlur(in_r, (0, 0), sigmaX=1.5)
    out_fine = out_r - cv2.GaussianBlur(out_r, (0, 0), sigmaX=1.5)
    fine_ret = float(np.std(out_fine[32:224, 32:224]) / (np.std(in_fine[32:224, 32:224]) + 1e-6))
    assert 0.85 <= fine_ret <= 0.96


def test_head_specular_lifts_g_roughness_only_and_keeps_rb_untouched():
    h, w = 256, 256
    # BGR: B=SSS(220), G=Roughness(84 oily cheek), R=Cavity(240)
    sp = np.zeros((h, w, 3), dtype=np.uint8)
    sp[:, :, 0] = 220  # B = SSS
    sp[:, :, 1] = 84   # G = Roughness
    sp[:, :, 2] = 240  # R = Cavity

    # Set lip center (u=0.50, v=0.665) to wet lip gloss G=46, including a dark cavity crease R=0, B=220
    ly, lx = int(round(h * 0.665)), int(round(w * 0.50))
    sp[ly - 4 : ly + 5, lx - 8 : lx + 9, 1] = 46
    sp[ly, lx - 4 : lx + 5, 2] = 0

    # Set matte region (top-left) G=170 and non-skin UV padding (bottom-right) R=0, B=0, G=50
    sp[0:32, 0:32, 1] = 170
    sp[h - 32 : h, w - 32 : w, 0] = 0
    sp[h - 32 : h, w - 32 : w, 2] = 0
    sp[h - 32 : h, w - 32 : w, 1] = 50

    out = enhance_head_specular(sp)
    assert out.shape == sp.shape
    assert out.dtype == np.uint8

    # R (Cavity) and B (SSS) MUST be 100% bit-exact untouched
    assert np.array_equal(out[:, :, 0], sp[:, :, 0])
    assert np.array_equal(out[:, :, 2], sp[:, :, 2])

    # Oily cheek (G=84) lifted to 166 - (166 - 84) * 0.25 = 145.5 -> 146 (or 145)
    assert abs(int(out[int(h * 0.50), int(w * 0.25), 1]) - 145) <= 1

    # Lip center (G=46) lifted to 108 + (46 - 45) * 0.40 = 108.4 -> 108
    assert 106 <= int(out[ly, lx, 1]) <= 110

    # Matte region (G=170 >= 166) untouched
    assert int(out[10, 10, 1]) == 170

    # Non-skin UV padding (R=0 <= 10) untouched
    assert int(out[h - 10, w - 10, 1]) == 50


def test_body_specular_lifts_g_roughness_only_and_keeps_rb_untouched():
    h, w = 128, 128
    sp = np.zeros((h, w, 3), dtype=np.uint8)
    sp[:, :, 0] = 210  # B = SSS
    sp[:, :, 1] = 104  # G = shiny torso
    sp[:, :, 2] = 235  # R = Cavity

    # Already matte arm region G=160 and UV padding R=0, G=40
    sp[0:32, 0:32, 1] = 160
    sp[96:128, 96:128, 2] = 0
    sp[96:128, 96:128, 1] = 40

    out = enhance_body_specular(sp)
    assert out.shape == sp.shape
    assert out.dtype == np.uint8

    # R (Cavity) and B (SSS) MUST be 100% bit-exact untouched
    assert np.array_equal(out[:, :, 0], sp[:, :, 0])
    assert np.array_equal(out[:, :, 2], sp[:, :, 2])

    # Torso G=104 -> 154 - (154 - 104) * 0.40 = 134
    assert int(out[64, 64, 1]) == 134

    # Matte region G=160 untouched
    assert int(out[10, 10, 1]) == 160

    # Non-skin UV padding (R=0) untouched
    assert int(out[110, 110, 1]) == 40


def test_body_diffuse_upscales_cleanly():
    img = np.full((128, 128, 3), (120, 140, 175), dtype=np.uint8)
    out = enhance_body_diffuse(img, upscale=2)
    assert out.shape == (256, 256, 3)
    assert out.dtype == np.uint8
