---
name: agent-video-reader
description: >-
  Cross-platform multimodal video reader and lecture note workflow for AI agents
  (supports Bilibili, YouTube, dual-stream university cloud classrooms,
  generic yt-dlp URLs, and local media). Uses local Whisper ASR
  (mlx-whisper on Apple Silicon or faster-whisper cross-platform), perceptual
  keyframe deduplication, 3x3 contact sheets, 80th-percentile teacher-removal
  blackboard composites, and Markdown audit checks.
whenToUse: >-
  Use when the user shares a Bilibili, YouTube, dual-stream cloud classroom
  stream, generic video URL, or local lecture recording and
  asks to watch/understand it, answer questions about its spoken or visual
  content, grab PPT/blackboard frames, or produce a faithful Markdown lecture
  note.
user-invocable: true
metadata:
  version: "1.0.0"
  platforms: "bilibili,youtube,dual-stream,local,yt-dlp"
---

# Agent Video Reader (`agent-video-reader`)

This skill wraps the `video-reader` CLI (and the optional `video-reader` MCP tools: `video_probe`, `video_ingest`, `video_grab`, `video_audit`) so you can both hear the speech and inspect key visual slides, formulas, diagrams, code, and chalkboards with minimal context bloat.

## Host Tool Mapping

Use the equivalent tool available in your current client:

| Action | DSH | Antigravity | Codex | Claude Code |
| :--- | :--- | :--- | :--- | :--- |
| Read `timeline.md` / text | `read_file` | `read_file` | shell / file read | `Read` |
| Inspect contact sheets / keyframes | `read_image` | `read_file` (image path) | `view_image` (or image tool) | `Read` (image path) |
| Open authenticated classroom page | Host browser tool | `browser` subagent | Host browser or user URL/cookies | Host browser / Playwright or user URL/cookies |
| Parallel multi-episode review | `subagent` | `invoke_subagent` | Parallel subtasks / batched | `Task` / subagent |
| Optional MCP tools | `video_probe` / `video_ingest` / `video_grab` / `video_audit` | Same | Same | Same |

If MCP tools are mounted, prefer calling `video_probe`, `video_ingest`, `video_grab`, and `video_audit` directly; otherwise run the equivalent `video-reader` CLI command via shell.

---

## 1. Platform Routing Rules

| Platform | Typical Input | Default Routing | Auth & Compliance |
| :--- | :--- | :--- | :--- |
| **Bilibili** | `bilibili.com/video/BV...`, `b23.tv/...`, `?p=N` | Direct connection (auto `--proxy ""` to avoid 412/region blocks) | Public videos need no login. Only use `--cookies` or `--cookies-from-browser` when the user explicitly requests higher resolution or member-only access. |
| **YouTube** | `youtube.com/watch?v=...`, `youtu.be/...`, playlists | Auto-detects local proxy (OS proxy, env vars, or `127.0.0.1:7897`/`7890`) and attaches Node JS runtime | If YouTube triggers sign-in or anti-bot verification, **never** attempt to bypass it. Report clearly and offer `--cookies`, `--cookies-from-browser`, switching proxy node, or viewing in the browser. |
| **Dual-Stream Classrooms** | `--cam-url` + `--ppt-url` | Direct connection (pass `--referer` if required by the host) | Requires the user's own authenticated session to fetch temporary stream URLs. **Never** print, log, or save `auth_key`, tokens, or signed URLs in Markdown outputs. |
| **Local / Generic URL** | `.mp4`, `.mkv`, `.mov`, `.webm`, `.m4a`, `.mp3`, or other `yt-dlp` sites | Local offline read or direct HTTP | Pass `--proxy` explicitly only if required. |

See `references/platform-playbooks.md` for platform-specific edge cases.

---

## 2. Standard Workflow (Hear First, Verify Visually)

### Step 1: Probe Metadata (Recommended for Long Videos or Playlists)

```bash
video-reader probe "<URL_OR_PATH>"
video-reader probe "<PLAYLIST_OR_MULTIP_URL>" --playlist
```

Check duration, chapters, language, and available subtitles. For very long recordings (for example over 2 hours), slice with `--start MM:SS --end MM:SS`.

### Step 2: Ingest Multimodal Bundle to `/tmp`

```bash
# Single-stream video (Bilibili / YouTube / local)
video-reader ingest "<URL_OR_PATH>" -o /tmp/video-reader-<slug>

# Optional language, slice, frame cap, or platform subtitle preference
video-reader ingest "<URL_OR_PATH>" -o /tmp/video-reader-<slug> \
  --language auto --max-frames 36 --start 00:00 --end 15:00

# Prefer creator-authored subtitles when available, fall back to local Whisper
video-reader ingest "<URL_OR_PATH>" -o /tmp/video-reader-<slug> --transcript-mode auto

# Dual-stream cloud classroom (clean PPT + 80th-percentile teacher-removal board snapshots)
video-reader ingest \
  --cam-url "<CAM_STREAM_URL>" \
  --ppt-url "<PPT_STREAM_URL>" \
  --board-layout dual \
  --title "<Lecture Title>" \
  -o /tmp/video-reader-<slug>

# Custom blackboard crop regions (repeatable, overrides --board-layout)
video-reader ingest \
  --cam-url "<CAM_STREAM_URL>" \
  --ppt-url "<PPT_STREAM_URL>" \
  --board-crop 0.06,0.14,0.50,0.78 \
  --board-crop 0.48,0.18,0.90,0.72 \
  -o /tmp/video-reader-<slug>
```

The bundle contains lightweight files (downloaded source media under `_media/` is removed automatically unless `--keep-media` is set):
- `timeline.md`: chronological transcript interleaved with keyframe markers
- `transcript.txt` and `transcript.json`: clean timestamped segments
- `contact_sheet_01.jpg` (and subsequent pages): 3x3 overview grids labeled `k01 @ MM:SS`
- `frames/k01.jpg`, ...: deduplicated keyframes (pure ASCII names, up to 1280x720 JPEG)
- `boards/bb_*.jpg` (dual-stream mode): 80th-percentile temporal composites with moving speaker erased
- `manifest.json`: structured summary and absolute file paths

### Step 3: Two-Stage Visual Inspection (Strict Image Budget)

1. Read `timeline.md` first to understand the full spoken narrative and visual change points.
2. Open `contact_sheet_01.jpg` (and subsequent sheets) with your image viewer tool to scan 9 frames at once and identify fully expanded slide/formula frames.
3. Inspect only the highest-value representative frames (`frames/kXX.jpg` or `boards/bb_XX.jpg`) to cross-check exact symbols, equations, code, and terms against ASR output.
   - Keep total image reads per turn compact (roughly 4 to 6 images; split multi-episode lectures across subagents).
   - If a chalk symbol or small text is slightly blurred or occluded, zoom/crop at most once. If still ambiguous, cross-check against spoken context and standard textbook/API references rather than endlessly re-cropping, and note clearly that it was inferred from context.
4. Only when key slides or board steps were missed, grab targeted timestamps:

```bash
video-reader grab "<URL_OR_PATH>" -o /tmp/video-reader-<slug>/extra --timestamps 03:15,08:42

video-reader grab "<CAM_STREAM_URL>" -o /tmp/video-reader-<slug>/extra \
  --timestamps 12:30 --composite --composite-span 8 --crop 0.06,0.14,0.50,0.78
```

---

## 3. Output Modes

### Mode A: Video Understanding & Q&A (Default)
- Explain the main takeaway first, then walk through supporting logic and key details in plain language.
- Cite timestamps `[MM:SS]` for important claims and clearly distinguish what was spoken vs visible on screen.
- State explicitly when a blurred symbol or phrase was inferred from spoken context or external reference.

### Mode B: Faithful Raw Lecture Notes (Markdown)
- Preserve spoken explanations, derivations, examples, caveats, and assignment hints chronologically rather than compressing into dry bullet points.
- Transcribe chalkboard formulas and tables into clean Markdown and KaTeX LaTeX; keep only deduplicated key slides and essential diagrams.
- Place selected images under a pure-ASCII relative directory with no `./` prefix and no spaces (for example `assets_lec01/k05.jpg`).
- Run audit before finishing:

```bash
video-reader audit "<OUTPUT_NOTE.md>" \
  --transcript /tmp/video-reader-<slug>/transcript.txt
```

Confirm `"ok": true` (no broken links, no orphan images, balanced `$`/`$$`, no secret leaks). Add `--strict-style` if you want to enforce zero tildes and zero emojis outside code blocks.

---

## 4. Cleanup Discipline

After delivering the answer or copying selected assets into the target note directory, remove temporary `/tmp/video-reader-*` directories.
