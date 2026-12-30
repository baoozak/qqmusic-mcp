# Security Policy

## Supported versions

Security fixes are applied to the latest release.

## Reporting a vulnerability

Do not open a public issue for a vulnerability involving authentication,
Cookie handling, arbitrary file access, or unintended QQ Music writes. Use the
repository owner's private security-reporting channel instead. Include the
affected version, reproduction steps, and expected impact. Never include a
real QQ Music Cookie or MCP bearer token.

## Local security model

- The MCP binds HTTP mode to `127.0.0.1` only and requires a bearer token.
- Standard stdio mode does not expose a network port.
- QQ Music login Cookies are protected with OS-native secret storage: Windows DPAPI on Windows, macOS Keychain (`/usr/bin/security -i` via stdin, never passing secrets in argv) on macOS, and Freedesktop Secret Service (`secret-tool` via stdin) on Linux. When an OS keyring is unavailable (such as headless Linux or SSH), the session falls back to an AES-256-GCM encrypted file with `0o600` permissions (the co-located `.session.cache.key` prevents plaintext storage on disk; set `QQMUSIC_SESSION_KEY` for external key separation).
- Cookies and bearer tokens are excluded from logs and MCP responses.
- The Windows (`install.ps1`) and macOS/Linux (`install.sh`) installers download wheels only from this repository's latest GitHub Release and verify the accompanying SHA-256 before installation.
- Headless QR-code login (`qqmusic_login_qr_start` / `qqmusic-mcp login --qr`) writes the temporary QR PNG with `0o600` permissions on POSIX and deletes it automatically once login succeeds, expires, fails, or is cancelled.
- Non-interactive cloud authentication (`QQMUSIC_COOKIE`, `QQMUSIC_COOKIE_FILE`, and CLI `--cookie-stdin` / `--cookie-env` / `--manual-cookie`) validates cookies before activating or encrypting them and never writes raw cookies to logs or MCP responses. No MCP tool accepts a raw Cookie string, keeping credentials out of LLM chat histories.
- Browser login is validated against QQ Music before the encrypted session is saved; the installer never receives or prints the Cookie.
- A write probe must succeed before a plan can be applied.
- Finalized plans are integrity checked with SHA-256.
- Smart-playlist synchronization recomputes and verifies the preview SHA-256
  before writing; any source or target change requires a new preview.
- The liked playlist (`dirId=201`) is never a write or delete target.
- Writes use batches of at most 20 songs and are read back for verification.
- Generic playlist writes create a local operation log; deleting a playlist also
  requires it to be empty and is confirmed by a second playlist read.
- Enriched song metadata and optional lyric excerpts are cached only in the
  local application-data directory. Cache filenames use hashed song MIDs.

This project uses unofficial QQ Music web APIs. Treat every upstream response
as untrusted and stop writes if its shape changes.
