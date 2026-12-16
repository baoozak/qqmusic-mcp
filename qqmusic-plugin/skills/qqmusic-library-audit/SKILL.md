---
name: qqmusic-library-audit
description: Run a strictly read-only health check on a QQ Music personal library to find duplicate songs, same-title different versions, empty playlists, unorganized liked songs, and playlist overlaps. Use when the user asks to analyze, audit, inspect, or compare QQ Music playlists ("音乐库体检", "检查重复歌曲", "查找空歌单", "对比歌单", "未整理的我喜欢").
license: MIT
compatibility: Requires the qqmusic-mcp MCP server on Windows 10/11, macOS, or Linux (local stdio or authenticated Streamable HTTP endpoint).
metadata:
  author: baoozak
  version: "1.1.0"
  category: music-library
---

# QQ Music Library Audit (Read-Only)

Perform a complete, non-destructive audit of the user's QQ Music playlists without calling any write or local-mutation tools.

## Recommended Sequence

1. **Verify session:** Call `qqmusic_status` to confirm authentication, total created playlists, and "我喜欢" song count.
2. **Run full overview:** Call `qqmusic_analyze_library` to get:
   - `playlist_count`, `custom_playlist_count`, `song_occurrence_count`, `unique_song_count`
   - `liked_song_count` and `unorganized_liked_count`
   - `duplicate_group_count` (exact same MID across multiple playlists; preview up to 100 groups)
   - `same_title_group_count` (same normalized title + singers with distinct MIDs, e.g., Live/Remix/reissue; preview up to 100 groups)
   - `empty_playlist_count` and `empty_playlists` (excluding `dirId = 201`)
3. **Drill down on demand (all strictly read-only):**
   - Full duplicate lists beyond the 100-group overview cap: `qqmusic_find_duplicates`
   - Empty playlists list: `qqmusic_find_empty_playlists`
   - Full metadata list of unorganized liked songs: `qqmusic_find_unorganized_songs`
   - Playlist inventory or full contents: `qqmusic_list_playlists` and `qqmusic_get_playlist(directory_id)`
   - Compare any two playlists (intersection, `only_left`, `only_right`): `qqmusic_compare_playlists(left_directory_id, right_directory_id)`

## Presentation Guidelines

- Reassure the user that no QQ Music playlists were modified.
- Present a concise summary table first (total playlists, unique songs, liked coverage rate, exact duplicates, same-title versions, empty playlists).
- Offer concrete next steps without executing them automatically (for example: organizing unorganized liked songs via `qqmusic-library-organizer`, merging overlapping playlists via `qqmusic-smart-playlists`, or deleting confirmed empty playlists).
