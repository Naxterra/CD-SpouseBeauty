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

    # --- Crisp Natural Photorealistic Skin (Clean a*/b* chroma + Crisp L* real pores, ZERO added makeup) ---
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32)
    L, a, b = lab[:, :, 0], lab[:, :, 1], lab[:, :, 2]

    h2, w2 = h // 2, w // 2
    a_half = cv2.resize(a, (w2, h2), interpolation=cv2.INTER_AREA)
    b_half = cv2.resize(b, (w2, h2), interpolation=cv2.INTER_AREA)

    # 1. Clean chroma (a*, b*): remove red spider-vein webs, rosacea patches, and greenish-grey bruises
    # without flattening macro skin tone or adding artificial blush/lipstick
    a_even = cv2.resize(cv2.GaussianBlur(a_half, (0, 0), sigmaX=w2 * 0.024, sigmaY=h2 * 0.024), (w, h), interpolation=cv2.INTER_LINEAR)
    b_even = cv2.resize(cv2.GaussianBlur(b_half, (0, 0), sigmaX=w2 * 0.024, sigmaY=h2 * 0.024), (w, h), interpolation=cv2.INTER_LINEAR)

    # Calm only extreme rosacea spikes on nose/cheeks while preserving natural healthy rosy warmth
    excess_red = np.clip(a_even - 142.0, 0.0, 22.0)
    red_removed = excess_red * 0.28
    a_even = a_even - red_removed
    # Lift sickly greenish-grey undertone slightly toward natural warm skin
    cool_mud = np.clip(139.5 - b_even, 0.0, 18.0)
    b_even = b_even + cool_mud * 0.35

    a_new = a * (1.0 - skin_mask * 0.72) + a_even * (skin_mask * 0.72)
    b_new = b * (1.0 - skin_mask * 0.62) + b_even * (skin_mask * 0.62)
    # Subtle warmth compensation so shaded outdoor faces stay alive instead of cool/ashy
    b_new = b_new + skin_mask * np.clip(red_removed * 0.45 + 0.55, 0.0, 1.5)

    # 2. 3-band L* frequency separation for crisp photorealistic pores with clean skin:
    #    - Fine (0-1.6px): preserve 100% of real micro-pores (only soft-clipping harsh grime/compression pits)
    #    - Mid (1.6-12px): clean muddy dark mottling/blotches by 60% and uneven bumps by 25%
    #    - Macro (>12px): preserve 100% of facial sculpting, bone shadows, and per-NPC identity
    scale = max(1, upscale)
    L_fine_lp = cv2.GaussianBlur(L, (0, 0), sigmaX=1.6 * scale)
    L_macro = cv2.GaussianBlur(L, (0, 0), sigmaX=12.0 * scale)
    L_fine = L - L_fine_lp
    L_mid = L_fine_lp - L_macro

    # Soft-clip only extreme dark compression/capillary pits in the fine band; keep real pores crisp
    L_fine_clean = np.where(
        L_fine < -4.5,
        -4.5 + (L_fine + 4.5) * 0.45,
        L_fine * 1.18,
    )
    L_fine_out = L_fine * (1.0 - skin_mask) + L_fine_clean * skin_mask

    # Clean only harsh mid-frequency dark mottling while preserving natural organic skin depth
    L_mid_clean = np.where(L_mid < 0.0, L_mid * 0.52, L_mid * 0.86)
    L_mid_out = L_mid * (1.0 - skin_mask) + L_mid_clean * skin_mask

    L_clean = L_macro + L_mid_out + L_fine_out

    # Highlight-safe tonal curve: never blow out sunlit skin to flat white!
    # Gently pull back over-bright highlights (L > 175) so HDR sunlight retains rich natural skin tone,
    # and apply only restrained under-eye de-bruising (+2.0).
    hi_pull = np.clip((L_clean - 175.0) / 45.0, 0.0, 1.0) * 3.2
    L_new = L_clean - skin_mask * hi_pull + undereye * 2.0
    b_new = b_new + undereye * 0.8 + skin_mask * 0.6

    # 3. Realistic micro-pore relief + razor-sharp eyes, brows, and natural lip texture
    dark_pit = np.clip((-L_mid - 1.5) / 6.0, 0.0, 1.0) * skin_mask
    pores = _generate_micro_pores(h, w, seed=101)
    L_new = L_new + pores * (1.35 * dark_pit + 0.95 * skin_mask)

    eye_brow = np.clip(eyes + brows, 0.0, 1.0)
    L_blur_eb = cv2.GaussianBlur(L_new, (5, 5), 1.1)
    L_new = L_new + eye_brow * (L_new - L_blur_eb) * 0.75

    L_blur_lip = cv2.GaussianBlur(L_new, (5, 5), 1.2)
    L_new = L_new + lips * (L_new - L_blur_lip) * 0.35
    a_new = a_new + lips * 1.4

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

    Uses a 3-band frequency split:
    - Fine (0-1.5px): preserves 85-95% of real micro-pores (soft-clipping only extreme spikes)
      so specular highlights scatter naturally instead of looking waxy/oily.
    - Mid (1.5-6px): dampens orange-peel/blemish bumps by ~40% on skin.
    - Coarse (>6px): preserves macro facial form, with gentler under-eye (~30%) and
      lip (~25%) softening applied strictly to mid/coarse bands.
    """
    orig_h, orig_w = bgr.shape[:2]
    if upscale > 1:
        img = cv2.resize(bgr, (orig_w * upscale, orig_h * upscale), interpolation=cv2.INTER_LANCZOS4)
    else:
        img = bgr.copy()

    h, w = img.shape[:2]

    # Crimson Desert head normal maps share normalized UV coordinates with head diffuses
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
    scale = max(1, upscale)
    sigma_fine = 1.5 * scale
    sigma_mid = 6.0 * scale
    fine_limit = 30.0

    for ch in (2, 1):
        c = out[:, :, ch]
        c_fine_lp = cv2.GaussianBlur(c, (0, 0), sigmaX=sigma_fine)
        c_low = cv2.GaussianBlur(c, (0, 0), sigmaX=sigma_mid)

        # 3-band split: c == c_low + c_mid + c_fine
        c_fine = c - c_fine_lp
        c_mid = c_fine_lp - c_low

        # Boost real fine micro-pores (+22%, soft-clipped) so light scatters crisply with zero butter-face
        c_fine_soft = fine_limit * np.tanh((c_fine * 1.22) / fine_limit)
        c_fine_kept = c_fine * (1.0 - skin_zone) + c_fine_soft * skin_zone

        # Dampen ONLY mid-frequency orange-peel bumps (1.5-6px) by 55% on skin
        c_base = c_low + c_mid * (1.0 - 0.55 * skin_zone)

        # Gentler under-eye (~35%) and lip (~28%) softening strictly on mid/coarse bands
        c_base = c_base * (1.0 - undereye * 0.35) + 128.0 * (undereye * 0.35)
        c_base = c_base * (1.0 - lips * 0.28) + c_low * (lips * 0.28)

        out[:, :, ch] = np.clip(c_base + c_fine_kept, 0.0, 255.0)

    # Zero B channel (BC5 ignores B, texconv reads R & G)
    out[:, :, 0] = 0.0
    return out.astype(np.uint8)


def enhance_body_normal(bgr: np.ndarray, upscale: int = 1) -> np.ndarray:
    """Enhance a Crimson Desert female body/hand normal map (BC5 RG stored in BGR).

    Applies a uniform 3-band frequency split with NO face UV masks: preserves ~92% of
    real fine skin micro-pores (0-1.5px), dampens mid-frequency orange-peel/compression
    bumps (1.5-6px) by ~35%, preserves macro anatomy (>6px), and keeps B=0 for BC5U.
    """
    orig_h, orig_w = bgr.shape[:2]
    if upscale > 1:
        img = cv2.resize(bgr, (orig_w * upscale, orig_h * upscale), interpolation=cv2.INTER_LANCZOS4)
    else:
        img = bgr.copy()

    out = img.astype(np.float32)
    scale = max(1, upscale)
    sigma_fine = 1.5 * scale
    sigma_mid = 6.0 * scale
    fine_limit = 28.0

    for ch in (2, 1):
        c = out[:, :, ch]
        c_fine_lp = cv2.GaussianBlur(c, (0, 0), sigmaX=sigma_fine)
        c_low = cv2.GaussianBlur(c, (0, 0), sigmaX=sigma_mid)

        c_fine = c - c_fine_lp
        c_mid = c_fine_lp - c_low

        c_fine_soft = fine_limit * np.tanh(c_fine / fine_limit)
        c_refined = c_low + c_mid * 0.60 + c_fine_soft * 0.96
        out[:, :, ch] = np.clip(c_refined, 0.0, 255.0)

    out[:, :, 0] = 0.0
    return out.astype(np.uint8)


def enhance_head_specular(bgr: np.ndarray) -> np.ndarray:
    """Lift overly oily G-channel roughness on female head _sp maps (linear DXT1).

    Channel layout (OpenCV BGR):
    - B (ch 0) = Subsurface Scattering (SSS) -> 100% untouched
    - G (ch 1) = Roughness (0=glossy, 255=matte) -> lifted for velvety-matte skin & satin lips
    - R (ch 2) = Cavity / Micro-AO -> 100% untouched
    """
    out = bgr.copy()
    h, w = bgr.shape[:2]
    B = bgr[:, :, 0].astype(np.float32)
    G = bgr[:, :, 1].astype(np.float32)
    R = bgr[:, :, 2].astype(np.float32)

    # Head skin (non-lip, G < 166, R > 10): lift oily inner cheeks/nose/forehead to photorealistic satin-matte
    G_skin = np.where((G < 166.0) & (R > 10.0), 166.0 - (166.0 - G) * 0.25, G)

    # Lips (soft Gaussian UV mask centered u=0.50, v=0.665, rx=0.09, ry=0.045): natural satin sheen
    # Gate on (R > 10) | (B > 10) so lip cavity creases (R=0, B=SSS>200) are lifted while UV padding stays untouched
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    lip_dist2 = ((xx / w - 0.50) / 0.09) ** 2 + ((yy / h - 0.665) / 0.045) ** 2
    lip_mask = np.where((R > 10.0) | (B > 10.0), np.exp(-0.5 * lip_dist2), 0.0)
    G_lip = np.clip(108.0 + (G - 45.0) * 0.40, 104.0, 128.0)

    G_out = G_skin * (1.0 - lip_mask) + G_lip * lip_mask
    out[:, :, 1] = np.clip(np.round(G_out), 0, 255).astype(np.uint8)
    return out


def enhance_body_specular(bgr: np.ndarray) -> np.ndarray:
    """Lift overly shiny G-channel roughness on female body _sp maps (linear DXT1).

    Modifies G (ch 1) ONLY; leaves B (SSS, ch 0) and R (Cavity, ch 2) 100% untouched.
    """
    out = bgr.copy()
    R = bgr[:, :, 2].astype(np.float32)
    G = bgr[:, :, 1].astype(np.float32)

    # Body skin (G < 154, R > 10): lift torso/chest to blend smoothly with arms and neck
    G_out = np.where((G < 154.0) & (R > 10.0), 154.0 - (154.0 - G) * 0.40, G)
    out[:, :, 1] = np.clip(np.round(G_out), 0, 255).astype(np.uint8)
    return out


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

    # Clean muddy brownish-grey spots and DXT1 banding while preserving real body skin texture
    k_med = max(17, int(w * 0.008) | 1)
    a_smooth = cv2.GaussianBlur(a, (k_med, k_med), 0)
    b_smooth = cv2.GaussianBlur(b, (k_med, k_med), 0)

    scale = max(1, upscale)
    L_fine_lp = cv2.GaussianBlur(L, (0, 0), sigmaX=1.6 * scale)
    L_macro = cv2.GaussianBlur(L, (0, 0), sigmaX=10.0 * scale)
    L_fine = L - L_fine_lp
    L_mid = L_fine_lp - L_macro

    # Preserve 100% of real fine body pores and 65% of organic mid-band skin tone
    L_clean = L_macro + np.where(L_mid < 0.0, L_mid * 0.60, L_mid * 0.85) + L_fine * 1.12
    pores = _generate_micro_pores(h, w, seed=303)
    L_clean = L_clean + pores * 0.95

    # Highlight-safe tonal richness: prevent blown-out porcelain white in direct sunlight
    hi_pull = np.clip((L_clean - 172.0) / 45.0, 0.0, 1.0) * 3.5
    L_new = L * (1.0 - valid * 0.85) + (L_clean - hi_pull) * (valid * 0.85)
    a_new = a * (1.0 - valid * 0.65) + a_smooth * (valid * 0.65) + valid * 0.5
    b_new = b * (1.0 - valid * 0.65) + b_smooth * (valid * 0.65) + valid * 1.2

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
