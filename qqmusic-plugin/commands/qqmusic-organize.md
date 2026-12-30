---
description: Guide a safe full or incremental organization of QQ Music Liked Songs ("我喜欢") with preview before any write.
---

Follow the `qqmusic-library-organizer` skill strictly:
1. Call `qqmusic_status`.
2. Ask or infer whether the user wants a **full** backup (`qqmusic_export_liked`) or **incremental** organization (`qqmusic_prepare_incremental_organization`) of newly liked songs.
3. Inspect the export summary and pages (enriching metadata with `qqmusic_enrich_export_page` when helpful, `page_size <= 50`).
4. Build a draft plan (`qqmusic_create_plan` -> `qqmusic_set_taxonomy` -> `qqmusic_upsert_assignments`), ensuring every song is covered and any song with `confidence < 0.65` targets `["needs_review"]` only.
5. Call `qqmusic_preview_plan` and **stop** to present the full preview and wait for explicit user approval before running `qqmusic_finalize_plan`, `qqmusic_probe_write`, or `qqmusic_apply_plan`.
6. Never modify "我喜欢" (`directory_id = 201`).
