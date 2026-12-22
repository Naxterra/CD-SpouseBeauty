# Changelog

All notable changes to `Nax-SpouseBeauty` are documented in this file.

## [1.0.0] - 2026-12-22

### Added
- Added photorealistic 4K adult female face diffuse, normal, and specular texture enhancement using highlight-safe DSLR tonal curves and CIELAB frequency separation while preserving unique NPC facial sculpts, skin tints, hairstyles, and makeup.
- Added 4K female body diffuse, normal, and specular skin cleanup across torso and neckline maps.
- Added idempotent adult female `2_phw` `.pabc` skeleton proportion adjustments with natural hourglass lower-body proportions and moderated bust scales that never double-stack across reinstalls.
- Added a lossless `.pac` mesh parser/serializer and glTF 2.0 (`.glb`) export/import pipeline with `max_uncompressed_size` safety enforcement and append-`.paz` fallback.
- Added a non-destructive in-place `.paz` patcher with SHA-256 backup verification, pre-flight `.paz` lock checking, game-update stale backup protection, and instant byte-for-byte uninstall.
- Licensed under the Nax Source-Available License 1.1.
