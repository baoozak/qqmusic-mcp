# QQ Music Organizer — 跨平台 Agent 插件包（ChatGPT Dots / Grok Bot / Meta Muse）

本目录是基于本仓库 [`qqmusic-mcp` v1.2.0](../README.md) 封装的**标准化跨平台 AI Agent 插件包**，遵循 **Agent Plugins 1.0.0**（[`plugin.json`](plugin.json) + [`mcp.json`](mcp.json)）并内置 OpenAI Codex/ChatGPT（[`.codex-plugin/plugin.json`](.codex-plugin/plugin.json)）、xAI Grok（[`.grok-plugin/plugin.json`](.grok-plugin/plugin.json)）与 Claude/Muse Code（[`.claude-plugin/plugin.json`](.claude-plugin/plugin.json)）兼容清单。

## 平台实测支持矩阵

| 平台 | 运行位置 | 登录方式 | 状态 |
| :--- | :--- | :--- | :--- |
| **ChatGPT Dots** | 智能体云电脑（Linux VM） | 对话内纯 HTTP 扫码（QQ / 微信，免 Chromium，自动走代理） | ✅ 已实测跑通 |
| **Grok Bot** | 智能体云电脑（Linux VM） | 对话内纯 HTTP 扫码（QQ / 微信，免 Chromium，自动走代理） | ✅ 已实测跑通 |
| **Meta Muse** | **仅支持本地部署**（受 Muse 自身云环境限制） | 本地 `stdio`（Muse Code）或本机 `serve` + HTTPS 隧道连远程 MCP | ⚠️ 仅本地可用 |
| **Codex / Claude Desktop / Cursor / VS Code / Grok Build** | 本地（Windows / macOS / Linux） | 本地 `stdio` + 浏览器扫码或纯 HTTP 扫码 | ✅ 全平台可用 |

---

## 一、安装到智能体云电脑（ChatGPT Dots / Grok Bot）

> 最简单的方式：**直接把仓库地址发给智能体，让它在自己的云电脑里自动完成安装、注册和扫码登录**，无需你手动操作终端。

1. 把本仓库链接（`https://github.com/baoozak/qqmusic-mcp` 或你的 fork 仓库地址）直接发给 **ChatGPT Dots** 或 **Grok Bot**，附上下方提示词：

   ```text
   请你在你的云电脑里安装这个 QQ 音乐 MCP 插件仓库：<仓库链接>
   步骤：
   1. 用 uv（或 pip）从该仓库安装 qqmusic-mcp（如 uv tool install --force "git+<仓库链接>.git"），并加载仓库内 qqmusic-plugin/ 里的 MCP 配置与技能。
   2. 启动 qqmusic-mcp stdio 并调用 qqmusic_status 检查状态。
   3. 调用 qqmusic_login_qr_start(method="qq")（或 "wechat"）通过纯 HTTP 获取官方登录二维码图片，把二维码发到对话里让我用手机扫码；我扫完后调用 qqmusic_login_qr_status 完成登录并热加载会话。
   4. 登录成功后，先对我做一次只读音乐库体检（不要修改任何歌单）。
   ```

2. 智能体会自动在云电脑内完成安装并把 QQ / 微信二维码图片发到聊天框（全程纯 HTTP `httpx`，**无需安装 Chromium**，自动走云电脑的 `HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY` 出网代理）。
3. 你用手机 QQ 或微信扫一扫确认，智能体会通过 `qqmusic_login_qr_status` 自动换取并加密保存会话、实时热加载，**无需重启 MCP**。

*(如云电脑网络无法直连腾讯扫码域名，也可在云电脑 Secrets/环境变量中填入 `QQMUSIC_COOKIE` / `QQMUSIC_COOKIE_FILE`，或在终端运行 `qqmusic-mcp login --cookie-stdin` 加密保存——切勿把明文 Cookie 发进对话记录。)*

---

## 二、本地安装方法（Meta Muse 及所有本地客户端）

> **关于 Meta Muse**：由于 Muse 自身云端沙盒环境限制，插件无法直接在 Muse 云电脑内完成运行，需要部署在你自己的本地电脑（Windows / macOS / Linux）上使用。

### 第 1 步：在本机安装 `qqmusic-mcp`

- **macOS / Linux**：
  ```bash
  git clone https://github.com/baoozak/qqmusic-mcp.git
  cd qqmusic-mcp
  bash install.sh --local --client muse   # 可选：codex / claude / cursor / vscode / muse / grok
  ```
  或手动用 `uv` 安装：
  ```bash
  uv tool install --force "git+https://github.com/baoozak/qqmusic-mcp.git"
  qqmusic-mcp login --qr --method qq      # 纯 HTTP 扫码（或直接 qqmusic-mcp login 弹本机浏览器扫码）
  qqmusic-mcp doctor --client muse
  ```

- **Windows（PowerShell）**：
  ```powershell
  uv tool install --force "git+https://github.com/baoozak/qqmusic-mcp.git"
  qqmusic-mcp setup --client codex        # 可选：codex / claude / cursor / vscode / muse / grok
  ```

### 第 2 步：接入本地客户端

- **Meta Muse Code（本地终端代理，`stdio`）**：
  1. 运行 `qqmusic-mcp config --client muse`，将输出的 `mcpServers` 合并到 `~/.config/muse/settings.json`（格式见 [`configs/muse-settings.snippet.json`](configs/muse-settings.snippet.json)）。
  2. 在项目/工作区中使用本目录的 `AGENTS.md` 与 `skills/*/SKILL.md`；或通过 Muse 插件命令加载本地仓库：
     ```bash
     export MUSE_EXPERIMENTAL_PLUGINS=1
     muse plugins marketplace add qqmusic-mcp <owner>/<repo>
     muse plugins install qqmusic-mcp@qqmusic-mcp
     muse plugins approve qqmusic-mcp@qqmusic-mcp
     ```
- **Meta Muse 云端 App（通过本地服务 + HTTPS 隧道远程连接）**：
  1. 在本机生成 32+ 位随机令牌并启动本地 Streamable HTTP 服务（仅监听 `127.0.0.1` 并强制 Bearer 鉴权）：
     ```bash
     # macOS / Linux
     export QQMUSIC_ORGANIZER_TOKEN="$(qqmusic-mcp token)"
     qqmusic-mcp start --port 8765
     ```
     ```powershell
     # Windows (PowerShell)
     $env:QQMUSIC_ORGANIZER_TOKEN = qqmusic-mcp token
     qqmusic-mcp start --port 8765
     ```
  2. 用 Cloudflare Tunnel（`cloudflared tunnel --url http://127.0.0.1:8765`）或 Tailscale Funnel（`tailscale funnel 8765`）映射为 `https://<你的域名>/mcp`。
  3. 在 Meta Muse 的 **Settings → Connectors** 添加自定义 Remote MCP Server（Streamable HTTP），填写 `https://<你的域名>/mcp` 与 `Authorization: Bearer <你的Token>`。用完执行 `qqmusic-mcp stop` 并关闭隧道。
- **Grok Build（本地 CLI / TUI）**：
  ```bash
  grok plugin validate ./qqmusic-plugin
  grok plugin install ./qqmusic-plugin --trust
  ```
  安装后可使用 `/qqmusic-login`、`/qqmusic-status`、`/qqmusic-audit`、`/qqmusic-organize`、`/qqmusic-smart-sync` 与 `@qqmusic-curator`。
- **Codex / Claude Desktop / Cursor / VS Code**：
  ```bash
  qqmusic-mcp setup --client codex        # Codex 自动注册
  qqmusic-mcp config --client claude      # 输出标准 mcpServers JSON（同样支持 cursor / vscode）
  ```

---

## 目录结构

```text
qqmusic-plugin/
├── plugin.json                         # Agent Plugins 1.0.0 主清单（含 extensions["com.openai"]）
├── mcp.json                            # Agent Plugins 1.0.0 MCP 配置（stdio）
├── .mcp.json                           # Codex / Grok Build / Muse Code / Claude Code 兼容 MCP 配置
├── .codex-plugin/plugin.json           # OpenAI Codex / ChatGPT 兼容回退清单
├── .grok-plugin/plugin.json            # xAI Grok Build / Grok Bot 插件清单
├── .claude-plugin/plugin.json          # Muse Code / Claude Code 跨平台清单
├── AGENTS.md                           # 通用代理操作规范与硬性安全边界
├── assets/
│   ├── icon.svg                        # ChatGPT / Codex Composer 图标
│   ├── logo.svg                        # 矢量方形底板 Logo
│   └── logo.png                        # 512x512 方形底板 PNG Logo
├── skills/
│   ├── qqmusic-cloud-login/            # 云电脑纯 HTTP 扫码（QQ/微信）与 Cookie 登录
│   ├── qqmusic-library-organizer/      # "我喜欢" 全量 / 增量整理工作流 + 37 工具完整参考
│   ├── qqmusic-library-audit/          # 只读音乐库体检（重复 / 同名不同版本 / 空歌单 / 未整理）
│   ├── qqmusic-smart-playlists/        # 持久化规则歌单同步、合并、拆分与安全写入
│   └── qqmusic-discovery-search/       # 搜索歌曲、单曲元数据、歌词与加入自建歌单
├── commands/                           # 斜杠命令（/qqmusic-login 等 5 个）
├── agents/
│   └── qqmusic-curator.md              # 音乐库策展子代理
├── configs/                            # 云端隧道与 Marketplace 模板
└── scripts/
    ├── validate_plugin.py              # 自动化校验脚本（Schema + 37 个 MCP 工具一致性校验）
    └── package_plugin.py               # 打包脚本（支持 strict ChatGPT ZIP / 通用多端 ZIP / 远端 HTTPS 模式）
```

## 本地校验与打包

```bash
# 1. 校验所有平台清单、Skill Frontmatter、图标资源以及 37 个 MCP 工具一致性
python3 qqmusic-plugin/scripts/validate_plugin.py

# 2. 打包为标准 ChatGPT / Agent Plugins 1.0.0 ZIP（stdio 或 --remote-url 远端模式）
python3 qqmusic-plugin/scripts/package_plugin.py --mode chatgpt --output /tmp/qqmusic-plugin-chatgpt.zip

# 3. 打包为全平台通用 ZIP（ChatGPT + Muse + Grok Bot）
python3 qqmusic-plugin/scripts/package_plugin.py --mode universal --output /tmp/qqmusic-plugin-universal.zip
```

## 安全提示

- “我喜欢”（`directory_id = 201`）在服务端与所有技能说明中均为**严格只读**，永远不会被写入、移歌或删除。
- 任何远程写操作前均要求完成 `qqmusic_probe_write` 探针验证与用户确认。
- 使用云端 HTTPS 隧道模式时，**务必**保留 32+ 字符随机 `QQMUSIC_ORGANIZER_TOKEN`，并在使用完毕后关闭隧道或停止 `qqmusic-mcp stop`；切勿将含真实 Token 的配置文件或 ZIP 提交至代码仓库。
