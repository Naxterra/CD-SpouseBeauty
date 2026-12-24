# Nax-SpouseBeauty

Photorealistic 4K female skin, face, normal-map, hourglass proportion, and custom 3D Witch and Heroine outfit overhaul for Crimson Desert. Designed as a standalone companion to Nax-SpouseJobs, it upgrades adult female NPCs, spouse candidates, and named witches while preserving every character's individual face sculpt, hairstyle, skin tone, and custom makeup.

## What It Changes

- **Custom 3D Witch and Heroine Outfits (8 Wardrobe Slots + Stiletto Boots):** Installs 6 custom 3D tailored sorceress dresses and two-piece sets (`Heroine #204 (U)` Crimson Velvet Corset Dress, `Heroine #180 (U)` Obsidian Velvet Corset Dress, `Heroine #205 (U)` Crimson Shadow Sorceress, `Heroine #170 (U)` Obsidian Sovereign Battlemage, `Heroine #184 (U)` Obsidian Deep-V Laced Bodice + Wavy Mini-Skirt, and `Heroine #191 (U)` Oxblood-Crimson Deep-V Laced Bodice + Wavy Mini-Skirt), 2 armored-pauldron and cravat variants (`Heroine #161` and `Heroine #162` with full-body `NoShrink0`), and native `slot=49162` thigh-high stiletto boots (`Heroine #181` and `Heroine #182`). All custom outfits keep 100% real Pearl Abyss BC5U normal maps, 93-bone 6-influence rigging, and daylight-calibrated matte velvet and dark leather PBR.
- **Photorealistic 4K Female Face Textures (`4096x2048` DXT1 with full mipmaps):** Removes vanilla red spider-veins, rosacea webs, muddy grime blotches, and bruised under-eye shadows using highlight-safe DSLR tonal curves and CIELAB frequency separation, while keeping eyes, eyebrows, eyelashes, nostrils, and custom makeup razor-sharp. Adds subtle organic 4K skin micro-pore detail so skin looks natural instead of waxy.
- **Refined 4K Female Face Normal Maps (`2048x4096` BC5U with full mipmaps):** Softens harsh vanilla under-eye bags, chapped lip cracks, and coarse orange-peel pore noise while preserving crisp eyelid folds, brows, and delicate 4K micro-pore lighting response.
- **Upgraded 4K Female Body Skin Textures (`4096x4096` DXT1/BC5U):** Cleans mottled body skin blotches and DXT1 banding across the torso and neckline with balanced specular maps.
- **Idempotent Adult Female Skeleton Proportions (`.pabc`):** Applies natural hourglass lower-body and moderated bust proportion adjustments to adult female `2_phw` skeleton profiles while keeping reinstalls idempotent and never double-stacking scales.
- **Zero Raw Game Assets Distributed:** Custom 3D outfits are shipped as verified XOR-delta patches (`assets/outfits_pack.naxp`) applied strictly against your own local vanilla `0009/*.paz` files with SHA-256 verification.
- **Non-Destructive In-Place Patcher:** Leaves `0009/0.pamt` and `meta/0.papgt` 100% byte-for-byte vanilla (zero manifest or signature integrity errors on boot). Replaces only exact-size byte slices inside `0009/*.paz`, saving every overwritten vanilla slice with SHA-256 verification into `0009/nax_beauty_backup.bin` and `0009/nax_beauty_state.json` for instant byte-for-byte uninstall.

## Requirements

- Windows 10 or Windows 11 (x64)
- Python 3.10+ with `numpy`, `opencv-python`, `pillow`, and `lz4`
- DirectXTex `texconv` (`winget install Microsoft.DirectXTex.Texconv`)

## Installation and Uninstall

Close Crimson Desert first, then run from the extracted release folder:

```powershell
# Install everything (4K face/body textures + hourglass skeleton proportions + custom 3D outfits & stiletto boots)
.\install.ps1 -GameDir "<Path to Crimson Desert>"

# Optional: install only custom 3D outfits & stiletto boots (fast, no texture encoding)
py .\src\nax_spousebeauty.py --game-dir "<Path to Crimson Desert>" --install --outfits-only

# Check status
py .\src\nax_spousebeauty.py --game-dir "<Path to Crimson Desert>" --status

# Uninstall (restores exact byte-for-byte vanilla 0009/*.paz archives)
.\uninstall.ps1 -GameDir "<Path to Crimson Desert>"
```

## Pairing with Nax-SpouseJobs

Install [Nax-SpouseJobs](https://github.com/Naxterra/CD-Spouse) (`Ctrl+F2` -> **Wardrobe**) to equip any of the custom outfits and boots live on your married spouse:
- **Tops:** `Heroine #204 (U)`, `Heroine #180 (U)`, `Heroine #205 (U)`, `Heroine #170 (U)`, `Heroine #184 (U)`, `Heroine #191 (U)`, `Heroine #161`, and `Heroine #162`.
- **Boots:** `Heroine #181` and `Heroine #182`.

## License

Licensed under the Nax Source-Available License 1.1. See `LICENSE` and `THIRD-PARTY-NOTICES.txt`.
