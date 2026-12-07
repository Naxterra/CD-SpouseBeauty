# Nax-SpouseBeauty Safety Checklist

Every item in this checklist defines a non-negotiable invariant that Nax-SpouseBeauty must never violate. Release reports must mark each item as verified by `file::test_name` or as `NOT VERIFIED`.

1. Never overwrite or modify any game `.paz`, `.pamt`, or `meta/*` file without first creating and verifying an intact vanilla backup of every modified region or file.
2. Never leave the game's VFS in a half-patched or corrupted state if patching fails midway; rollback must restore exact original bytes on any I/O or validation error.
3. Never corrupt `0.pamt` string tables, folder indices, file record counts, `paz_size`, or `paz_hash` headers; every patched `.pamt` must round-trip parse cleanly and match on-disk `.paz` file sizes.
4. Never break `meta/0.pathc` texture header cache synchronization when replacing a `.dds` texture with a different resolution, mipmap count, or DXGI format.
5. Never write unaligned entries into `.paz` archives; all appended or replaced blocks must respect the archive's required 16-byte alignment and exact `csz`/`usz` fields.
6. Never overwrite male (`1_phm`, `1_nhm`), child, monster, or non-target assets when applying female texture or proportion upgrades.
7. Never erase or overwrite individual NPC facial identity, hairstyle, or skin-tone tint across female NPCs; shared texture upgrades and body proportion adjustments must preserve per-NPC uniqueness.
8. Never ship broken DDS headers, missing mipmaps, wrong sRGB/linear DXGI formats (such as sRGB on normal maps or linear on albedo maps), or mismatched normal-map channel packing (BC5/BC7).
9. Never fail to restore exact byte-for-byte vanilla files when running the uninstaller / revert command.
10. Never leak personal names, local absolute paths, credentials, or AI-session artifacts into committed files or release archives.
