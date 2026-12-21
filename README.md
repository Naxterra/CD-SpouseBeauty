# Nax-SpouseBeauty

Photorealistic 4K female skin, face, and normal-map overhaul for Crimson Desert. Designed as a standalone companion to Nax-SpouseJobs, it upgrades adult female NPCs, spouse candidates, and named witches while preserving every character's individual face sculpt, hairstyle, skin tone, and custom makeup.

## What It Changes

- **Photorealistic 4K Female Face Textures (`4096x2048` DXT1 with full mipmaps):** Removes vanilla red spider-veins, rosacea webs, muddy grime blotches, and bruised under-eye shadows using CIELAB frequency separation, while keeping eyes, eyebrows, eyelashes, nostrils, and custom makeup (such as Witch Drouthy's eyeliner and dark-berry lipstick) razor-sharp. Adds subtle organic 4K skin micro-pore detail so skin looks natural instead of waxy.
- **Refined 4K Female Face Normal Maps (`2048x4096` BC5U with full mipmaps):** Softens harsh vanilla under-eye bags, chapped lip cracks, and coarse orange-peel pore noise while preserving crisp eyelid folds, brows, and delicate 4K micro-pore lighting response.
- **Upgraded 4K Female Body Skin Textures (`4096x4096` DXT1/BC5U):** Cleans mottled body skin blotches and DXT1 banding across the torso and neckline.
- **Zero Lookalikes:** Every NPC's unique `.paccd` facial sculpt, skin tint, hairstyle, and makeup remains completely intact. Elderly (`_old_`), wrinkle overlay, and male (`phm`/`nhm`) textures are never touched.
- **Non-Destructive In-Place Patcher:** Leaves `0009/0.pamt` and `meta/0.papgt` 100% byte-for-byte vanilla (zero manifest/signature integrity errors on boot). Replaces only exact-size uncompressed `.dds` byte slices inside `0009/*.paz`, saving every overwritten vanilla slice with SHA-256 verification into `0009/nax_beauty_backup.bin` and `0009/nax_beauty_state.json` for instant byte-for-byte uninstall.

## Requirements

- Windows 10 or Windows 11 (x64)
- Python 3.10+ with `numpy`, `opencv-python`, and `pillow`
- DirectXTex `texconv` (`winget install Microsoft.DirectXTex.Texconv`)

## Installation and Uninstall

Run from the repository root:

```powershell
# Install (builds 4K textures from your local vanilla files and patches 0009/0.pamt non-destructively)
.\install.ps1 -GameDir "<Path to Crimson Desert>"

# Check status
python .\src\nax_spousebeauty.py --game-dir "<Path to Crimson Desert>" --status

# Uninstall (restores exact byte-for-byte vanilla 0009/0.pamt and removes 0009/49.paz)
.\uninstall.ps1 -GameDir "<Path to Crimson Desert>"
```

## License

Licensed under the Nax Source-Available License 1.1. See `LICENSE` and `THIRD-PARTY-NOTICES.txt`.
