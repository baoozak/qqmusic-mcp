---
description: Check QQ Music MCP session authentication, playlist overview, and write-probe status (read-only).
---

Call `qqmusic_status` and `qqmusic_list_playlists` (strictly read-only).
Summarize:
1. Authentication status and masked account hint.
2. Whether "我喜欢" (`directory_id = 201`) is accessible and its track count.
3. Total number of self-created playlists.
4. Current `write_enabled` capability state and detail (do **not** run `qqmusic_probe_write` unless the user explicitly asks to enable writes).
