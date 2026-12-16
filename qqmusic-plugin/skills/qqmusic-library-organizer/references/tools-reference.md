# QQ Music MCP — Complete 38-Tool Reference

Source of truth: `src/qqmusic_organizer/server.py`, `models.py`, `organizer.py`, and `qqmusic.py` (`qqmusic-mcp` v1.1.0).

## Tool Annotations Legend

- `read_only`: `readOnlyHint=true, destructiveHint=false, idempotentHint=true`
- `local_change`: `readOnlyHint=false, destructiveHint=false, idempotentHint=false` (writes only to the local data dir: `%LOCALAPPDATA%\QQMusicOrganizer` on Windows, `~/Library/Application Support/QQMusicOrganizer` on macOS, `${XDG_DATA_HOME:-~/.local/share}/qqmusic-organizer` on Linux)
- `remote_add`: `readOnlyHint=false, destructiveHint=false, idempotentHint=false` (remote QQ Music additive writes; requires write probe)
- `remote_delete`: `readOnlyHint=false, destructiveHint=true, idempotentHint=false` (remote QQ Music removals/deletions; requires explicit user confirmation)

## 1. Authentication & Cloud VM Session (4 tools)

| Tool | Annotation | Parameters | Notes & Constraints |
| :--- | :--- | :--- | :--- |
| `qqmusic_login_qr_start` | `local_change` | `method: "qq" \| "wechat" = "qq"`, `timeout_seconds: int = 180`, `proxy: str \| null = null` | Starts pure-HTTP QR login via `httpx` (QQ `ptlogin2` or WeChat `qrconnect`, **no Chromium needed**; automatically honors `QQMUSIC_PROXY` / `HTTPS_PROXY` / `HTTP_PROXY` / `ALL_PROXY` / `NO_PROXY`); saves QR image to `qr_image_path` and returns metadata (`TextContent`) + inline QR image (`ImageContent`). |
| `qqmusic_login_qr_status` | `read_only` | `login_id: str \| null = null`, `wait_seconds: int = 20` | Waits `0..60` seconds for phone scan completion; validates, saves encrypted session, deletes temp QR PNG, and hot-activates the running MCP server without restart. |
| `qqmusic_login_with_cookie` | `local_change` | `cookie: str`, `persist: bool = true` | Validates a QQ Music Cookie, optionally stores it encrypted, and hot-activates the session. Never echoes or logs the raw Cookie. |
| `qqmusic_logout` | `local_change` | none | Cancels any pending QR login, removes the encrypted session cache, and clears the in-memory session. |

## 2. General Playlist Operations (7 tools)

| Tool | Annotation | Parameters | Notes & Constraints |
| :--- | :--- | :--- | :--- |
| `qqmusic_status` | `read_only` | none | Returns `authenticated`, `account_hint`, `liked_found`, `liked_song_count`, `created_playlist_count`, `write_enabled`, `write_capability_detail`. |
| `qqmusic_list_playlists` | `read_only` | none | Lists all self-created playlists plus read-only "我喜欢" (`directory_id=201`). |
| `qqmusic_get_playlist` | `read_only` | `directory_id: int` | Reads playlist metadata and all `SongRecord` items (`201` allowed). |
| `qqmusic_create_playlist` | `remote_add` | `name: str` | Name 1–80 chars. Requires `write_enabled`. Logs local operation. |
| `qqmusic_add_songs` | `remote_add` | `directory_id: int`, `songs: list[SongRecord]` | 1–20 unique songs with numeric `song_id`. Refuses `201`. Verifies via read-back. |
| `qqmusic_remove_songs` | `remote_delete` | `directory_id: int`, `songs: list[SongRecord]` | 1–20 unique songs with numeric `song_id`. Refuses `201`. Verifies via read-back. |
| `qqmusic_delete_playlist` | `remote_delete` | `directory_id: int` | Refuses `201` and non-empty playlists. Verifies deletion via second read. |

## 3. Library Analysis (5 tools)

| Tool | Annotation | Parameters | Notes & Constraints |
| :--- | :--- | :--- | :--- |
| `qqmusic_analyze_library` | `read_only` | none | Full snapshot summary: counts, duplicates (first 100), same-title groups (first 100), empty playlists, unorganized liked MIDs (first 200). |
| `qqmusic_find_duplicates` | `read_only` | none | Full list of exact MID duplicates across playlists + same-title/singer multi-MID groups. |
| `qqmusic_find_empty_playlists` | `read_only` | none | Lists empty self-created playlists (excludes `201`). |
| `qqmusic_find_unorganized_songs` | `read_only` | none | Lists full `SongRecord` objects from `201` absent from all custom playlists. |
| `qqmusic_compare_playlists` | `read_only` | `left_directory_id: int`, `right_directory_id: int` | Returns `intersection_count`, `only_left`, and `only_right`. |

## 4. Smart Playlists & Transformations (5 tools)

| Tool | Annotation | Parameters | Notes & Constraints |
| :--- | :--- | :--- | :--- |
| `qqmusic_create_smart_playlist` | `remote_add` | `name: str`, `source_directory_id: int`, `rule: SmartPlaylistRule` | One-off creation from source (`201` allowed as source). Errors if 0 matches. |
| `qqmusic_preview_smart_playlist_sync` | `local_change` | `name: str`, `source_directory_id: int`, `rule: SmartPlaylistRule`, `remove_extraneous: bool = false` | Saves rule locally, diffs against unique matching target playlist (refuses duplicate names & `201`), returns `smart_playlist_id`, `preview_sha256`, `add_songs` (up to 200 shown), `remove_songs` (up to 200 shown). |
| `qqmusic_apply_smart_playlist_sync` | `remote_delete` | `smart_playlist_id: str`, `preview_sha256: str` | Recomputes preview; fails closed if SHA-256 differs. Creates target if missing, applies adds/removals in verified 20-song batches. |
| `qqmusic_merge_playlists` | `remote_add` | `name: str`, `source_directory_ids: list[int]` | Merges 2–20 playlists into a new deduplicated playlist; sources preserved. |
| `qqmusic_split_playlist` | `remote_add` | `source_directory_id: int`, `buckets: list[SmartPlaylistBucket]` | Splits 1 source into 1–20 disjoint buckets (unique names, non-overlapping MIDs from source); source preserved. |

## 5. Search & Track Metadata (4 tools)

| Tool | Annotation | Parameters | Notes & Constraints |
| :--- | :--- | :--- | :--- |
| `qqmusic_search` | `read_only` | `query: str`, `page: int = 1`, `page_size: int = 20` | `query` 1–100 chars, `page >= 1`, `page_size` 1–50. |
| `qqmusic_get_song_detail` | `read_only` | `mid: str` | `mid` matches `[0-9A-Za-z]{1,128}`. Returns upstream `track_info`. |
| `qqmusic_get_lyrics` | `read_only` | `mid: str` | `mid` matches `[0-9A-Za-z]{1,128}`. Returns `{"mid", "lyric"}`. |
| `qqmusic_enrich_export_page` | `local_change` | `export_id: str`, `page: int = 1`, `page_size: int = 20`, `include_lyrics: bool = false`, `force_refresh: bool = false` | Max `page_size=50`, concurrency 5, cached 30 days by hashed MID. Optional timestamp-stripped lyrics excerpt `<= 1200` chars. |

## 6. Liked-Songs Organization Workflow (13 tools)

| Tool | Annotation | Parameters | Notes & Constraints |
| :--- | :--- | :--- | :--- |
| `qqmusic_export_liked` | `local_change` | none | Exports full "我喜欢" to local JSON, CSV, and summary; verifies song count completeness. |
| `qqmusic_prepare_incremental_organization` | `local_change` | `baseline_export_id: str \| null = null` | Saves current full snapshot and diffs against latest full export (or given full baseline). First run initializes baseline; subsequent runs create `incremental_export_id` for additions only. |
| `qqmusic_get_export_summary` | `read_only` | `export_id: str` | Returns `count`, top 30 singers, top 30 albums. |
| `qqmusic_get_export_page` | `read_only` | `export_id: str`, `page: int = 1`, `page_size: int = 100` | `page >= 1`, `page_size` 1–200. |
| `qqmusic_create_plan` | `local_change` | `export_id: str` | Creates draft plan with automatic `needs_review` ("待整理"). |
| `qqmusic_set_taxonomy` | `local_change` | `plan_id: str`, `items: list[TaxonomyItem]` | 1–29 custom categories + automatic `needs_review` (2–30 total). Draft only; clears existing assignments. |
| `qqmusic_upsert_assignments` | `local_change` | `plan_id: str`, `assignments: list[Assignment]` | 1–200 items/call, draft only, all `song_mid` must exist in source export. |
| `qqmusic_preview_plan` | `read_only` | `plan_id: str` | Returns coverage, counts, `needs_review`; writes local `preview.json`/`preview.csv`/`preview.md`. |
| `qqmusic_finalize_plan` | `local_change` | `plan_id: str` | Draft only; requires 100% coverage; freezes status and calculates canonical SHA-256. |
| `qqmusic_revise_plan` | `local_change` | `plan_id: str` | Creates new editable draft (`revision + 1`) from a finalized plan. |
| `qqmusic_probe_write` | `remote_add` | none | Cleans empty stale `AI整理-接口测试-*` playlists, tests create → add → read → remove → delete, updates `capabilities.json`. |
| `qqmusic_apply_plan` | `remote_add` | `plan_id: str` | Finalized plan + SHA-256 verification + `write_enabled` required. Creates or uniquely reuses target playlists (refuses duplicate names & `201`), writes verified 20-song batches, returns `run_id`. |
| `qqmusic_rollback_run` | `remote_delete` | `run_id: str` | Rolls back `completed` or `failed` run: removes only run-added songs and deletes newly created playlists only if empty afterward. Never touches `201`. |

## Core Data Models (`extra="forbid"`)

- **`SongRecord`**: `mid` (str 1..128), `song_id` (int | null, required for add/remove), `song_type` (int >= 0, default 0), `name` (str 1..500), `singers` (list[str], max 30), `album` (str <= 500), `album_mid` (str <= 128), `duration_seconds` (int 0..86400).
- **`SmartPlaylistRule`**: `keyword` (<=100), `singer` (<=100), `album` (<=200), `min_duration_seconds` (0..86400 | null), `max_duration_seconds` (0..86400 | null), `limit` (1..1000, default 200), `deduplicate` (bool, default true).
- **`SmartPlaylistBucket`**: `name` (1..80), `song_mids` (1..1000 unique strings).
- **`TaxonomyItem`**: `key` (`^[a-z0-9][a-z0-9_-]{0,39}$`), `name` (1..80), `description` (<=500).
- **`Assignment`**: `song_mid` (1..128), `targets` (1..3 unique keys), `confidence` (0..1; `< 0.65` requires `["needs_review"]`), `reason` (1..300).
