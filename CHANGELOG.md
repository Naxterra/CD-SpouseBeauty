# Changelog

All notable changes to `Nax-SpouseBeauty` are documented in this file.

## [2.1.1] - 2026-12-25

### Fixed
- Rebuilt `assets/textures_pack.naxp`, `assets/body_pack.naxp`, and `assets/outfits_pack.naxp` from 100% pristine Steam-verified vanilla `0009/*.paz` files, fixing the `Vanilla SHA-256 mismatch for character/texture/cd_phw_00_head_0001_sp.dds` error reported on clean vanilla installs in `v2.1.0`.
- Verified live clean-slate strict installation of all 292/292 assets on pristine Steam vanilla Crimson Desert with zero mismatches and zero modifications to `0009/0.pamt`.

### Added
- Added a **"Skip individual files modified by other mods"** compatibility checkbox (enabled by default in `Nax-SpouseBeauty.exe`, plus `--skip-conflicts` CLI flag) so players running other `.paz` mods (such as Female Kliff or skin packs) can install all non-conflicting assets cleanly while skipping modified overlapping files.

## [2.1.0] - 2026-12-24

### Added
- Added a standalone, zero-dependency Dark-Mode Windows GUI installer (`Nax-SpouseBeauty.exe`, native C++20 Win32 x64, statically linked) so players can double-click to install or uninstall with zero Python, zero PowerShell, zero Blender, and zero `texconv` required.
- Auto-detects Crimson Desert from Steam registry and `libraryfolders.vdf` (with a Browse folder button), lets players toggle **4K Face & Body Textures**, **Hourglass Body Proportions**, and **Custom 3D Witch & Heroine Outfits + Stiletto Boots** independently, and restores exact byte-for-byte vanilla `.paz` archives on uninstall.
- Added pre-built SHA-256-verified XOR-delta packs for all three components (`assets/textures_pack.naxp`, `assets/body_pack.naxp`, and `assets/outfits_pack.naxp`), installing all 292 verified assets in seconds while redistributing zero raw game files.

## [2.0.0] - 2026-12-24

### Added
- Added 6 custom 3D tailored Witch and Heroine outfits (`Heroine #204 (U)`, `Heroine #180 (U)`, `Heroine #205 (U)`, `Heroine #170 (U)`, `Heroine #184 (U)`, and `Heroine #191 (U)`), 2 full-body `NoShrink0` armored-pauldron and cravat variants (`Heroine #161` and `Heroine #162`), and native `slot=49162` thigh-high stiletto boots (`Heroine #181` and `Heroine #182`).
- Added an exact-size SHA-256-verified XOR-delta outfit pack engine (`src/outfit_patcher.py`, `assets/outfits_pack.naxp`) that patches all 80 custom outfit, prefab, and texture entries in-place without redistributing any raw game assets or requiring Blender on the user's PC.
- Added `--outfits-only` and `--no-outfits` CLI flags to `src/nax_spousebeauty.py`.

### Fixed
- Preserved exact 128-byte Pearl Abyss DDS headers and lossless `flags=0x1` per-mip LZ4 Mip 0 compression across all custom outfit textures to eliminate vanilla texture and gloss bleed.
- Calibrated all Obsidian Black and Oxblood-Crimson velvet and dark leather materials for harsh direct sunlight with strictly non-metallic matte cloth PBR (`M=0, G=8`).
- Verified zero breast, sleeve, and wide-stance thigh penetration across rest, idle, walking stride, and breast deflection poses while keeping 100% real Pearl Abyss BC5U normal maps and 93-bone 6-influence rigging.

## [1.0.0] - 2026-12-22

### Added
- Initial public release with 205 highlight-safe DSLR 4K adult female face and body skin textures, 7 idempotent adult female hourglass `.pabc` skeleton variations, lossless `.pac`/`.glb` mesh pipeline, and exact-size in-place `.paz` patcher with SHA-256 rollback.
