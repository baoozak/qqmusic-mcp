---
name: qqmusic-discovery-search
description: Search QQ Music songs by title, artist, or album, inspect full track metadata, read available lyrics, and optionally add confirmed songs to self-created playlists. Use when the user asks to search songs, check versions, view track info or lyrics ("搜歌", "查歌曲详情", "查歌词", "找不同版本", "把搜到的歌加入歌单").
license: MIT
compatibility: Requires the qqmusic-mcp MCP server on Windows 10/11, macOS, or Linux (local stdio or authenticated Streamable HTTP endpoint).
metadata:
  author: baoozak
  version: "1.1.0"
  category: music-library
---

# QQ Music Search, Track Details & Lyrics

Use this skill for catalog lookup and optional playlist curation.

## Scope Boundary

- This MCP server **does not** provide playback URLs or audio downloads. If the user asks to play or download audio, explain that this plugin focuses on library management and metadata, and suggest pairing it with a music player or playback-focused tool.

## Workflow

1. **Search songs:** Call `qqmusic_search(query, page=1, page_size=20)`.
   - `query`: 1–100 characters; `page >= 1`; `page_size`: 1–50.
   - Present candidate matches clearly (title, singers, album, duration, `mid`, `song_id`) so the user can distinguish studio, Live, Remix, or reissue versions.
2. **Inspect full track details:** Call `qqmusic_get_song_detail(mid)` (`mid` must match `[0-9A-Za-z]{1,128}`) to inspect release date, language, genre, subtitle/version, album info, and track metadata.
3. **Fetch lyrics when requested:** Call `qqmusic_get_lyrics(mid)`. Availability depends on QQ Music copyright and upstream response.
4. **Optional — add confirmed songs to a self-created playlist:**
   - Verify target `directory_id` via `qqmusic_list_playlists` (never `201`).
   - Confirm songs and destination with the user.
   - Check `qqmusic_status` (`write_enabled: true`, or run `qqmusic_probe_write` after confirmation).
   - Call `qqmusic_add_songs(directory_id, songs)` in batches of `1–20` using the `SongRecord` objects returned by search (preserving numeric `song_id` and `song_type`).
