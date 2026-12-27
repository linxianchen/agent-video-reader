# agent-video-reader

[English](README.md) | [简体中文](README.zh-CN.md)

面向 AI Agent 的跨平台多模态视频读取与课堂实录工具，支持 **Bilibili**、**YouTube**、**高校双流云课堂**、通用 `yt-dlp` 链接及本地音视频。

一个仓库同时提供：
- **命令行工具**（`video-reader`）：`probe`、`ingest`、`grab`、`audit`
- **标准 stdio MCP Server**（`video-reader-mcp`）：`video_probe`、`video_ingest`、`video_grab`、`video_audit`
- **四端通用 Skill**（`skills/agent-video-reader/SKILL.md`）：直接接入 **DSH**、**Antigravity**、**Codex** 和 **Claude Code**
- **原生插件清单**：根目录 `plugin.json`（Antigravity）与 `.claude-plugin/`（Claude Code）

![agent-video-reader 整体架构图](docs/assets/architecture.svg)

## 效果演示

以下 Demo 均由本仓库真实命令行管线处理原创合成课件与模拟板书视频生成，不含任何第三方版权素材。

### 1. 去重关键帧拼接缩略图（`video-reader ingest`）

按全局与 6x4 分块 MAD 差分自动跳过重复过渡帧，将不同页面压缩成带时间戳标签的网格图，让模型一次扫描多页 PPT、图表与代码：

![去重关键帧接触表示例](docs/assets/demo_contact_sheet.jpg)

### 2. 黑板去人像 80 分位时序合成（`video-reader grab --composite`）

针对双流云课堂中讲师走动遮挡板书的痛点，在短时间窗内采样 5 帧并取像素级 80 分位，即可擦除深色衣着移动人像、还原完整公式：

![黑板去人像对比示例](docs/assets/demo_teacher_removal.jpg)

### 3. `timeline.md` 与 `audit` 输出格式示例

<details>
<summary>展开查看示例输出</summary>

```markdown
# Video Multimodal Timeline: EE-304 Lecture 04 (Synthetic Demo)

## Metadata
- Platform: `local`
- Duration: 00:18 (18.0s)

## Visual Index (Inspect Contact Sheets First With Your Image Viewer Tool)
- Keyframe contact sheets (6 deduplicated frames):
  - `contact_sheet_01.jpg`

## Chronological Transcript Aligned with Keyframes
### [k01] 00:00 (`frames/k01.jpg`)
### [k02] 00:03 (`frames/k02.jpg`)
[00:03 - 00:06] 根据奈奎斯特采样定理，采样频率 fs 至少要达到最高频率的两倍。
```

```json
{
  "ok": true,
  "markdown": "lecture_note.md",
  "images_referenced": 2,
  "orphan_images": 0,
  "cjk_total": 420,
  "issues": []
}
```

</details>

## 核心特性

- **先听后看，视听互验**：本地 Whisper 语音转写（Apple Silicon 默认 `mlx-whisper`，Linux/Windows/Intel Mac 可选 `faster-whisper`）配合感知去重关键帧（全局 MAD + 6x4 分块 MAD）与 3x3 拼接缩略图。
- **低上下文开销的 MCP 设计**：MCP 工具只返回轻量 JSON 与本地文件路径，不回传超大 base64 图片；由宿主 Agent 先读 `timeline.md`，再按需查看代表性画面。
- **按平台自动路由**：
  - **Bilibili**：自动直连（`--proxy ""`），避免海外代理触发 412 风控或区域限制，支持多 P `?p=N`。
  - **YouTube**：自动探测本机代理（系统代理、环境变量或 `127.0.0.1:7897`/`7890`）并挂载 Node.js 运行时；遇到登录或防机器人验证绝不尝试绕过。
  - **双流云课堂**：同时接收 `--cam-url` 与 `--ppt-url`（直连且支持可选 `--referer`），支持 80 分位时序合成自动擦除黑板前走动的讲师，也可通过 `--board-crop` 自定义任意教室黑板坐标。
- **成稿自动质检（`audit`）**：校验纯 ASCII 相对图片路径、孤儿图、LaTeX `$`/`$$` 配平、中文逐字稿保留率，并扫描 `auth_key`、`SESSDATA`、`bili_jct`、API Key 等潜在泄露。

## 快速安装

要求 Python `>=3.10`（macOS 系统自带 `python3` 常见为 3.9，推荐直接用 `uv`，会自动拉取 Python 3.12）。

```bash
git clone https://github.com/linxianchen/agent-video-reader.git
cd agent-video-reader

# macOS / Linux（Apple Silicon 自动装 mlx-whisper，其余环境装 faster-whisper，并挂四端 Skill）
bash install.sh --install-cli --mcp

# Windows PowerShell（使用目录联接 Junction，无需管理员权限或开发者模式）
powershell -ExecutionPolicy Bypass -File .\install.ps1 -InstallCli -Mcp
```

手动安装（需确保当前 Python `>=3.10`）：

```bash
pip install -e ".[faster-whisper,mcp]"
```

> **首次转写模型下载提示**：全新环境不带 `-m` 首次运行本地 ASR 时，会自动从 HuggingFace 下载约 1.6 GB 的 `whisper-large-v3-turbo`。国内网络下载慢时建议加 `--hf-endpoint https://hf-mirror.com`（或提前设置环境变量 `HF_ENDPOINT`），也可用 `-m` 换更小模型，或加 `--transcript-mode auto` 优先直取平台字幕。

若只需针对部分客户端挂载 Skill，Bash 版支持 `--hosts dsh,antigravity,codex,claude,agents`、`--dry-run` 与 `--uninstall`；PowerShell 版对应 `-Hosts`、`-DryRun` 与 `-Uninstall`。

### Claude Code 插件市场安装

仓库已同时提供 `.claude-plugin/` 与根目录 `.mcp.json`，安装插件后会同时注册 Skill 与 `video-reader` MCP（请确保 `video-reader-mcp` 已在 `PATH` 中）：

```text
/plugin marketplace add linxianchen/agent-video-reader
/plugin install agent-video-reader@agent-video-reader-marketplace
```

### Antigravity 插件目录挂载

将仓库克隆或软链接到 `~/.gemini/config/plugins/agent-video-reader`，即可作为一个可启停插件同时加载 Skill 与 MCP。

## 四端 MCP 配置示例

- **Antigravity**（`~/.gemini/config/mcp_config.json`）：

```json
{
  "mcpServers": {
    "video-reader": {
      "command": "video-reader-mcp",
      "args": []
    }
  }
}
```

- **Claude Code**（`~/.claude.json`）：

```json
{
  "mcpServers": {
    "video-reader": {
      "type": "stdio",
      "command": "video-reader-mcp",
      "args": []
    }
  }
}
```

- **Codex**（`~/.codex/config.toml`）：

```toml
[mcp_servers.video-reader]
command = "video-reader-mcp"
args = []
```

- **DSH**（`cordis.patch.yml`）：

```yaml
- insert:
    - id: mcp-server-video-reader
      name: '@deepseek-ai/dsh-mcp-manager/server'
      config:
        serverName: video-reader
        transport: stdio
        command: /path/to/video-reader-mcp
        args: []
        toolCallTimeoutMs: 600000
```

## 常用 CLI 命令

```bash
# 探测视频或播放列表元数据
video-reader probe "https://www.bilibili.com/video/BVxxxxxxxxxx" --playlist

# 抽取逐字稿 + 去重关键帧 + 拼接缩略图 + timeline.md
video-reader ingest "https://www.youtube.com/watch?v=xxxxxxxxxxx" -o /tmp/vr-yt

# 双流云课堂（纯净 PPT + 80 分位去人像黑板图）
video-reader ingest \
  --cam-url "<CAM_STREAM_URL>" \
  --ppt-url "<PPT_STREAM_URL>" \
  --board-layout dual \
  --title "第01讲" \
  -o /tmp/vr-lec01

# 审计成稿 Markdown 笔记（加 --strict-style 可禁波浪号与 Emoji）
video-reader audit lecture_note.md --transcript /tmp/vr-lec01/transcript.txt
```

## 合规与隐私

- 本项目不绕过任何登录、付费墙或防机器人校验。
- `auth_key`、`token`、`SESSDATA`、`bili_jct` 等敏感查询参数会在日志、`manifest.json` 和 `timeline.md` 中自动脱敏。
- HuggingFace 镜像为可选项，仅在显式传 `--hf-endpoint` 或设置环境变量 `HF_ENDPOINT` 时启用。

## 开源协议

[MIT](LICENSE)
