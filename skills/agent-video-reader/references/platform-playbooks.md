# Platform Playbooks

Detailed operational notes for `agent-video-reader` across supported video platforms.

---

## 1. Dual-Stream Cloud Classrooms (Generic)

Many university lecture-capture systems expose two synchronized video streams:
- **Camera + audio stream** (`--cam-url`): teacher, classroom, blackboard, and clear lecture audio.
- **Direct slide/screen stream** (`--ppt-url`): clean distortion-free slide capture ideal for keyframe deduplication.

### Generic Dual-Stream Invocation

```bash
video-reader ingest \
  --cam-url "<CAM_STREAM_URL>" \
  --ppt-url "<PPT_STREAM_URL>" \
  --referer "<OPTIONAL_REFERER>" \
  --board-layout dual \
  --title "<Lecture Title>" \
  -o /tmp/video-reader-dual
```

### Blackboard Layout Presets & Custom Crops
- `--board-layout center`: single centered blackboard (`0.30,0.22,0.70,0.70`).
- `--board-layout dual`: left and right boards (`0.06,0.14,0.50,0.78` and `0.48,0.18,0.90,0.72`).
- `--board-layout none`: skip blackboard snapshots and extract slides + transcript only.
- `--board-crop x0,y0,x1,y1`: repeatable custom relative crop boxes (overrides `--board-layout`).
- Fine-grained speaker removal:

```bash
video-reader grab "<CAM_STREAM_URL>" \
  --timestamps 12:30 \
  --composite --composite-span 8 --composite-samples 5 \
  --crop 0.06,0.14,0.50,0.78 \
  -o /tmp/video-reader-extra
```

### Authenticated Classroom Notes
- Many campus lecture portals require your own institutional SSO session before issuing temporary signed MP4/M3U8 stream URLs.
- After signing in through your browser tool or local browser, supply the camera/audio stream to `--cam-url`, the clean slide/screen stream to `--ppt-url`, and the portal origin to `--referer` if the host validates HTTP `Referer`.
- Direct media URLs automatically bypass HTTP proxy so campus/intranet streams stay reachable.
- Pass temporary signed stream URLs only in command arguments or MCP call parameters. **Never** write `auth_key` or signed query parameters into notes, logs, or replies (`manifest.json` and `timeline.md` redact them automatically).

---

## 2. Bilibili

- **Direct routing**: `video-reader` automatically sets `--proxy ""` for `bilibili.com`, `b23.tv`, and `acg.tv` so overseas proxies do not trigger 412 rate limits or region blocks.
- **Multi-part collections**:
  - List all parts: `video-reader probe "https://www.bilibili.com/video/BVxxxxxxxxxx" --playlist`
  - Ingest a specific part: `video-reader ingest "https://www.bilibili.com/video/BVxxxxxxxxxx?p=3" -o /tmp/video-reader-bili-p3`
- **Resolution & cookies**:
  - Public videos work without cookies (typically 480P to 720P with clean audio and readable slides).
  - If dense code/equations require 1080P or member-only access, ask the user for a Netscape `cookies.txt` (`--cookies <path>`) or explicit consent for `--cookies-from-browser chrome|safari|edge|brave`.

---

## 3. YouTube

- **Proxy & JS runtime**: For `youtube.com`, `youtu.be`, and `youtube-nocookie.com`, `video-reader` automatically detects a local proxy (OS proxy on macOS, standard `HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY` env vars, or `127.0.0.1:7897`/`7890`) and passes `--js-runtimes node:<path>` when Node.js is available.
- **Sign-in / anti-bot verification (`Sign in to confirm you're not a bot`)**:
  - Shared datacenter proxy IPs commonly trigger account checks.
  - **Never** attempt to bypass or spoof verification.
  - Report the condition clearly and offer compliant options:
    1. Pass a user-provided Netscape `cookies.txt` via `--cookies <path>`.
    2. Use explicit user-authorized browser cookies via `--cookies-from-browser chrome|safari|edge|brave`.
    3. Switch to a clean proxy node and retry.
    4. Open the video in the user's logged-in browser.
- **Subtitles vs local Whisper**:
  - For creator-edited captions, use `--transcript-mode auto` (fast subtitle fetch with automatic Whisper fallback).
  - For auto-generated captions (often missing punctuation or mangling technical terms), keep the default `--transcript-mode asr`.

---

## 4. ASR Backends & Mirror Configuration

- **Apple Silicon macOS**: Install `agent-video-reader[mlx]` for fast local `mlx-whisper` (default `mlx-community/whisper-large-v3-turbo`).
- **Linux / Windows / Intel Mac**: Install `agent-video-reader[faster-whisper]` for cross-platform CPU/CUDA transcription (default `large-v3-turbo`).
- **HuggingFace mirror (optional)**: If downloading Whisper weights is slow in your network region, pass `--hf-endpoint https://hf-mirror.com` or export `HF_ENDPOINT` in your shell.

---

## 5. Markdown Audit Checklist

Before delivering a finished Markdown note, run:

```bash
video-reader audit "<NOTE.md>" --transcript "<WORKDIR>/transcript.txt"
```

Verify:
1. All local image paths are pure ASCII relative paths with no `./` prefix, no spaces, no broken links, and no orphan files.
2. Math delimiters `$` and `$$` are balanced.
3. No `auth_key`, `SESSDATA`, `bili_jct`, API keys, or bearer tokens appear in the output.
4. Temporary `/tmp/video-reader-*` directories are cleaned up.
