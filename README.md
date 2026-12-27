# agent-video-reader

[English](README.md) | [简体中文](README.zh-CN.md)

Cross-platform multimodal video reader for AI agents, supporting **Bilibili**, **YouTube**, **dual-stream university cloud classrooms**, generic `yt-dlp` URLs, and local lecture recordings.

Ships as a single repository containing:
- **CLI** (`video-reader`): `probe`, `ingest`, `grab`, and `audit`
- **Stdio MCP Server** (`video-reader-mcp`): `video_probe`, `video_ingest`, `video_grab`, `video_audit`
- **Universal Agent Skill** (`skills/agent-video-reader/SKILL.md`) for **DSH**, **Antigravity**, **Codex**, and **Claude Code**
- **Native plugin manifests** (`plugin.json` for Antigravity, `.claude-plugin/` for Claude Code)

![agent-video-reader Architecture](docs/assets/architecture.svg)

## Visual Demos

All demo visuals below are generated directly from original synthetic lecture slides and a synthetic chalkboard stream using `agent-video-reader` (no copyrighted third-party footage).

### 1. Deduplicated Keyframe Contact Sheet (`video-reader ingest`)

Instead of sending dozens of redundant frames to the model, `video-reader` computes global and 6x4 tile MAD differences and packs only distinct slides into labeled contact sheets:

![Deduplicated 3x2 Contact Sheet Demo](docs/assets/demo_contact_sheet.jpg)

### 2. Blackboard Teacher Removal (`video-reader grab --composite`)

For dual-stream classroom recordings, stacking 5 frames across a short window and taking the temporal 80th percentile erases a dark-clothed moving speaker so formulas behind them become readable again:

![Blackboard Teacher Removal Demo](docs/assets/demo_teacher_removal.jpg)

### 3. Sample `timeline.md` & `audit` Output (Illustrative Format)

<details>
<summary>Expand sample outputs</summary>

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
[00:03 - 00:06] By the Nyquist-Shannon criterion, fs must be at least twice f_max.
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

## Features

- **Hear first, verify visually**: Combines local Whisper ASR (`mlx-whisper` on Apple Silicon, `faster-whisper` cross-platform) with perceptual keyframe deduplication (global MAD + 6x4 tile MAD) and labeled 3x3 contact sheets.
- **Low-context MCP design**: MCP tools return structured JSON and local file paths instead of bloated base64 images, so the agent reads `timeline.md` first and selectively opens only key frames.
- **Smart platform routing**:
  - **Bilibili**: Forces direct connection (`--proxy ""`) to avoid 412 rate limits and region blocks; supports multi-part `?p=N` playlists.
  - **YouTube**: Auto-detects local OS/env proxy and attaches Node.js runtime (`--js-runtimes`) for `yt-dlp` signature handling. Never attempts to bypass anti-bot/login prompts.
  - **Dual-stream cloud classrooms**: Supports synchronized `--cam-url` + `--ppt-url` (with direct routing and optional `--referer`) plus 80th-percentile temporal composites that erase a moving speaker from chalkboards.
- **Privacy & quality audit (`audit`)**: Checks pure-ASCII relative image links, orphan assets, LaTeX `$`/`$$` balance, CJK transcript retention ratio, and scans for accidental token leaks (`auth_key`, `SESSDATA`, `bili_jct`, API keys, bearer tokens).

## Installation

### Prerequisites
- Python `>=3.10` (macOS system `python3` is often 3.9; prefer `uv`, which auto-provisions Python 3.12)
- Node.js (recommended for YouTube `yt-dlp` JS signature extraction)
- `ffmpeg` is bundled automatically via `imageio-ffmpeg`

### Option 1: Install CLI + MCP + Skills with `uv` (recommended)

```bash
git clone https://github.com/linxianchen/agent-video-reader.git
cd agent-video-reader

# macOS / Linux (auto-selects mlx-whisper on Apple Silicon, faster-whisper elsewhere)
bash install.sh --install-cli --mcp

# Windows PowerShell (uses directory junctions, no admin privileges required)
powershell -ExecutionPolicy Bypass -File .\install.ps1 -InstallCli -Mcp
```

Manual Python install (requires Python `>=3.10`):

```bash
# Linux / Windows / Intel Mac (faster-whisper + stdio MCP server)
pip install -e ".[faster-whisper,mcp]"
```

> **First-run model download:** On the first local ASR run without `-m`, Whisper downloads roughly 1.6 GB (`whisper-large-v3-turbo`) from HuggingFace. Pass `--hf-endpoint https://hf-mirror.com` (or export `HF_ENDPOINT`) if HuggingFace is slow in your region, pass `-m` to pick a smaller model, or pass `--transcript-mode auto` to reuse creator subtitles when available.

### Option 2: Claude Code Plugin Marketplace

The repository includes `.claude-plugin/` and root `.mcp.json`, so installing the plugin registers both the skill and the `video-reader` MCP server automatically (ensure `video-reader-mcp` is on your `PATH`):

```text
/plugin marketplace add linxianchen/agent-video-reader
/plugin install agent-video-reader@agent-video-reader-marketplace
```

### Option 3: Antigravity Plugin Directory

Clone or symlink this repository into `~/.gemini/config/plugins/agent-video-reader` to load `plugin.json`, `skills/agent-video-reader/`, and `mcp_config.json` as one toggleable bundle.

## Connecting the MCP Server Across Hosts

The `video-reader-mcp` executable speaks standard `stdio` MCP and exposes four tools: `video_probe`, `video_ingest`, `video_grab`, and `video_audit`.

### Antigravity (`~/.gemini/config/mcp_config.json`)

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

### Claude Code (`~/.claude.json`)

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

### Codex (`~/.codex/config.toml`)

```toml
[mcp_servers.video-reader]
command = "video-reader-mcp"
args = []
```

### DeepSeek Harness (DSH `cordis.patch.yml`)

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

## Quick CLI Usage

```bash
# 1. Inspect metadata or multi-part playlist
video-reader probe "https://www.bilibili.com/video/BVxxxxxxxxxx" --playlist

# 2. Extract transcript + deduplicated keyframes + contact sheets + timeline.md
video-reader ingest "https://www.youtube.com/watch?v=xxxxxxxxxxx" -o /tmp/vr-yt

# 3. Prefer creator captions when available, fall back to local Whisper
video-reader ingest "https://www.youtube.com/watch?v=xxxxxxxxxxx" -o /tmp/vr-yt --transcript-mode auto

# 4. Dual-stream classroom (clean PPT + speaker-removed blackboard composites)
video-reader ingest \
  --cam-url "<CAM_STREAM_URL>" \
  --ppt-url "<PPT_STREAM_URL>" \
  --board-layout dual \
  --title "Lecture 01" \
  -o /tmp/vr-lec01

# 5. Custom blackboard crop boxes (repeatable)
video-reader ingest \
  --cam-url "<CAM_STREAM_URL>" \
  --ppt-url "<PPT_STREAM_URL>" \
  --board-crop 0.06,0.14,0.50,0.78 \
  --board-crop 0.48,0.18,0.90,0.72 \
  -o /tmp/vr-lec01

# 6. Grab exact timestamps or erase moving speaker via 80th-percentile composite
video-reader grab "<CAM_STREAM_URL>" \
  --timestamps 08:20,12:30 \
  --composite --composite-span 8 \
  --crop 0.06,0.14,0.50,0.78 \
  -o /tmp/vr-extra

# 7. Audit finished Markdown note
video-reader audit lecture_note.md --transcript /tmp/vr-lec01/transcript.txt
```

## Compliance & Privacy

- This project does not bypass logins, paywalls, or anti-bot checks.
- Signed stream query parameters (`auth_key`, `token`, `SESSDATA`, `bili_jct`, etc.) are automatically redacted in logs, `manifest.json`, and `timeline.md`.
- Optional HuggingFace mirror support is opt-in only via `--hf-endpoint` or your shell's `HF_ENDPOINT` environment variable.

## Development

```bash
pip install -e ".[dev,mcp]"
pytest -v
```

## License

[MIT](LICENSE)
