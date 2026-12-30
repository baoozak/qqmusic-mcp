---
name: qqmusic-library-organizer
description: Organize QQ Music Liked Songs ("我喜欢") into curated playlists using full or incremental snapshots, metadata enrichment, frozen SHA-256 plans, write-probe verification, and rollback. Use when the user asks to organize, classify, back up, or incrementally sort QQ Music Liked Songs ("整理我喜欢", "备份我喜欢", "增量整理", "按流派/语言/场景分类歌单").
license: MIT
compatibility: Requires the qqmusic-mcp MCP server on Windows 10/11, macOS, or Linux (local stdio or authenticated Streamable HTTP endpoint).
metadata:
  author: baoozak
  version: "1.1.0"
  category: music-library
---

# QQ Music Liked Songs Organizer

Follow this transactional workflow whenever organizing a user's QQ Music "我喜欢" (`directory_id = 201`). Consult `references/tools-reference.md` for exact tool schemas and validation limits.

## Non-Negotiable Safety Rules

1. **Never mutate "我喜欢" (`directory_id = 201`)** — it is strictly read-only.
2. **Never write before preview + user approval.** Stop after `qqmusic_preview_plan` and wait for explicit user confirmation before finalizing, probing, or applying.
3. **Never bypass `qqmusic_probe_write`.** If `qqmusic_status` reports `write_enabled: false`, run `qqmusic_probe_write` after user approval; if it fails, abort all writes.
4. **Enforce classification constraints:**
   - Custom categories: `1–29` items (system automatically appends `needs_review` / `"待整理"`, max `30` total).
   - Category `key`: `^[a-z0-9][a-z0-9_-]{0,39}$`; `name`: unique (case-insensitive), `1–80` chars.
   - Assignments: `1–200` per call; `1–3` unique target keys per song; `reason`: `1–300` chars.
   - Any song with `confidence < 0.65` **must** set `targets: ["needs_review"]` only.

## Workflow A: Full "我喜欢" Organization

1. **Check session & capabilities:** Call `qqmusic_status`. Confirm `authenticated: true` and `liked_found: true`.
2. **Back up "我喜欢":** Call `qqmusic_export_liked` to save local JSON/CSV snapshots and obtain `export_id`.
3. **Inspect summary & paginate:**
   - Call `qqmusic_get_export_summary(export_id)` for song count and top artists/albums.
   - Page through tracks with `qqmusic_get_export_page(export_id, page, page_size)` (`page_size` 1–200, default 100).
   - When genre, release year, language, Live/Remix/instrumental tags, or lyrics excerpts are needed for accurate classification, call `qqmusic_enrich_export_page(export_id, page, page_size<=50, include_lyrics=false)` (results cached locally for 30 days; only set `include_lyrics=true` for ambiguous tracks).
4. **Create draft plan & taxonomy:**
   - Call `qqmusic_create_plan(export_id)` to get `plan_id`.
   - Call `qqmusic_set_taxonomy(plan_id, items)` with clear categories (language, genre, era, mood, scene, or artist). Remember that calling `qqmusic_set_taxonomy` resets existing assignments on the draft.
5. **Assign every song:** Submit batches of `<= 200` via `qqmusic_upsert_assignments(plan_id, assignments)`. Cover **100%** of songs in the export (`qqmusic_finalize_plan` requires zero unassigned songs); put uncertain songs in `needs_review`.
6. **Preview & pause for confirmation:** Call `qqmusic_preview_plan(plan_id)`. Present:
   - Total songs, assigned coverage, and `needs_review` count.
   - Target playlist names and song counts, plus sample rationales.
   - Local preview output path (`preview.json`, `preview.csv`, `preview.md`).
   - **Stop here and ask for explicit user confirmation.**
7. **Adjust if requested:** Edit the draft directly, or if already finalized, call `qqmusic_revise_plan(plan_id)` to create a new editable revision.
8. **Freeze & probe:** After explicit approval:
   - Call `qqmusic_finalize_plan(plan_id)` to lock the plan and compute its SHA-256.
   - If `write_enabled` is `false`, call `qqmusic_probe_write()` to verify create → add → read → remove → delete on a temporary playlist.
9. **Apply plan:** Call `qqmusic_apply_plan(plan_id)`. Report `run_id`, `created_playlists`, `added_songs`, and `log_path`. Note: if multiple existing playlists share the exact target name, the server stops safely instead of guessing.
10. **Rollback if needed:** If the user wants to undo that run, call `qqmusic_rollback_run(run_id)`. Explain clearly that rollback only removes songs recorded as added in that `run_id` (and deletes newly created playlists only if empty) and never touches "我喜欢".

## Workflow B: Incremental Organization (Newly Liked Songs Only)

1. Call `qqmusic_status`, then `qqmusic_prepare_incremental_organization(baseline_export_id=null)`.
2. Inspect the result:
   - If `baseline_initialized: true`: inform the user that a baseline full snapshot has been saved; future runs will isolate newly liked songs.
   - If `incremental_export_id` is `null`: report that no newly liked songs need organization (and mention any `removed_count` as read-only information).
   - If `incremental_export_id` is returned: enrich pages with `qqmusic_enrich_export_page` as needed, then run Steps 4–10 of Workflow A using `incremental_export_id` (reusing the user's existing playlist names so `qqmusic_apply_plan` appends cleanly to existing playlists).
