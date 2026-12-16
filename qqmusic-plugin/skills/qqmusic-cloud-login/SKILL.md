---
name: qqmusic-cloud-login
description: Authenticate QQ Music inside headless cloud VMs (Grok Bot, ChatGPT Dots, Meta Muse, SSH/Linux containers) by generating a scannable QQ or WeChat QR code image right in chat, polling login completion, or importing a Cookie securely. Use whenever qqmusic_status reports authenticated=false or the user asks to log in on a cloud VM ("云电脑登录", "扫码登录QQ音乐", "无法登录", "QQ登录", "微信登录", "Cookie登录", "重新登录").
license: MIT
compatibility: Requires the qqmusic-mcp MCP server on Windows 10/11, macOS, or Linux (including headless cloud VMs).
metadata:
  author: baoozak
  version: "1.1.0"
  category: music-library
---

# QQ Music Cloud VM & Headless Login

Use this skill whenever `qqmusic_status` returns `authenticated: false` or the user asks to log in / re-authenticate QQ Music inside a cloud agent VM (**Grok Bot**, **ChatGPT Dots**, **Meta Muse**, or any headless Linux environment).

## Default Workflow: In-Chat QR Code Scan (Preferred — No Cookie Copying Needed)

1. **Check current state:** Call `qqmusic_status`. If `authenticated: true`, no login is needed.
2. **Start headless QR login:** Ask whether the user prefers **QQ** (default) or **WeChat** if unclear, or default to `"qq"` and call:
   - `qqmusic_login_qr_start(method="qq", timeout_seconds=180)` (or `method="wechat"`, and optional `proxy="http://..."` if the VM proxy isn't exported in env).
   - Playwright automatically inherits `QQMUSIC_PROXY`, `HTTPS_PROXY`, `HTTP_PROXY`, `ALL_PROXY`, and `NO_PROXY` (including authenticated proxies and `socks5h://`), disables QUIC when proxying, and saves the QR image to `qr_image_path` while returning the inline image.
   - If the cloud VM uses a TLS-inspecting HTTPS proxy without `SSL_CERT_FILE` set, advise setting `QQMUSIC_IGNORE_HTTPS_ERRORS=1`.
3. **Present the QR code to the user:**
   - Display/send the returned QR code image directly in chat (or attach the file at `qr_image_path` if your platform sends images from disk).
   - Tell the user to scan and confirm on their phone with QQ or WeChat, and note how many seconds remain (`expires_in_seconds`).
4. **Wait for scan & verify:**
   - Call `qqmusic_login_qr_status(login_id="<id>", wait_seconds=25)` (repeat a few times or once the user confirms they scanned).
   - As soon as `status == "authenticated"`, the session is validated, encrypted on disk, and hot-loaded into the running MCP server — **no MCP restart is needed**. Immediately continue with the user's music task.
   - If `status == "expired"`, inform the user and call `qqmusic_login_qr_start` again for a fresh QR code.

## Fallback 1: Headless Browser Not Installed on the Cloud VM

If `qqmusic_login_qr_start` fails because Chromium is not yet installed on the cloud VM:
1. Run `qqmusic-mcp install-browser` (or `qqmusic-mcp install-browser --with-deps` on Debian/Ubuntu Linux with root/sudo) in the VM shell, then retry `qqmusic_login_qr_start`.
2. Or use **Fallback 2** below (requires zero browser).

## Fallback 2: Cookie Environment Variable or Manual Cookie Import (Zero Browser Needed)

1. **Cloud VM Secret / Environment Variable (best for long-lived bots):**
   - Ask the user to configure `QQMUSIC_COOKIE` (or `QQMUSIC_COOKIE_FILE`) in the cloud VM's Secrets/Env settings. The running MCP server automatically picks it up on the next call.
2. **Direct private import:**
   - If the user pastes a QQ Music Cookie directly in a private chat, call `qqmusic_login_with_cookie(cookie=..., persist=true)`.
   - **Never repeat, quote, or log the raw Cookie in your response.** Report only `authenticated`, `account_hint`, `playlist_count`, and `session_backend`.

## Signing Out / Switching Accounts

- Call `qqmusic_logout()` to cancel any pending QR login, remove the encrypted session cache, and clear the active session before logging into another account.
