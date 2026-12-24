# Nax-SpouseBeauty

Photorealistic 4K female skin, face, normal-map, hourglass proportion, and custom 3D Witch and Heroine outfit overhaul for Crimson Desert. Designed as a standalone companion to Nax-SpouseJobs, it upgrades adult female NPCs, spouse candidates, and named witches while preserving every character's individual face sculpt, hairstyle, skin tone, and custom makeup.

## Installation (Players - One-Click Windows App)

No Python, no PowerShell, no Blender, and no external tools are required.

1. Close Crimson Desert completely.
2. Download and extract `Nax-SpouseBeauty-v2.1.0.zip` to any folder.
3. Double-click **`Nax-SpouseBeauty.exe`**.
4. The installer automatically detects your Crimson Desert Steam folder (or click **Browse...** to pick it manually).
5. Check the components you want to install (all 3 are enabled by default):
   - **4K Photorealistic Face & Body Textures** (205 face/body diffuse, normal, and specular maps)
   - **Hourglass Body Proportions** (7 adult female `.pabc` skeleton profiles)
   - **Custom 3D Witch & Heroine Outfits + Stiletto Boots** (80 outfit, prefab, and boot assets)
6. Click **Install Selected** and wait a few seconds for the progress bar to reach 100%.
7. To uninstall at any time, double-click **`Nax-SpouseBeauty.exe`** and click **Uninstall (Restore Vanilla)** to restore exact byte-for-byte vanilla game archives.

## What It Changes

- **Custom 3D Witch and Heroine Outfits (8 Wardrobe Slots + Stiletto Boots):** Installs 6 custom 3D tailored sorceress dresses and two-piece sets (`Heroine #204 (U)` Crimson Velvet Corset Dress, `Heroine #180 (U)` Obsidian Velvet Corset Dress, `Heroine #205 (U)` Crimson Shadow Sorceress, `Heroine #170 (U)` Obsidian Sovereign Battlemage, `Heroine #184 (U)` Obsidian Deep-V Laced Bodice + Wavy Mini-Skirt, and `Heroine #191 (U)` Oxblood-Crimson Deep-V Laced Bodice + Wavy Mini-Skirt), 2 armored-pauldron and cravat variants (`Heroine #161` and `Heroine #162` with full-body `NoShrink0`), and native `slot=49162` thigh-high stiletto boots (`Heroine #181` and `Heroine #182`). All custom outfits keep 100% real Pearl Abyss BC5U normal maps, 93-bone 6-influence rigging, and daylight-calibrated matte velvet and dark leather PBR.
- **Photorealistic 4K Female Face Textures (`4096x2048` DXT1 with full mipmaps):** Removes vanilla red spider-veins, rosacea webs, muddy grime blotches, and bruised under-eye shadows using highlight-safe DSLR tonal curves and CIELAB frequency separation, while keeping eyes, eyebrows, eyelashes, nostrils, and custom makeup razor-sharp. Adds subtle organic 4K skin micro-pore detail so skin looks natural instead of waxy.
- **Refined 4K Female Face Normal Maps (`2048x4096` BC5U with full mipmaps):** Softens harsh vanilla under-eye bags, chapped lip cracks, and coarse orange-peel pore noise while preserving crisp eyelid folds, brows, and delicate 4K micro-pore lighting response.
- **Upgraded 4K Female Body Skin Textures (`4096x4096` DXT1/BC5U):** Cleans mottled body skin blotches and DXT1 banding across the torso and neckline with balanced specular maps.
- **Idempotent Adult Female Skeleton Proportions (`.pabc`):** Applies natural hourglass lower-body and moderated bust proportion adjustments to adult female `2_phw` skeleton profiles while keeping reinstalls idempotent and never double-stacking scales.
- **Zero Raw Game Assets Distributed:** All textures, body proportions, and custom 3D outfits are shipped as SHA-256-verified XOR-delta packs (`assets/textures_pack.naxp`, `assets/body_pack.naxp`, and `assets/outfits_pack.naxp`) applied strictly against your own local vanilla `0009/*.paz` files.
- **Non-Destructive In-Place Patcher:** Leaves `0009/0.pamt` and `meta/0.papgt` 100% byte-for-byte vanilla (zero manifest or signature integrity errors on boot). Replaces only exact-size byte slices inside `0009/*.paz`, saving every overwritten vanilla slice with SHA-256 verification into `0009/nax_beauty_backup.bin` and `0009/nax_beauty_state.json` for instant byte-for-byte uninstall.

## Pairing with Nax-SpouseJobs

Install [Nax-SpouseJobs](https://github.com/Naxterra/CD-Spouse) (`Ctrl+F2` -> **Wardrobe**) to equip any of the custom outfits and boots live on your married spouse:
- **Tops:** `Heroine #204 (U)`, `Heroine #180 (U)`, `Heroine #205 (U)`, `Heroine #170 (U)`, `Heroine #184 (U)`, `Heroine #191 (U)`, `Heroine #161`, and `Heroine #162`.
- **Boots:** `Heroine #181` and `Heroine #182`.

## For Modders / Building from Source

The C++20 native installer lives under `installer/` (`installer/build.ps1` compiles `build/Nax-SpouseBeauty.exe` with MSVC x64 `/MT`, zero external DLLs). The Python asset generation and `.pac`/`.glb` mesh tools live under `src/`.

## License

Licensed under the Nax Source-Available License 1.1. See `LICENSE` and `THIRD-PARTY-NOTICES.txt`.
