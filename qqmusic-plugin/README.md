# QQ Music Organizer — 跨平台 Agent 插件包（ChatGPT / Meta Muse / Grok Bot）

本目录是基于本仓库 [`qqmusic-mcp` v1.1.0](../README.md) 封装的**标准化跨平台 AI Agent 插件包**，同时遵循：

1. **OpenAI ChatGPT / Codex 插件规范**与开放标准 **Agent Plugins 1.0.0**（[`plugin.json`](plugin.json) + [`mcp.json`](mcp.json) + `extensions["com.openai"].interface` + 兼容回退 [`.codex-plugin/plugin.json`](.codex-plugin/plugin.json)）。
2. **Meta Muse / Muse Code 识别规范**（根级 `plugin.json` / `mcp.json`、[`.claude-plugin/plugin.json`](.claude-plugin/plugin.json)、[`AGENTS.md`](AGENTS.md)、标准 `skills/*/SKILL.md` 及 Streamable HTTP 远端 MCP 连接器配置）。
3. **xAI Grok Bot / Grok Build 识别规范**（[`.grok-plugin/plugin.json`](.grok-plugin/plugin.json)、[`.mcp.json`](.mcp.json)、`skills/*/SKILL.md`、`commands/*.md`、`agents/*.md` 及 Marketplace 索引模板）。

> **运行前提**：`qqmusic-mcp` 后端支持 **Windows 10/11、macOS、Linux 及无桌面云电脑（Grok Bot / ChatGPT Dots / Meta Muse VM）**。即使尚未登录，`qqmusic-mcp stdio` 也能正常启动；云电脑中可直接在对话里调用 `qqmusic_login_qr_start` 生成 QQ/微信扫码二维码图片扫码登录，或配置 `QQMUSIC_COOKIE` 环境变量。
>
> ```bash
> # macOS / Linux / 云电脑（先安装，稍后在对话内扫码登录）
> bash install.sh --local --skip-login
> # 若云电脑尚未安装 Chromium，再补装无头浏览器：
> qqmusic-mcp install-browser
> ```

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
│   └── logo.png                        # 512x512 方形底板 PNG Logo（满足 ChatGPT & Grok 审核要求）
├── skills/
│   ├── qqmusic-cloud-login/            # 云电脑（Grok Bot / Dots / Muse）无头二维码扫码 & Cookie 登录
│   │   └── SKILL.md
│   ├── qqmusic-library-organizer/      # "我喜欢" 全量 / 增量整理工作流 + 38 工具完整参考
│   │   ├── SKILL.md
│   │   └── references/tools-reference.md
│   ├── qqmusic-library-audit/          # 只读音乐库体检（重复 / 同名不同版本 / 空歌单 / 未整理）
│   │   └── SKILL.md
│   ├── qqmusic-smart-playlists/        # 持久化规则歌单同步、合并、拆分与安全写入
│   │   └── SKILL.md
│   └── qqmusic-discovery-search/       # 搜索歌曲、单曲元数据、歌词与加入自建歌单
│       └── SKILL.md
├── commands/                           # Grok Build / 兼容客户端斜杠命令
│   ├── qqmusic-login.md
│   ├── qqmusic-status.md
│   ├── qqmusic-audit.md
│   ├── qqmusic-organize.md
│   └── qqmusic-smart-sync.md
├── agents/
│   └── qqmusic-curator.md              # 音乐库策展子代理（强制执行只读保护与写前预览）
├── configs/                            # 云端隧道与 Marketplace 模板
│   ├── mcp-remote.streamable-http.json
│   ├── muse-settings.snippet.json
│   ├── grok-marketplace.json
│   └── openai-marketplace.json
└── scripts/
    ├── validate_plugin.py              # 自动化校验脚本（Schema + 34 个 MCP 工具一致性校验）
    └── package_plugin.py               # 打包脚本（支持 strict ChatGPT ZIP / 通用多端 ZIP / 远端 HTTPS 模式）
```

---

## 云电脑登录指南（Grok Bot / ChatGPT Dots / Meta Muse）

在这些平台的云端 Linux VM 上安装完插件后，**不需要本地桌面窗口**，MCP 服务会先以未登录态正常启动，随后支持 3 种登录方式：

1. **对话内纯 HTTP 扫码登录（最推荐，免装 Chromium）**：
   - 直接对 Bot 说：“帮我登录 QQ 音乐（用 QQ 或微信扫码）”，或发送 `/qqmusic-login`。
   - Bot 会调用 `qqmusic_login_qr_start(method="qq" 或 "wechat")`，全程通过普通 HTTP（`httpx`）直连 QQ `ptlogin2` 或微信开放平台获取官方二维码图片，**不启动 Chromium**，与 `curl`/Python 一致原生走云电脑出网代理。
   - 你用手机 QQ / 微信扫一扫确认，Bot 调用 `qqmusic_login_qr_status` 自动通过 `musicu.fcg` 换取 Cookie、校验并加密保存、实时热加载，**无需重启 MCP**。
2. **云电脑环境变量 / Secret 注入（免浏览器）**：
   - 在云电脑的 Secrets / Environment Variables 中设置 `QQMUSIC_COOKIE`（或把 Cookie 写入私有文件并设置 `QQMUSIC_COOKIE_FILE`），MCP 会在下次调用自动加载。
3. **非交互终端管道 / 对话直接导入**：
   - 终端：`printf '%s' "$COOKIE" | qqmusic-mcp login --cookie-stdin` 或 `qqmusic-mcp login --cookie-env`
   - 私聊：提供 Cookie 后由 Bot 调用 `qqmusic_login_with_cookie` 加密保存（绝不回显或写入日志）。

---

## 一、ChatGPT / Codex 接入方式

### 方式 1：本地 Codex / ChatGPT 本地代理（推荐，使用 `stdio`）

1. 先在本机（Windows / macOS / Linux）安装并登录 `qqmusic-mcp`：
   ```bash
   qqmusic-mcp setup --client codex
   ```
2. 将 [`configs/openai-marketplace.json`](configs/openai-marketplace.json) 复制或合并到仓库或用户目录的 `.agents/plugins/marketplace.json`，或在支持本地插件的 Codex 环境中直接加载 `qqmusic-plugin/` 目录。

### 方式 2：ChatGPT Web / 平台 ZIP 上传（云端 Streamable HTTP 模式）

ChatGPT 云端环境无法直接调用本机 `stdio` 进程，需要通过安全 HTTPS 隧道（例如 Cloudflare Tunnel 或 Tailscale Funnel）暴露本机带 Bearer Token 鉴权的 Streamable HTTP 服务：

1. 在本机生成 32+ 字符令牌并启动 HTTP 模式：
   ```bash
   # macOS / Linux
   export QQMUSIC_ORGANIZER_TOKEN="$(qqmusic-mcp token)"
   qqmusic-mcp serve --port 8765
   ```
   ```powershell
   # Windows (PowerShell)
   $token = qqmusic-mcp token
   $env:QQMUSIC_ORGANIZER_TOKEN = $token
   qqmusic-mcp serve --port 8765
   ```
2. 将 `http://127.0.0.1:8765` 通过 HTTPS 隧道映射到你的自有域名（端点为 `https://<your-domain>/mcp`）。
3. 使用打包脚本直接生成符合 OpenAI 规范且已写入远端地址的 ZIP 包：
   ```bash
   python3 qqmusic-plugin/scripts/package_plugin.py \
     --mode chatgpt \
     --remote-url "https://<your-domain>/mcp" \
     --bearer-token "<your-token>" \
     --output qqmusic-plugin-chatgpt.zip
   ```
4. 在 OpenAI Platform / ChatGPT Plugins 控制台上传生成的 `.zip` 包（注意：包含 Bearer Token 的 ZIP 属于个人私密配置，切勿公开分发或提交到 Git）。

---

## 二、Meta Muse / Muse Code 接入方式

### 方式 1：Muse Code（终端代理，本地 `stdio`）

- **通过插件系统加载**（需启用实验性插件支持）：
  ```bash
  export MUSE_EXPERIMENTAL_PLUGINS=1
  muse plugins marketplace add qqmusic-mcp <your-github-owner>/<your-repo>
  muse plugins install qqmusic-mcp@qqmusic-mcp
  muse plugins approve qqmusic-mcp@qqmusic-mcp
  ```
- **或直接合并到 `~/.config/muse/settings.json`**：将 [`configs/muse-settings.snippet.json`](configs/muse-settings.snippet.json) 中的 `mcpServers` 合并到全局配置，同时 Muse Code 会自动读取本目录的 `AGENTS.md` 与 `skills/*/SKILL.md`。

### 方式 2：Meta Muse（云端个人代理）

1. 按上方步骤启动本机 `qqmusic-mcp serve --port 8765` 并配置 HTTPS 隧道（参考 [`configs/mcp-remote.streamable-http.json`](configs/mcp-remote.streamable-http.json)）。
2. 在 Meta Muse 的 **Settings → Connectors** 中添加自定义 Remote MCP Server，填写 `https://<your-domain>/mcp` 与 `Authorization: Bearer <token>`。
3. 如需让云端 Muse 严格遵循安全整理流程，可将 `skills/*/SKILL.md` 中的工作流说明导入对话或工作区。

---

## 三、xAI Grok Bot / Grok Build 接入方式

### 方式 1：Grok Build（CLI / TUI，本地 `stdio`）

1. **本地目录直接安装与校验**：
   ```bash
   grok plugin validate ./qqmusic-plugin
   grok plugin install ./qqmusic-plugin --trust
   ```
2. **通过 GitHub Marketplace 安装**：
   - 使用 [`configs/grok-marketplace.json`](configs/grok-marketplace.json) 作为仓库的 `.grok-plugin/marketplace.json`，并将 `<40-char-lowercase-git-commit-sha>` 替换为 `git rev-parse HEAD` 输出的 40 位小写提交哈希。
   - 然后运行：
     ```bash
     grok plugin marketplace add <owner>/<repo>
     grok plugin install qqmusic-mcp --trust
     ```
3. 安装完成后可在会话中使用内置技能、`@qqmusic-curator` 子代理及以下斜杠命令：
   - `/qqmusic-status` — 检查登录态、歌单概览和写探针状态
   - `/qqmusic-audit` — 只读音乐库体检
   - `/qqmusic-organize` — 全量或增量整理“我喜欢”
   - `/qqmusic-smart-sync` — 预览并同步规则歌单

### 方式 2：Grok Bot（桌面 / 云端连接器）

1. 启动本机 `qqmusic-mcp serve --port 8765` 并通过 HTTPS 隧道暴露 `https://<your-domain>/mcp`（参考 [`configs/mcp-remote.streamable-http.json`](configs/mcp-remote.streamable-http.json)）。
2. 在 Grok Bot 侧边栏 **Connect Apps** 中添加自定义 MCP Server（Streamable HTTP + Bearer Token），并挂载本插件中的 `skills/*/SKILL.md`。

---

## 四、本地校验与打包

在仓库根目录执行：

```bash
# 1. 校验所有平台清单、Skill Frontmatter、图标资源以及 34 个 MCP 工具一致性
python3 qqmusic-plugin/scripts/validate_plugin.py

# 2. 打包为标准 ChatGPT / Agent Plugins 1.0.0 ZIP（stdio 版）
python3 qqmusic-plugin/scripts/package_plugin.py --mode chatgpt --output /tmp/qqmusic-plugin-chatgpt.zip

# 3. 打包为全平台通用 ZIP（ChatGPT + Muse + Grok Bot）
python3 qqmusic-plugin/scripts/package_plugin.py --mode universal --output /tmp/qqmusic-plugin-universal.zip
```

## 安全提示

- “我喜欢”（`directory_id = 201`）在服务端与所有技能说明中均为**严格只读**，永远不会被写入、移歌或删除。
- 任何远程写操作前均要求完成 `qqmusic_probe_write` 探针验证与用户确认。
- 使用云端 HTTPS 隧道模式时，**务必**保留 32+ 字符随机 `QQMUSIC_ORGANIZER_TOKEN`，并在使用完毕后关闭隧道或停止 `qqmusic-mcp stop`；切勿将含真实 Token 的配置文件提交至代码仓库。
