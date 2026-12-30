---
name: qqmusic-cloud-login
description: Authenticate QQ Music inside headless cloud VMs (verified on Grok Bot and ChatGPT Dots; Meta Muse should run locally) by fetching a scannable QQ or WeChat QR code image over pure HTTP, polling login completion, or importing a Cookie securely. Use whenever qqmusic_status reports authenticated=false or the user asks to log in ("云电脑登录", "扫码登录QQ音乐", "无法登录", "QQ登录", "微信登录", "Cookie登录", "重新登录").
license: MIT
compatibility: Requires the qqmusic-mcp MCP server on Windows 10/11, macOS, or Linux (including headless cloud VMs).
metadata:
  author: baoozak
  version: "1.2.0"
  category: music-library
---

# QQ Music Cloud VM & Headless Login

Use this skill whenever `qqmusic_status` returns `authenticated: false` or the user asks to log in / re-authenticate QQ Music inside a cloud agent VM (**Grok Bot** or **ChatGPT Dots**, both verified end-to-end; **Meta Muse** should be deployed locally due to Muse's own cloud sandbox restrictions) or any headless Linux environment.

## Default Workflow: In-Chat QR Code Scan (Preferred — No Cookie Copying Needed)

1. **Check current state:** Call `qqmusic_status`. If `authenticated: true`, no login is needed.
2. **Start pure-HTTP QR login (no Chromium needed):** Ask whether the user prefers **QQ** (default) or **WeChat** if unclear, or default to `"qq"` and call:
   - `qqmusic_login_qr_start(method="qq", timeout_seconds=180)` (or `method="wechat"`). Proxy settings are read strictly from host environment variables (`HTTPS_PROXY`, `HTTP_PROXY`, `ALL_PROXY`, `NO_PROXY`, `QQMUSIC_PROXY`).
   - Uses pure HTTP (`httpx`) directly against QQ `ptlogin2` (`ptqrshow`/`ptqrlogin` -> `oauth2.0/authorize` -> `musicu.fcg`) or WeChat `qrconnect` (`lp.open.weixin.qq.com` -> `musicu.fcg`). **No browser or Chromium is launched**, and standard proxy env vars (`HTTPS_PROXY`, `HTTP_PROXY`, `ALL_PROXY`, `NO_PROXY`, `QQMUSIC_PROXY`) work identically to `curl`/Python.
   - Saves the QR image to `qr_image_path` and returns both metadata and the inline image.
3. **Present the QR code to the user:**
   - Display/send the returned QR code image directly in chat (or attach the file at `qr_image_path` if your platform sends images from disk).
   - Tell the user to scan and confirm on their phone with QQ or WeChat, and note how many seconds remain (`expires_in_seconds`).
4. **Wait for scan & verify:**
   - Call `qqmusic_login_qr_status(login_id="<id>", wait_seconds=25)` (repeat a few times or once the user confirms they scanned).
   - As soon as `status == "authenticated"`, the session is validated, encrypted on disk, and hot-loaded into the running MCP server — **no MCP restart is needed**. Immediately continue with the user's music task.
   - If `status == "expired"`, inform the user and call `qqmusic_login_qr_start` again for a fresh QR code.

## Fallback: Cookie Environment Variable or CLI Import

If a network firewall blocks QQ/WeChat login endpoints:
1. **Cloud VM Secret / Environment Variable (best for long-lived bots):**
   - Ask the user to configure `QQMUSIC_COOKIE` (or `QQMUSIC_COOKIE_FILE`) in the cloud VM's Secrets/Env settings. The running MCP server automatically picks it up on the next call.
2. **Direct CLI import (never paste Cookies into chat):**
   - Ask the user to run `qqmusic-mcp login --cookie-stdin` or `qqmusic-mcp login --manual-cookie` directly in the shell.
   - **Do not ask the user to send a raw Cookie in the conversation** — there is intentionally no MCP tool that accepts a raw Cookie string so credentials never enter LLM chat histories.

## Signing Out / Switching Accounts

- Call `qqmusic_logout()` to cancel any pending QR login, remove the encrypted session cache, and clear the active session before logging into another account.
