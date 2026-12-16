---
description: Log in to QQ Music on a cloud VM or headless machine using an in-chat QQ/WeChat QR code (no local GUI required).
---

Follow the `qqmusic-cloud-login` skill:
1. Call `qqmusic_status` first. If already authenticated, report the account hint and playlist count.
2. Otherwise call `qqmusic_login_qr_start(method="qq")` (or `"wechat"` if requested).
3. Display or attach the returned QR code image (`qr_image_path` / inline PNG) in chat and ask the user to scan it on their phone.
4. Call `qqmusic_login_qr_status(login_id=..., wait_seconds=25)` until `authenticated: true` (or expired), then confirm login without ever printing raw cookies.
