---
description: Preview and safely confirm a persistent rule-based QQ Music smart playlist sync.
---

Follow the `qqmusic-smart-playlists` skill:
1. Call `qqmusic_status` and `qqmusic_list_playlists` if the source `directory_id` is not yet known (`201` is allowed as a read-only source).
2. Confirm the target playlist name, `source_directory_id`, `SmartPlaylistRule` filters (`keyword`, `singer`, `album`, `min_duration_seconds`, `max_duration_seconds`, `limit`, `deduplicate`), and keep `remove_extraneous=false` unless the user explicitly requested pruning.
3. Call `qqmusic_preview_smart_playlist_sync` and present the additions, removals, counts, and `preview_sha256` without modifying QQ Music.
4. Wait for explicit user confirmation before checking/running `qqmusic_probe_write` and calling `qqmusic_apply_smart_playlist_sync(smart_playlist_id, preview_sha256)`.
