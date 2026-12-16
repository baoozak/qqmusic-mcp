---
name: qqmusic-smart-playlists
description: Create, preview, and sync persistent rule-based QQ Music smart playlists, merge or split playlists while preserving sources, and run safe playlist edits with write-probe verification. Use when the user asks to filter songs into a smart playlist, sync rules, merge/split playlists, or add/remove songs ("规则歌单", "智能歌单同步", "合并歌单", "拆分歌单", "批量加歌", "删除空歌单").
license: MIT
compatibility: Requires the qqmusic-mcp MCP server on Windows 10/11, macOS, or Linux (local stdio or authenticated Streamable HTTP endpoint).
metadata:
  author: baoozak
  version: "1.1.0"
  category: music-library
---

# QQ Music Smart Playlists & Safe Playlist Operations

Use this skill for rule-based playlist syncing, merging, splitting, and targeted playlist mutations.

## Safety Rules

- `directory_id = 201` ("我喜欢") can be used as a **source** (`source_directory_id = 201`), never as a write, removal, or deletion target.
- Every remote write requires `write_enabled: true`. Check `qqmusic_status` first; if disabled, run `qqmusic_probe_write` only after the user confirms they want to perform writes.
- Always prefer **preview-then-apply** (`qqmusic_preview_smart_playlist_sync` → user confirmation → `qqmusic_apply_smart_playlist_sync`) for rule playlists so users see the exact diff and can re-sync repeatedly.
- Keep `remove_extraneous = false` by default so manually added songs in the target playlist are preserved unless the user explicitly asks to prune non-matching tracks.

## 1. Persistent Smart Playlist Sync (Preferred)

1. Call `qqmusic_status` and (if the source playlist ID is unknown) `qqmusic_list_playlists`.
2. Build `SmartPlaylistRule`:
   - `keyword`: substring match across title + album + singers (0–100 chars)
   - `singer`: substring match against singer names (0–100 chars)
   - `album`: substring match against album name (0–200 chars)
   - `min_duration_seconds` / `max_duration_seconds`: optional integers `0..86400` (`min <= max`)
   - `limit`: `1..1000` (default `200`)
   - `deduplicate`: boolean (default `true`)
3. Call `qqmusic_preview_smart_playlist_sync(name, source_directory_id, rule, remove_extraneous=false)`.
   - This does **not** touch QQ Music.
   - Present `desired_count`, `current_count`, `add_count`, `remove_count`, sample songs, and `preview_sha256`.
   - Wait for explicit user confirmation.
4. Ensure `write_enabled: true` (run `qqmusic_probe_write` if needed), then call `qqmusic_apply_smart_playlist_sync(smart_playlist_id, preview_sha256)`.
   - If the source or target playlist changed after preview, the server rejects the stale hash; re-run preview and re-confirm with the user.

## 2. One-Off Smart Playlist, Merge, and Split

- **One-off rule creation:** Confirm target name and rule first, then call `qqmusic_create_smart_playlist(name, source_directory_id, rule)`.
- **Merge playlists (2–20 sources):** Confirm source IDs and new name, then call `qqmusic_merge_playlists(name, source_directory_ids)`. Deduplicates by MID and preserves all source playlists.
- **Split playlist (1–20 buckets):**
  1. Read the source playlist with `qqmusic_get_playlist(source_directory_id)`.
  2. Propose disjoint `SmartPlaylistBucket` groups (`name` 1–80 chars, unique; `song_mids` 1–1000 unique MIDs from source, no overlap across buckets) and show a preview to the user.
  3. After confirmation, call `qqmusic_split_playlist(source_directory_id, buckets)`. Source playlist is preserved.

## 3. Targeted Manual Edits

- **Create empty playlist:** `qqmusic_create_playlist(name)` (1–80 chars).
- **Add songs:** `qqmusic_add_songs(directory_id, songs)` — `1–20` unique `SongRecord` objects per call, each requiring a numeric `song_id`; verified by read-back. Chunk larger lists into batches of 20.
- **Remove songs (destructive):** Confirm exact songs and target playlist first, then call `qqmusic_remove_songs(directory_id, songs)` (`1–20` per call, verified by read-back).
- **Delete empty playlist (destructive):** Confirm target playlist first, then call `qqmusic_delete_playlist(directory_id)`. Non-empty playlists and `dirId = 201` are refused by the server.
