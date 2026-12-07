"""Photorealistic 4K female skin, face, and normal-map enhancement pipeline for Crimson Desert.

Uses CIELAB frequency separation, targeted capillary/rosacea and grime removal,
UV-aware landmark protection (eyes, brows, nostrils, lips), subtle beauty polish,
and 4K micro-pore detail synthesis while preserving each NPC's unique complexion
and custom makeup.
"""

from __future__ import annotations

import os
import struct
import subprocess
from typing import Optional, Tuple

import cv2
import numpy as np


def find_texconv() -> str:
    """Locate the machine-wide DirectXTex texconv.exe."""
    candidates = [
        os.path.expandvars(
            r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Microsoft.DirectXTex.Texconv_Microsoft.Winget.Source_8wekyb3d8bbwe\texconv.exe"
        ),
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Links\texconv.exe"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    raise FileNotFoundError(
        "texconv.exe not found. Install via: winget install Microsoft.DirectXTex.Texconv"
    )


def _ellipse_mask(h: int, w: int, cx: float, cy: float, rx: float, ry: float, blur: float) -> np.ndarray:
    """Create a soft [0..1] float32 elliptical mask in normalized UV coordinates."""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    dist = ((xx / w - cx) / rx) ** 2 + ((yy / h - cy) / ry) ** 2
    mask = np.clip(1.0 - dist, 0.0, 1.0)
    mask = np.sqrt(mask)
    if blur > 0:
        k = max(3, int(round(blur * min(h, w))) | 1)
        mask = cv2.GaussianBlur(mask, (k, k), 0)
    return mask


def _skin_valid_mask(bgr: np.ndarray) -> np.ndarray:
    """Detect non-background UV skin regions (exclude dark padding borders)."""
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    L = lab[:, :, 0]
    # Background padding in Crimson Desert head UVs is either very dark (<35) or deep maroon border
    valid = (L > 42.0).astype(np.float32)
    k = max(5, int(min(bgr.shape[:2]) * 0.01) | 1)
    valid = cv2.GaussianBlur(valid, (k, k), 0)
    return np.clip(valid, 0.0, 1.0)


def _generate_micro_pores(h: int, w: int, seed: int = 42) -> np.ndarray:
    """Generate realistic multi-scale organic skin micro-pore luminance variation in [-1, 1]."""
    rng = np.random.default_rng(seed)
    # Fine pore scale (~2-3 px at 4K) + subtle secondary dermal grain (~5-6 px)
    fine = rng.standard_normal((h, w), dtype=np.float32)
    fine = cv2.GaussianBlur(fine, (3, 3), 0.7) - cv2.GaussianBlur(fine, (9, 9), 2.2)

    mid = rng.standard_normal((h // 2, w // 2), dtype=np.float32)
    mid = cv2.GaussianBlur(mid, (3, 3), 0.9) - cv2.GaussianBlur(mid, (9, 9), 2.5)
    mid = cv2.resize(mid, (w, h), interpolation=cv2.INTER_LINEAR)

    pores = 0.65 * fine + 0.35 * mid
    std = float(np.std(pores)) + 1e-6
    return np.clip(pores / (3.0 * std), -1.0, 1.0)


def enhance_face_diffuse(bgr: np.ndarray, upscale: int = 2) -> np.ndarray:
    """Enhance a Crimson Desert female head diffuse texture to photorealistic 4K quality.

    Input: BGR uint8 (typically 2048x1024).
    Output: BGR uint8 (4096x2048 when upscale=2).
    """
    orig_h, orig_w = bgr.shape[:2]
    if upscale > 1:
        img = cv2.resize(bgr, (orig_w * upscale, orig_h * upscale), interpolation=cv2.INTER_LANCZOS4)
    else:
        img = bgr.copy()

    h, w = img.shape[:2]
    valid = _skin_valid_mask(img)

    # UV landmark masks calibrated to Crimson Desert's 2_phw head UV layout (2048x1024):
    # Left/right eyes: (0.345, 0.365) and (0.655, 0.365)
    # Left/right brows: (0.345, 0.295) and (0.655, 0.295)
    # Nostrils: (0.500, 0.540)
    # Lips: (0.500, 0.665)
    eye_l = _ellipse_mask(h, w, 0.345, 0.365, 0.075, 0.048, 0.015)
    eye_r = _ellipse_mask(h, w, 0.655, 0.365, 0.075, 0.048, 0.015)
    eyes = np.clip(eye_l + eye_r, 0.0, 1.0)

    brow_l = _ellipse_mask(h, w, 0.345, 0.295, 0.105, 0.045, 0.015)
    brow_r = _ellipse_mask(h, w, 0.655, 0.295, 0.105, 0.045, 0.015)
    brows = np.clip(brow_l + brow_r, 0.0, 1.0)

    nostrils = _ellipse_mask(h, w, 0.500, 0.542, 0.055, 0.038, 0.012)
    lips = _ellipse_mask(h, w, 0.500, 0.665, 0.105, 0.052, 0.015)

    # Scalp/hairline edges on far left/right
    face_core = _ellipse_mask(h, w, 0.500, 0.500, 0.43, 0.46, 0.04)

    # Protected features: never blur eyes, brows, nostrils, or lips
    protect = np.clip(eyes + brows + nostrils + lips, 0.0, 1.0)
    skin_mask = np.clip(valid * face_core * (1.0 - protect), 0.0, 1.0)

    # Under-eye brightening zone (just below lower lashlines)
    undereye_l = _ellipse_mask(h, w, 0.345, 0.420, 0.085, 0.045, 0.025) * (1.0 - eye_l)
    undereye_r = _ellipse_mask(h, w, 0.655, 0.420, 0.085, 0.045, 0.025) * (1.0 - eye_r)
    undereye = np.clip((undereye_l + undereye_r) * valid, 0.0, 1.0)

    # Cheek warmth zone
    cheek_l = _ellipse_mask(h, w, 0.285, 0.535, 0.115, 0.095, 0.04) * skin_mask
    cheek_r = _ellipse_mask(h, w, 0.715, 0.535, 0.115, 0.095, 0.04) * skin_mask
    cheeks = np.clip(cheek_l + cheek_r, 0.0, 1.0)

    # --- CIELAB Frequency Separation ---
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32)
    L, a, b = lab[:, :, 0], lab[:, :, 1], lab[:, :, 2]

    # 1. Completely erase red spider-veins / rosacea / greenish-grey bruise blotches in a* and b*
    # Compute smooth low-frequency skin color on 1/4-res so blotches up to ~120px vanish cleanly
    q_w, q_h = w // 4, h // 4
    a_q = cv2.resize(a, (q_w, q_h), interpolation=cv2.INTER_AREA)
    b_q = cv2.resize(b, (q_w, q_h), interpolation=cv2.INTER_AREA)
    L_q = cv2.resize(L, (q_w, q_h), interpolation=cv2.INTER_AREA)

    # Strong chroma smoothing on skin (blended strictly through skin_mask so eyes/lips/brows stay 100% crisp)
    a_even = cv2.GaussianBlur(a_q, (0, 0), sigmaX=q_w * 0.045, sigmaY=q_h * 0.045)
    b_even = cv2.GaussianBlur(b_q, (0, 0), sigmaX=q_w * 0.045, sigmaY=q_h * 0.045)
    a_even = cv2.resize(a_even, (w, h), interpolation=cv2.INTER_LINEAR)
    b_even = cv2.resize(b_even, (w, h), interpolation=cv2.INTER_LINEAR)

    # Neutralize excessive rosacea redness on nose/cheeks/forehead toward clean warm skin
    excess_red = np.clip(a_even - 137.0, 0.0, 25.0)
    a_even = a_even - excess_red * 0.55

    # Lift greenish-grey blotches where b* drops too cool/muddy
    cool_mud = np.clip(140.0 - b_even, 0.0, 20.0)
    b_even = b_even + cool_mud * 0.45

    a_new = a * (1.0 - skin_mask * 0.96) + a_even * (skin_mask * 0.96)
    b_new = b * (1.0 - skin_mask * 0.92) + b_even * (skin_mask * 0.92)

    # 2. Multi-scale luminance evening: remove mottled dark spots, capillary webs, and grime
    # while preserving natural 3D facial macro-shading (cheekbones, nose bridge, jaw)
    L_macro = cv2.bilateralFilter(L_q, d=15, sigmaColor=22.0, sigmaSpace=24.0)
    L_macro = cv2.bilateralFilter(L_macro, d=15, sigmaColor=18.0, sigmaSpace=24.0)
    L_macro = cv2.resize(L_macro, (w, h), interpolation=cv2.INTER_LINEAR)

    # Retain only 10% of dark blemish valleys and 22% of light micro-variations from vanilla
    L_detail = L - L_macro
    L_detail_clean = np.where(L_detail < 0, L_detail * 0.10, L_detail * 0.22)
    L_skin = L_macro + L_detail_clean

    # Synthesize crisp, realistic 4K organic skin micro-pore texture (prevents plastic look!)
    pores = _generate_micro_pores(h, w, seed=101)
    L_skin = L_skin + pores * 1.75

    L_new = L * (1.0 - skin_mask * 0.95) + L_skin * (skin_mask * 0.95)

    # 3. Under-eye brightening (clean away tired greyish-brown under-eye bags)
    L_new = L_new + undereye * 9.5
    a_new = a_new + undereye * 0.8
    b_new = b_new + undereye * 2.2

    # 4. Warm, radiant, photorealistic complexion & subtle natural rosy-peach cheek glow
    L_new = L_new + skin_mask * 5.0
    b_new = b_new + skin_mask * 1.6
    a_new = a_new + cheeks * 2.4

    # 5. Subtle lip vitality (enrich dry/desaturated lips while preserving custom lipstick)
    lip_pale = np.clip((149.0 - a_new) / 14.0, 0.0, 1.0)
    a_new = a_new + lips * (2.5 + 4.5 * lip_pale)
    L_new = L_new - lips * (1.5 * lip_pale)

    # 6. Crisp micro-contrast sharpening on eyes and eyebrows
    eye_brow = np.clip(eyes + brows, 0.0, 1.0)
    L_blur_eb = cv2.GaussianBlur(L_new, (5, 5), 1.2)
    L_new = L_new + eye_brow * (L_new - L_blur_eb) * 0.65

    lab_out = np.stack(
        [
            np.clip(L_new, 0.0, 255.0),
            np.clip(a_new, 0.0, 255.0),
            np.clip(b_new, 0.0, 255.0),
        ],
        axis=2,
    ).astype(np.uint8)
    return cv2.cvtColor(lab_out, cv2.COLOR_LAB2BGR)


def enhance_face_normal(bgr: np.ndarray, upscale: int = 2) -> np.ndarray:
    """Enhance a Crimson Desert female head normal map (BC5 RG stored in BGR).

    Softens harsh under-eye bags, deep weathered creases, and coarse orange-peel bumps
    while preserving crisp eyelids, brows, nostrils, and adding delicate 4K micro-pores.
    """
    orig_h, orig_w = bgr.shape[:2]
    if upscale > 1:
        img = cv2.resize(bgr, (orig_w * upscale, orig_h * upscale), interpolation=cv2.INTER_LANCZOS4)
    else:
        img = bgr.copy()

    h, w = img.shape[:2]

    # Note: Crimson Desert head normal maps are 1024x2048 (portrait), same UV normalized coords
    # Eyes at ~(0.345, 0.365) and (0.655, 0.365) — verify! Looking at phw_00_head_0001_n.png:
    # Eyes are around y=0.365, x=0.345 and x=0.655! Same normalized UV space!
    eye_l = _ellipse_mask(h, w, 0.345, 0.365, 0.075, 0.048, 0.015)
    eye_r = _ellipse_mask(h, w, 0.655, 0.365, 0.075, 0.048, 0.015)
    brow_l = _ellipse_mask(h, w, 0.345, 0.295, 0.105, 0.045, 0.015)
    brow_r = _ellipse_mask(h, w, 0.655, 0.295, 0.105, 0.045, 0.015)
    nostrils = _ellipse_mask(h, w, 0.500, 0.542, 0.055, 0.038, 0.012)
    lips = _ellipse_mask(h, w, 0.500, 0.665, 0.105, 0.052, 0.015)

    protect = np.clip(eye_l + eye_r + brow_l + brow_r + nostrils, 0.0, 1.0)
    skin_zone = np.clip(1.0 - protect, 0.0, 1.0)

    # Under-eye bag softening zone
    undereye_l = _ellipse_mask(h, w, 0.345, 0.415, 0.095, 0.050, 0.020) * (1.0 - eye_l)
    undereye_r = _ellipse_mask(h, w, 0.655, 0.415, 0.095, 0.050, 0.020) * (1.0 - eye_r)
    undereye = np.clip(undereye_l + undereye_r, 0.0, 1.0)

    # BC5 stores X in R (channel 2 in BGR) and Y in G (channel 1 in BGR); neutral is 128.0
    out = img.astype(np.float32)
    pores = _generate_micro_pores(h, w, seed=202)
    # Compute subtle normal X/Y derivatives from micro-pore height field
    pore_dx = cv2.Sobel(pores, cv2.CV_32F, 1, 0, ksize=3) * 1.1
    pore_dy = cv2.Sobel(pores, cv2.CV_32F, 0, 1, ksize=3) * 1.1

    k_coarse = max(11, int(min(h, w) * 0.010) | 1)
    for ch, p_grad in ((2, pore_dx), (1, pore_dy)):
        c = out[:, :, ch]
        # Low-frequency macro form (keep cheekbones, nose bridge, jaw)
        c_low = cv2.GaussianBlur(c, (k_coarse, k_coarse), 0)
        # High/mid-frequency coarse orange-peel bumps -> dampen by 62% on skin, 50% on lips
        c_high = c - c_low
        damp = 1.0 - 0.62 * skin_zone
        c_refined = c_low + c_high * damp
        # Soften deep under-eye bag creases toward neutral 128
        c_refined = c_refined * (1.0 - undereye * 0.55) + 128.0 * (undereye * 0.55)
        # Soften harsh chapped lip cracks slightly
        c_refined = c_refined * (1.0 - lips * 0.35) + c_low * (lips * 0.35)
        # Add fine delicate 4K micro-pore normals on skin
        c_refined = c_refined + p_grad * skin_zone * (1.0 - lips)
        out[:, :, ch] = np.clip(c_refined, 0.0, 255.0)

    # Zero B channel (BC5 ignores B, texconv reads R & G)
    out[:, :, 0] = 0.0
    return out.astype(np.uint8)


def enhance_body_diffuse(bgr: np.ndarray, upscale: int = 2) -> np.ndarray:
    """Enhance a Crimson Desert female body skin diffuse texture (phw_00_nude_*)."""
    orig_h, orig_w = bgr.shape[:2]
    if upscale > 1:
        img = cv2.resize(bgr, (orig_w * upscale, orig_h * upscale), interpolation=cv2.INTER_LANCZOS4)
    else:
        img = bgr.copy()

    h, w = img.shape[:2]
    valid = _skin_valid_mask(img)

    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32)
    L, a, b = lab[:, :, 0], lab[:, :, 1], lab[:, :, 2]

    # Clean muddy brownish-grey spots and DXT1 banding on body skin
    k_med = max(17, int(w * 0.008) | 1)
    a_smooth = cv2.GaussianBlur(a, (k_med, k_med), 0)
    b_smooth = cv2.GaussianBlur(b, (k_med, k_med), 0)

    L_half = cv2.resize(L, (w // 2, h // 2), interpolation=cv2.INTER_AREA)
    L_bilat = cv2.bilateralFilter(L_half, d=11, sigmaColor=12.0, sigmaSpace=12.0)
    L_bilat = cv2.resize(L_bilat, (w, h), interpolation=cv2.INTER_LINEAR)

    L_detail = L - L_bilat
    L_clean = L_bilat + np.where(L_detail < 0, L_detail * 0.25, L_detail * 0.45)

    pores = _generate_micro_pores(h, w, seed=303)
    L_clean = L_clean + pores * 1.1

    L_new = L * (1.0 - valid * 0.85) + L_clean * (valid * 0.85) + valid * 3.5
    a_new = a * (1.0 - valid * 0.80) + a_smooth * (valid * 0.80) + valid * 0.6
    b_new = b * (1.0 - valid * 0.80) + b_smooth * (valid * 0.80) + valid * 1.4

    lab_out = np.stack(
        [
            np.clip(L_new, 0.0, 255.0),
            np.clip(a_new, 0.0, 255.0),
            np.clip(b_new, 0.0, 255.0),
        ],
        axis=2,
    ).astype(np.uint8)
    return cv2.cvtColor(lab_out, cv2.COLOR_LAB2BGR)


def encode_dds(png_path: str, out_dir: str, fmt: str, texconv: Optional[str] = None) -> str:
    """Encode a PNG into a legacy 128-byte-header DDS (DXT1, DXT5, or BC5U) with full mipmaps."""
    tc = texconv or find_texconv()
    cmd = [
        tc,
        "-f",
        fmt,
        "-m",
        "0",  # full mipmap chain
        "-y",
        "-nologo",
        "-o",
        out_dir,
        png_path,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"texconv failed ({res.returncode}): {res.stdout}\n{res.stderr}")
    stem = os.path.splitext(os.path.basename(png_path))[0]
    dds_path = os.path.join(out_dir, f"{stem}.dds")
    # Verify legacy 128-byte DDS header (no DX10 extension)
    with open(dds_path, "rb") as f:
        hdr = f.read(128)
    if not hdr.startswith(b"DDS ") or hdr[84:88] == b"DX10":
        raise RuntimeError(f"Unexpected DDS header in {dds_path}: fourcc={hdr[84:88]!r}")
    return dds_path


def decode_dds_to_png(dds_path: str, out_dir: str, texconv: Optional[str] = None) -> str:
    """Decode any DDS (including BC5U) to an 8-bit RGBA PNG."""
    tc = texconv or find_texconv()
    cmd = [
        tc,
        "-f",
        "R8G8B8A8_UNORM",
        "-ft",
        "png",
        "-y",
        "-nologo",
        "-o",
        out_dir,
        dds_path,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"texconv decode failed ({res.returncode}): {res.stdout}\n{res.stderr}")
    stem = os.path.splitext(os.path.basename(dds_path))[0]
    return os.path.join(out_dir, f"{stem}.png")
