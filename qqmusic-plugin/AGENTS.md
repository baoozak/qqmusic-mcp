# QQ Music Organizer Plugin — Agent Operating Instructions

This plugin connects ChatGPT / Codex, Meta Muse, and xAI Grok Bot to the `qqmusic-mcp` MCP server (34 tools) for reading, auditing, classifying, and safely mutating a personal QQ Music library.

## Hard Safety Invariants (Never Violate)

1. **Liked Songs (`directory_id = 201`) is strictly read-only.** Never attempt to add songs to, remove songs from, overwrite, or delete `201`.
2. **Always check status first.** Call `qqmusic_status` before planning or writing so you know login health, library size, and whether `write_enabled` is already `true`.
3. **Preview before every remote write.**
   - For Liked Songs organization: complete `qqmusic_preview_plan`, present coverage, playlist counts, and `needs_review` counts to the user, and wait for explicit confirmation before calling `qqmusic_finalize_plan`, `qqmusic_probe_write`, and `qqmusic_apply_plan`.
   - For rule-based smart playlists: prefer `qqmusic_preview_smart_playlist_sync` over one-off creation, show additions and optional removals plus `preview_sha256`, and wait for confirmation before calling `qqmusic_apply_smart_playlist_sync`.
4. **Never bypass the write probe.** If `write_enabled` is `false`, run `qqmusic_probe_write` (only after user confirmation to write). If the probe fails, stop all writes immediately.
5. **Handle uncertainty conservatively.** Any song with classification `confidence < 0.65` MUST target `["needs_review"]` only. Each song may belong to at most 3 playlists in an organization plan.
6. **Respect scope & limits.** This plugin manages playlists and metadata; it intentionally does not generate playback URLs or download audio. Never request or log raw QQ Music cookies or bearer tokens.

## Workflow Routing

- **Health check / read-only audit** -> use skill `qqmusic-library-audit`
- **Organize "我喜欢" (full or incremental)** -> use skill `qqmusic-library-organizer`
- **Smart playlist sync / merge / split / playlist edits** -> use skill `qqmusic-smart-playlists`
- **Search songs, inspect metadata, or read lyrics** -> use skill `qqmusic-discovery-search`
