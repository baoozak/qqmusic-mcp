---
description: Run a strictly read-only QQ Music library health check (duplicates, same-title versions, empty playlists, unorganized liked songs).
---

Follow the `qqmusic-library-audit` skill without performing any write operations:
1. Call `qqmusic_status` and `qqmusic_analyze_library`.
2. Present a clear summary covering total playlists, unique songs, liked-song coverage, exact duplicate groups, same-title different-version groups, empty playlists, and unorganized liked songs.
3. Offer optional follow-up actions (drill-down comparison, smart-playlist sync, or organizing unorganized liked songs) without modifying QQ Music.
