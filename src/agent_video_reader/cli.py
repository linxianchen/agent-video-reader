#!/usr/bin/env python3
"""Cross-platform multimodal video reader for AI agents.

Supports:
  - Bilibili (bilibili.com / b23.tv / acg.tv, direct connection by default)
  - YouTube (youtube.com / youtu.be, auto proxy detection + Node JS runtime)
  - Dual-stream cloud classrooms (generic --cam-url + --ppt-url with optional --referer)
  - Generic yt-dlp sites, direct HTTP/HTTPS MP4/M3U8 streams, and local media files

Subcommands:
  - probe:   Inspect metadata, chapters, playlists, and subtitle tracks without downloading
  - ingest:  Extract timestamped ASR/subtitles + deduplicated keyframes + contact sheets + timeline.md
  - grab:    Extract exact timestamp frames or 80th-percentile teacher-removal blackboard composites
  - audit:   Validate generated Markdown notes (ASCII image paths, LaTeX balance, retention, leaks)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform as py_platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any

import cv2
import imageio_ffmpeg
import numpy as np
from PIL import Image, ImageDraw, ImageFont

FFMPEG_BIN = imageio_ffmpeg.get_ffmpeg_exe()
DEFAULT_MLX_MODEL = "mlx-community/whisper-large-v3-turbo"
DEFAULT_FASTER_WHISPER_MODEL = "large-v3-turbo"
SENSITIVE_QUERY_KEYS = {
    "auth_key",
    "token",
    "access_token",
    "sig",
    "signature",
    "sessdata",
    "bili_jct",
    "cookie",
    "key",
    "api_key",
    "apikey",
}

FONT_CANDIDATES = (
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/SFNSMono.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    "C:/Windows/Fonts/consola.ttf",
)


def resolve_ytdlp_cmd() -> list[str]:
    """Locate yt-dlp executable across venv, PATH, or Python module fallback."""
    for bin_dir in (Path(sys.prefix) / "bin", Path(sys.prefix) / "Scripts"):
        for name in ("yt-dlp", "yt-dlp.exe"):
            cand = bin_dir / name
            if cand.is_file() and os.access(cand, os.X_OK):
                return [str(cand)]
    which_cand = shutil.which("yt-dlp")
    if which_cand:
        return [which_cand]
    return [sys.executable, "-m", "yt_dlp"]


def sanitize_url(url: str) -> str:
    """Redact sensitive query parameters from URLs before logging or writing metadata."""
    if not url or not url.startswith(("http://", "https://")):
        return url
    try:
        parts = urllib.parse.urlsplit(url)
        q = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        clean_q = [
            (k, "REDACTED" if k.lower() in SENSITIVE_QUERY_KEYS else v)
            for k, v in q
        ]
        return urllib.parse.urlunsplit((
            parts.scheme,
            parts.netloc,
            parts.path,
            urllib.parse.urlencode(clean_q),
            parts.fragment,
        ))
    except Exception:
        return url


def find_node_bin() -> str | None:
    """Locate a Node.js binary for yt-dlp JS signature extraction."""
    candidates = [
        str(Path.home() / ".local" / "node" / "bin" / "node"),
        shutil.which("node") or "",
        "/opt/homebrew/bin/node",
        "/usr/local/bin/node",
    ]
    if sys.platform == "win32":
        for env_key in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(env_key, "")
            if base:
                candidates.append(str(Path(base) / "nodejs" / "node.exe"))
    for c in candidates:
        if c and os.path.isfile(c) and (sys.platform == "win32" or os.access(c, os.X_OK)):
            return c
    return None


def detect_windows_system_proxy() -> str:
    """Read Windows user HTTP/HTTPS proxy settings via winreg."""
    if sys.platform != "win32":
        return ""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if not enabled:
                return ""
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
    except Exception:
        return ""
    raw = str(server or "").strip()
    if not raw:
        return ""
    if "=" in raw:
        mapping: dict[str, str] = {}
        for part in raw.split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                mapping[k.strip().lower()] = v.strip()
        raw = mapping.get("https") or mapping.get("http") or ""
    if not raw:
        return ""
    if not raw.startswith(("http://", "https://", "socks")):
        raw = f"http://{raw}"
    return raw


def detect_macos_system_proxy() -> str:
    """Read macOS system HTTPS/HTTP proxy via scutil --proxy."""
    if sys.platform != "darwin":
        return ""
    try:
        out = subprocess.check_output(
            ["scutil", "--proxy"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
    except Exception:
        return ""
    vals: dict[str, str] = {}
    for line in out.splitlines():
        m = re.match(r"^\s*([A-Za-z0-9_]+)\s*:\s*(\S+)\s*$", line)
        if m:
            vals[m.group(1)] = m.group(2)
    if vals.get("HTTPSEnable") == "1" and vals.get("HTTPSProxy") and vals.get("HTTPSPort"):
        return f"http://{vals['HTTPSProxy']}:{vals['HTTPSPort']}"
    if vals.get("HTTPEnable") == "1" and vals.get("HTTPProxy") and vals.get("HTTPPort"):
        return f"http://{vals['HTTPProxy']}:{vals['HTTPPort']}"
    return ""


def detect_local_proxy() -> str:
    """Detect local HTTP/HTTPS proxy via OS settings, env vars, or common ports."""
    sys_proxy = detect_macos_system_proxy() or detect_windows_system_proxy()
    if sys_proxy:
        return sys_proxy
    for env_key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    for host, port in (("127.0.0.1", 7897), ("127.0.0.1", 7890)):
        try:
            with socket.create_connection((host, port), timeout=0.25):
                return f"http://{host}:{port}"
        except OSError:
            continue
    return ""


def detect_platform(source: str) -> str:
    """Classify a video source path or URL into a routing platform key."""
    if not source:
        return "unknown"
    if os.path.exists(source):
        return "local"
    if not source.startswith(("http://", "https://")):
        return "local"
    host = urllib.parse.urlsplit(source).netloc.lower()
    path = urllib.parse.urlsplit(source).path.lower()
    if any(d in host for d in ("youtube.com", "youtu.be", "youtube-nocookie.com")):
        return "youtube"
    if any(d in host for d in ("bilibili.com", "b23.tv", "acg.tv")):
        return "bilibili"
    if any(
        path.endswith(ext)
        for ext in (".mp4", ".m4a", ".mp3", ".wav", ".mkv", ".mov", ".webm", ".flv", ".m3u8", ".ts")
    ):
        return "direct_media"
    return "generic"


def choose_proxy(platform: str, explicit_proxy: str | None) -> str:
    """Select default proxy routing by platform unless explicitly overridden."""
    if explicit_proxy is not None:
        return explicit_proxy
    if platform == "youtube":
        return detect_local_proxy()
    if platform in ("bilibili", "direct_media", "local"):
        return ""
    return ""


def parse_timestamp(ts: str | float | int | None) -> float | None:
    """Parse seconds, MM:SS, or HH:MM:SS timestamps into float seconds."""
    if ts is None or ts == "":
        return None
    if isinstance(ts, (int, float)):
        return float(ts)
    s = str(ts).strip()
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return float(s)
    parts = s.split(":")
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    raise ValueError(f"Invalid timestamp format: {ts}")


def parse_crop_box(raw: str) -> tuple[float, float, float, float]:
    """Parse a relative crop box 'x0,y0,x1,y1' with values in [0, 1]."""
    vals = [float(x.strip()) for x in raw.split(",")]
    if len(vals) != 4:
        raise ValueError("Crop box requires 4 comma-separated floats x0,y0,x1,y1 in [0,1]")
    x0, y0, x1, y1 = vals
    if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
        raise ValueError(f"Crop box coordinates must satisfy 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1: {raw}")
    return x0, y0, x1, y1


def fmt_ts(sec: float) -> str:
    sec_i = max(0, int(round(sec)))
    h, rem = divmod(sec_i, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def fmt_ts_tag(sec: float) -> str:
    sec_i = max(0, int(round(sec)))
    h, rem = divmod(sec_i, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}h{m:02d}m{s:02d}s"
    return f"{m:02d}m{s:02d}s"


def is_apple_silicon() -> bool:
    return sys.platform == "darwin" and py_platform.machine().lower() in ("arm64", "aarch64")


def detect_asr_backend(requested: str = "auto") -> str:
    """Resolve the best available local Whisper backend."""
    if requested != "auto":
        return requested
    if is_apple_silicon():
        try:
            import mlx_whisper  # noqa: F401
            return "mlx"
        except ImportError:
            pass
    try:
        import faster_whisper  # noqa: F401
        return "faster-whisper"
    except ImportError:
        pass
    try:
        import mlx_whisper  # noqa: F401
        return "mlx"
    except ImportError:
        pass
    raise RuntimeError(
        "No local Whisper backend installed. Install one of:\n"
        "  Apple Silicon: pip install 'agent-video-reader[mlx]'\n"
        "  Cross-platform: pip install 'agent-video-reader[faster-whisper]'\n"
        "Or pass --transcript-mode subtitles / --transcript-mode none."
    )


def build_ytdlp_base_cmd(
    platform: str,
    proxy: str,
    cookies: str | None = None,
    cookies_from_browser: str | None = None,
) -> list[str]:
    cmd = [
        *resolve_ytdlp_cmd(),
        "--no-warnings",
        "--ffmpeg-location",
        FFMPEG_BIN,
    ]
    if proxy:
        cmd += ["--proxy", proxy]
    else:
        cmd += ["--proxy", ""]
    if platform == "youtube":
        node_bin = find_node_bin()
        if node_bin:
            cmd += ["--js-runtimes", f"node:{node_bin}"]
    if cookies:
        cmd += ["--cookies", cookies]
    elif cookies_from_browser:
        cmd += ["--cookies-from-browser", cookies_from_browser]
    return cmd


def probe_local_or_direct(source: str, referer: str | None = None) -> dict[str, Any]:
    cmd = [FFMPEG_BIN, "-hide_banner"]
    if referer and source.startswith(("http://", "https://")):
        cmd += ["-headers", f"Referer: {referer}\r\n"]
    cmd += ["-i", source]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    stderr = proc.stderr
    duration = None
    m_dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
    if m_dur:
        duration = int(m_dur.group(1)) * 3600 + int(m_dur.group(2)) * 60 + float(m_dur.group(3))
    width = height = None
    m_res = re.search(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})", stderr)
    if m_res:
        width, height = int(m_res.group(1)), int(m_res.group(2))
    has_audio = "Audio:" in stderr
    has_video = "Video:" in stderr
    return {
        "platform": detect_platform(source),
        "title": Path(urllib.parse.urlsplit(source).path).stem if source.startswith("http") else Path(source).stem,
        "source": sanitize_url(source),
        "duration": duration,
        "width": width,
        "height": height,
        "has_video": has_video,
        "has_audio": has_audio,
    }


def probe_ytdlp(
    url: str,
    platform: str,
    proxy: str,
    cookies: str | None = None,
    cookies_from_browser: str | None = None,
    playlist: bool = False,
) -> dict[str, Any]:
    cmd = build_ytdlp_base_cmd(platform, proxy, cookies, cookies_from_browser)
    if playlist:
        cmd += ["--flat-playlist", "--dump-single-json", url]
    else:
        cmd += ["--no-playlist", "--dump-single-json", url]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip()
        auth_hint = None
        if "not a bot" in err.lower() or "sign in" in err.lower() or "cookies" in err.lower():
            auth_hint = (
                "Target site requested sign-in or anti-bot verification on this IP. "
                "Do not attempt to bypass verification. Provide --cookies <netscape_cookies.txt>, "
                "--cookies-from-browser chrome|safari|edge|brave, switch proxy node, or inspect in your browser."
            )
        return {
            "ok": False,
            "platform": platform,
            "proxy_used": proxy,
            "error": err[-1000:],
            "auth_required": auth_hint is not None,
            "hint": auth_hint,
        }
    data = json.loads(proc.stdout)
    if playlist and data.get("entries"):
        entries = []
        for idx, e in enumerate(data.get("entries") or [], 1):
            entries.append({
                "index": idx,
                "id": e.get("id"),
                "title": e.get("title"),
                "duration": e.get("duration"),
                "url": e.get("url") or e.get("webpage_url"),
            })
        return {
            "ok": True,
            "platform": platform,
            "is_playlist": True,
            "title": data.get("title"),
            "uploader": data.get("uploader") or data.get("channel"),
            "count": len(entries),
            "entries": entries,
        }
    chapters = [
        {"start": c.get("start_time"), "end": c.get("end_time"), "title": c.get("title")}
        for c in (data.get("chapters") or [])
    ]
    return {
        "ok": True,
        "platform": platform,
        "proxy_used": proxy,
        "id": data.get("id"),
        "title": data.get("title"),
        "uploader": data.get("uploader") or data.get("channel"),
        "upload_date": data.get("upload_date"),
        "duration": data.get("duration"),
        "webpage_url": sanitize_url(data.get("webpage_url") or url),
        "chapters": chapters,
        "subtitles_langs": sorted((data.get("subtitles") or {}).keys()),
        "auto_captions_langs": sorted((data.get("automatic_captions") or {}).keys())[:15],
        "description_preview": (data.get("description") or "")[:600],
    }


def download_media_ytdlp(
    url: str,
    platform: str,
    proxy: str,
    media_dir: Path,
    audio_only: bool = False,
    max_height: int = 720,
    cookies: str | None = None,
    cookies_from_browser: str | None = None,
) -> tuple[Path, dict[str, Any]]:
    media_dir.mkdir(parents=True, exist_ok=True)
    cmd = build_ytdlp_base_cmd(platform, proxy, cookies, cookies_from_browser)
    if audio_only:
        fmt = "bestaudio[ext=m4a]/bestaudio/best"
        out_tmpl = str(media_dir / "source.%(ext)s")
    else:
        fmt = (
            f"bestvideo[height<={max_height}][vcodec^=avc1]+bestaudio[ext=m4a]/"
            f"bestvideo[height<={max_height}][ext=mp4]+bestaudio[ext=m4a]/"
            f"bestvideo[height<={max_height}]+bestaudio/"
            f"best[height<={max_height}]/best"
        )
        out_tmpl = str(media_dir / "source.%(ext)s")
    cmd += [
        "--no-playlist",
        "-f",
        fmt,
        "--write-info-json",
        "-o",
        out_tmpl,
    ]
    if not audio_only:
        cmd += ["--merge-output-format", "mp4"]
    cmd.append(url)
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip()
        raise RuntimeError(f"yt-dlp download failed ({proc.returncode}): {err[-1200:]}")

    info: dict[str, Any] = {}
    info_files = list(media_dir.glob("source*.info.json"))
    if info_files:
        try:
            raw_info = json.loads(info_files[0].read_text(encoding="utf-8"))
            info = {
                "platform": platform,
                "id": raw_info.get("id"),
                "title": raw_info.get("title"),
                "uploader": raw_info.get("uploader") or raw_info.get("channel"),
                "upload_date": raw_info.get("upload_date"),
                "duration": raw_info.get("duration"),
                "webpage_url": sanitize_url(raw_info.get("webpage_url") or url),
                "chapters": [
                    {"start": c.get("start_time"), "end": c.get("end_time"), "title": c.get("title")}
                    for c in (raw_info.get("chapters") or [])
                ],
                "subtitles_langs": sorted((raw_info.get("subtitles") or {}).keys()),
                "description_preview": (raw_info.get("description") or "")[:600],
            }
        except Exception:
            pass

    media_files = [
        p
        for p in sorted(media_dir.iterdir())
        if p.is_file() and not p.name.endswith((".json", ".part", ".ytdl", ".vtt", ".srt"))
    ]
    if not media_files:
        raise RuntimeError(f"yt-dlp finished but no media file found in {media_dir}")
    mp4s = [p for p in media_files if p.suffix.lower() == ".mp4"]
    return (mp4s[0] if mp4s else media_files[0]), info


def try_download_subtitles(
    url: str,
    platform: str,
    proxy: str,
    sub_dir: Path,
    lang_pref: str = "zh-Hans,zh-CN,zh,en",
    include_auto: bool = False,
    cookies: str | None = None,
    cookies_from_browser: str | None = None,
) -> list[dict[str, Any]] | None:
    sub_dir.mkdir(parents=True, exist_ok=True)
    cmd = build_ytdlp_base_cmd(platform, proxy, cookies, cookies_from_browser)
    cmd += [
        "--no-playlist",
        "--skip-download",
        "--write-subs",
        "--sub-langs",
        lang_pref,
        "--sub-format",
        "vtt/srt/best",
        "--convert-subs",
        "vtt",
        "-o",
        str(sub_dir / "sub.%(ext)s"),
    ]
    if include_auto:
        cmd.append("--write-auto-subs")
    cmd.append(url)
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        return None
    vtts = sorted(sub_dir.glob("*.vtt"))
    if not vtts:
        return None
    return parse_vtt_segments(vtts[0])


def parse_vtt_segments(vtt_path: Path) -> list[dict[str, Any]]:
    """Parse WebVTT cues into deduplicated timestamped segments."""
    text = vtt_path.read_text(encoding="utf-8", errors="ignore")
    blocks = re.split(r"\r?\n\r?\n+", text)
    ts_re = re.compile(
        r"(\d{1,2}:)?(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(\d{1,2}:)?(\d{2}):(\d{2})[.,](\d{3})"
    )
    segments: list[dict[str, Any]] = []
    last_text = ""

    def to_sec(h_s: str | None, m_s: str, s_s: str, ms_s: str) -> float:
        h = int(h_s[:-1]) if h_s else 0
        return h * 3600 + int(m_s) * 60 + int(s_s) + int(ms_s) / 1000.0

    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        ts_idx = -1
        m = None
        for i, ln in enumerate(lines):
            m = ts_re.search(ln)
            if m:
                ts_idx = i
                break
        if ts_idx < 0 or not m:
            continue
        start = to_sec(m.group(1), m.group(2), m.group(3), m.group(4))
        end = to_sec(m.group(5), m.group(6), m.group(7), m.group(8))
        raw_body = " ".join(lines[ts_idx + 1 :])
        clean = re.sub(r"<[^>]+>", "", raw_body)
        clean = re.sub(r"\s+", " ", clean).strip()
        if not clean or clean == last_text:
            continue
        last_text = clean
        segments.append({"start": round(start, 2), "end": round(end, 2), "text": clean})
    return segments


def load_audio_pcm(
    source: str,
    referer: str | None = None,
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> np.ndarray:
    cmd = [FFMPEG_BIN, "-loglevel", "error"]
    if referer and source.startswith(("http://", "https://")):
        cmd += ["-headers", f"Referer: {referer}\r\n"]
    if start_sec is not None and start_sec > 0:
        cmd += ["-ss", f"{start_sec:.3f}"]
    cmd += ["-i", source]
    if end_sec is not None:
        dur = end_sec - (start_sec or 0.0)
        if dur > 0:
            cmd += ["-t", f"{dur:.3f}"]
    cmd += [
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-f",
        "s16le",
        "-acodec",
        "pcm_s16le",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        raise RuntimeError(
            f"ffmpeg audio decode failed ({proc.returncode}): {proc.stderr.decode('utf-8', 'ignore')[-800:]}"
        )
    return np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe_local_whisper(
    source: str,
    language: str = "auto",
    model: str | None = None,
    prompt: str | None = None,
    referer: str | None = None,
    start_sec: float | None = None,
    end_sec: float | None = None,
    asr_backend: str = "auto",
    hf_endpoint: str | None = None,
) -> dict[str, Any]:
    if hf_endpoint:
        os.environ["HF_ENDPOINT"] = hf_endpoint

    backend = detect_asr_backend(asr_backend)
    t0 = time.time()
    audio = load_audio_pcm(source, referer=referer, start_sec=start_sec, end_sec=end_sec)
    dur_s = len(audio) / 16000.0
    print(f"[video-reader] Decoded {dur_s:.1f}s audio in {time.time() - t0:.1f}s", file=sys.stderr)
    if dur_s < 0.3:
        return {"language": language, "duration": round(dur_s, 2), "segments": [], "text": "", "backend": backend}

    peak = float(np.max(np.abs(audio)))
    if 0.005 < peak < 0.25:
        audio = audio * (0.6 / peak)

    lang_arg = None if language in ("auto", "", None) else language
    init_prompt = prompt
    if init_prompt is None and lang_arg == "zh":
        init_prompt = "以下是一段中文课程或技术视频讲解，请使用标准简体中文和准确标点符号转写。"

    offset = start_sec or 0.0
    t1 = time.time()
    segments: list[dict[str, Any]] = []
    detected_lang = language

    if backend == "mlx":
        import mlx_whisper

        chosen_model = model or DEFAULT_MLX_MODEL
        kwargs: dict[str, Any] = {
            "path_or_hf_repo": chosen_model,
            "verbose": False,
            "condition_on_previous_text": False,
            "hallucination_silence_threshold": 2.0,
            "compression_ratio_threshold": 2.2,
        }
        if lang_arg is not None:
            kwargs["language"] = lang_arg
        if init_prompt:
            kwargs["initial_prompt"] = init_prompt
        result = mlx_whisper.transcribe(audio, **kwargs)
        detected_lang = result.get("language") or language
        for seg in result.get("segments", []):
            txt = (seg.get("text") or "").strip()
            if not txt:
                continue
            segments.append({
                "start": round(float(seg["start"]) + offset, 2),
                "end": round(float(seg["end"]) + offset, 2),
                "text": txt,
            })
        source_label = f"mlx-whisper:{chosen_model}"
    elif backend == "faster-whisper":
        from faster_whisper import WhisperModel

        chosen_model = model or DEFAULT_FASTER_WHISPER_MODEL
        fw_model = WhisperModel(chosen_model, device="auto", compute_type="default")
        raw_segs, fw_info = fw_model.transcribe(
            audio,
            language=lang_arg,
            initial_prompt=init_prompt,
            condition_on_previous_text=False,
            vad_filter=True,
        )
        detected_lang = getattr(fw_info, "language", None) or language
        for seg in raw_segs:
            txt = (seg.text or "").strip()
            if not txt:
                continue
            segments.append({
                "start": round(float(seg.start) + offset, 2),
                "end": round(float(seg.end) + offset, 2),
                "text": txt,
            })
        source_label = f"faster-whisper:{chosen_model}"
    else:
        raise ValueError(f"Unsupported ASR backend: {backend}")

    print(
        f"[video-reader] Transcribed {len(segments)} segments via {backend} "
        f"(lang={detected_lang}) in {time.time() - t1:.1f}s",
        file=sys.stderr,
    )
    return {
        "language": detected_lang,
        "duration": round(dur_s, 2),
        "segments": segments,
        "text": " ".join(s["text"] for s in segments),
        "backend": backend,
        "transcript_source": source_label,
    }


def compute_visual_diff(prev_gray: np.ndarray, curr_gray: np.ndarray) -> tuple[float, float, float]:
    """Return (global_mad, max_6x4_tile_mad, max_6x4_tile_changed_frac) on grayscale frames."""
    diff = np.abs(curr_gray.astype(np.float32) - prev_gray.astype(np.float32))
    global_mad = float(np.mean(diff))
    h, w = diff.shape
    th, tw = max(1, h // 4), max(1, w // 6)
    tile_max = 0.0
    tile_frac_max = 0.0
    for r in range(4):
        for c in range(6):
            patch = diff[r * th : (r + 1) * th, c * tw : (c + 1) * tw]
            if patch.size:
                m = float(np.mean(patch))
                if m > tile_max:
                    tile_max = m
                frac = float(np.mean(patch > 24.0))
                if frac > tile_frac_max:
                    tile_frac_max = frac
    return global_mad, tile_max, tile_frac_max


def extract_dedup_keyframes(
    video_source: str,
    frames_dir: Path,
    prefix: str = "k",
    interval_sec: float | None = None,
    max_frames: int = 36,
    global_thresh: float = 4.5,
    tile_thresh: float = 9.0,
    tile_frac_thresh: float = 0.045,
    min_gap_sec: float = 2.5,
    referer: str | None = None,
    start_sec: float | None = None,
    end_sec: float | None = None,
    duration_hint: float | None = None,
) -> list[dict[str, Any]]:
    """Sample frames via ffmpeg and perceptually deduplicate into pure-ASCII JPEGs."""
    frames_dir.mkdir(parents=True, exist_ok=True)
    if interval_sec is None:
        eff_dur = (
            (end_sec - (start_sec or 0.0))
            if end_sec is not None
            else (duration_hint or 600.0)
        )
        if eff_dur <= 180:
            interval_sec = 2.0
        elif eff_dur <= 900:
            interval_sec = 3.0
        elif eff_dur <= 2400:
            interval_sec = 4.0
        else:
            interval_sec = 5.0

    with tempfile.TemporaryDirectory(prefix="vr_cand_") as tmp_s:
        tmp_dir = Path(tmp_s)
        cmd = [FFMPEG_BIN, "-loglevel", "error"]
        if referer and video_source.startswith(("http://", "https://")):
            cmd += ["-headers", f"Referer: {referer}\r\n"]
        if start_sec is not None and start_sec > 0:
            cmd += ["-ss", f"{start_sec:.3f}"]
        cmd += ["-i", video_source]
        if end_sec is not None:
            dur = end_sec - (start_sec or 0.0)
            if dur > 0:
                cmd += ["-t", f"{dur:.3f}"]
        vf = f"fps=1/{interval_sec:g},scale='min(1280,iw)':-2"
        cmd += ["-vf", vf, "-q:v", "4", str(tmp_dir / "c_%05d.jpg")]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if proc.returncode != 0:
            print(
                f"[video-reader] Warning: keyframe extraction returned {proc.returncode}: "
                f"{proc.stderr.decode('utf-8', 'ignore')[-400:]}",
                file=sys.stderr,
            )
            return []

        cand_files = sorted(tmp_dir.glob("c_*.jpg"))
        if not cand_files:
            return []

        offset = start_sec or 0.0
        kept: list[dict[str, Any]] = []
        prev_gray = None
        last_ts = -1e9

        for idx, fp in enumerate(cand_files):
            ts = offset + idx * interval_sec
            img = cv2.imread(str(fp))
            if img is None:
                continue
            small = cv2.resize(img, (320, 180), interpolation=cv2.INTER_AREA)
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            if prev_gray is None:
                score = 999.0
                g_mad, t_mad, t_frac = 999.0, 999.0, 1.0
                is_new = True
            else:
                g_mad, t_mad, t_frac = compute_visual_diff(prev_gray, gray)
                score = max(g_mad, t_mad * 0.55, t_frac * 160.0)
                is_new = (
                    g_mad >= global_thresh
                    or t_mad >= tile_thresh
                    or t_frac >= tile_frac_thresh
                ) and (ts - last_ts >= min_gap_sec)
            if is_new:
                kept.append({
                    "tmp_path": fp,
                    "timestamp": round(ts, 2),
                    "score": round(score, 2),
                    "global_mad": round(g_mad, 2),
                    "tile_mad": round(t_mad, 2),
                    "tile_frac": round(t_frac, 4),
                })
                prev_gray = gray
                last_ts = ts

        if len(kept) > max_frames and max_frames >= 3:
            first = kept[0]
            last = kept[-1]
            middle = kept[1:-1]
            middle_ranked = sorted(middle, key=lambda x: x["score"], reverse=True)[: max_frames - 2]
            selected = [first] + sorted(middle_ranked, key=lambda x: x["timestamp"]) + [last]
        else:
            selected = kept

        results: list[dict[str, Any]] = []
        for i, item in enumerate(selected, 1):
            fname = f"{prefix}{i:02d}.jpg"
            out_path = frames_dir / fname
            with Image.open(item["tmp_path"]) as im:
                im = im.convert("RGB")
                if im.width > 1280 or im.height > 720:
                    im.thumbnail((1280, 720), Image.Resampling.LANCZOS)
                im.save(out_path, format="JPEG", quality=82, optimize=True)
                w, h = im.size
            results.append({
                "id": f"{prefix}{i:02d}",
                "filename": fname,
                "rel_path": f"{frames_dir.name}/{fname}",
                "timestamp": item["timestamp"],
                "time_str": fmt_ts(item["timestamp"]),
                "width": w,
                "height": h,
                "diff_score": item["score"],
            })
        return results


def load_mono_font(size: int = 18) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def make_contact_sheets(
    frames: list[dict[str, Any]],
    base_dir: Path,
    sheet_prefix: str = "contact_sheet",
    cols: int = 3,
    rows: int = 3,
) -> list[str]:
    if not frames:
        return []
    per_sheet = cols * rows
    tile_w, tile_h = 640, 360
    bar_h = 28
    cell_h = tile_h + bar_h
    sheets: list[str] = []
    font = load_mono_font(18)

    for s_idx in range(0, len(frames), per_sheet):
        batch = frames[s_idx : s_idx + per_sheet]
        actual_rows = math.ceil(len(batch) / cols)
        canvas = Image.new("RGB", (cols * tile_w, actual_rows * cell_h), (18, 18, 22))
        draw = ImageDraw.Draw(canvas)
        for i, item in enumerate(batch):
            r, c = divmod(i, cols)
            x0, y0 = c * tile_w, r * cell_h
            img_path = base_dir / item["rel_path"]
            if img_path.exists():
                with Image.open(img_path) as im:
                    im = im.convert("RGB")
                    im.thumbnail((tile_w - 4, tile_h - 4), Image.Resampling.LANCZOS)
                    px = x0 + (tile_w - im.width) // 2
                    py = y0 + bar_h + (tile_h - im.height) // 2
                    canvas.paste(im, (px, py))
            draw.rectangle([x0, y0, x0 + tile_w - 1, y0 + bar_h - 1], fill=(32, 36, 46))
            label = f"{item['id']} @ {item['time_str']}"
            draw.text((x0 + 10, y0 + 4), label, fill=(240, 244, 255), font=font)
            draw.rectangle([x0, y0, x0 + tile_w - 1, y0 + cell_h - 1], outline=(70, 76, 90), width=1)
        sheet_num = s_idx // per_sheet + 1
        sheet_name = f"{sheet_prefix}_{sheet_num:02d}.jpg"
        canvas.save(base_dir / sheet_name, format="JPEG", quality=84, optimize=True)
        sheets.append(sheet_name)
    return sheets


def grab_single_frame(
    source: str,
    ts_sec: float,
    referer: str | None = None,
) -> np.ndarray | None:
    cmd = [FFMPEG_BIN, "-loglevel", "error"]
    if referer and source.startswith(("http://", "https://")):
        cmd += ["-headers", f"Referer: {referer}\r\n"]
    cmd += [
        "-ss",
        f"{max(0.0, ts_sec):.3f}",
        "-i",
        source,
        "-frames:v",
        "1",
        "-f",
        "image2pipe",
        "-vcodec",
        "png",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0 or not proc.stdout:
        return None
    arr = np.frombuffer(proc.stdout, dtype=np.uint8)
    return cv2.imdecode(arr, cv2.IMREAD_COLOR)


def grab_composite_frame(
    source: str,
    center_sec: float,
    span_sec: float = 8.0,
    samples: int = 5,
    percentile: float = 80.0,
    referer: str | None = None,
) -> np.ndarray | None:
    """Temporal high-percentile composite to remove a dark-clothed speaker blocking a blackboard."""
    half = span_sec / 2.0
    if samples <= 1:
        times = [max(0.0, center_sec)]
    else:
        times = [max(0.0, center_sec - half + i * span_sec / (samples - 1)) for i in range(samples)]
    imgs = []
    base_shape = None
    for t in times:
        im = grab_single_frame(source, t, referer=referer)
        if im is not None:
            if base_shape is None:
                base_shape = im.shape
            elif im.shape != base_shape:
                im = cv2.resize(im, (base_shape[1], base_shape[0]))
            imgs.append(im)
    if not imgs:
        return None
    if len(imgs) == 1:
        return imgs[0]
    stack = np.stack(imgs, axis=0)
    return np.percentile(stack, percentile, axis=0).astype(np.uint8)


def crop_relative(img: np.ndarray, crop_box: tuple[float, float, float, float]) -> np.ndarray:
    h, w = img.shape[:2]
    x0, y0, x1, y1 = crop_box
    ix0 = max(0, min(w - 1, int(round(x0 * w))))
    iy0 = max(0, min(h - 1, int(round(y0 * h))))
    ix1 = max(ix0 + 1, min(w, int(round(x1 * w))))
    iy1 = max(iy0 + 1, min(h, int(round(y1 * h))))
    return img[iy0:iy1, ix0:ix1]


def save_bgr_jpeg(
    img: np.ndarray,
    out_path: Path,
    max_w: int = 1280,
    max_h: int = 720,
    quality: int = 84,
) -> tuple[int, int]:
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    im = Image.fromarray(rgb)
    if im.width > max_w or im.height > max_h:
        im.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    im.save(out_path, format="JPEG", quality=quality, optimize=True)
    return im.size


def resolve_board_regions(
    layout: str,
    custom_crops: list[str] | None = None,
) -> list[tuple[str, tuple[float, float, float, float]]]:
    if custom_crops:
        return [(f"b{idx}", parse_crop_box(raw)) for idx, raw in enumerate(custom_crops, 1)]
    if layout == "none":
        return []
    if layout == "center":
        return [("c", (0.30, 0.22, 0.70, 0.70))]
    return [("L", (0.06, 0.14, 0.50, 0.78)), ("R", (0.48, 0.18, 0.90, 0.72))]


def extract_board_composites(
    cam_url: str,
    boards_dir: Path,
    duration: float,
    layout: str = "dual",
    custom_crops: list[str] | None = None,
    step_sec: float = 240.0,
    referer: str | None = None,
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> list[dict[str, Any]]:
    regions = resolve_board_regions(layout, custom_crops=custom_crops)
    if not regions or duration <= 0:
        return []
    t_start = start_sec if start_sec is not None else min(60.0, duration / 4.0)
    t_end = end_sec if end_sec is not None else max(t_start, duration - 20.0)
    if t_end < t_start:
        t_start = start_sec or 0.0
        t_end = end_sec if end_sec is not None else duration

    timestamps = []
    cur = t_start
    while cur <= t_end:
        timestamps.append(cur)
        cur += step_sec
    if not timestamps:
        timestamps = [max(0.0, duration / 2.0)]

    boards_dir.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    idx = 0
    for ts in timestamps:
        comp = grab_composite_frame(cam_url, ts, span_sec=8.0, samples=5, percentile=80.0, referer=referer)
        if comp is None:
            continue
        for tag, box in regions:
            idx += 1
            cropped = crop_relative(comp, box)
            fname = f"bb_{idx:02d}_{tag}_{fmt_ts_tag(ts)}.jpg"
            w, h = save_bgr_jpeg(cropped, boards_dir / fname, max_w=1280, max_h=720, quality=84)
            items.append({
                "id": f"bb{idx:02d}_{tag}",
                "filename": fname,
                "rel_path": f"{boards_dir.name}/{fname}",
                "timestamp": round(ts, 2),
                "time_str": fmt_ts(ts),
                "region": tag,
                "width": w,
                "height": h,
            })
    return items


def build_timeline_markdown(
    meta: dict[str, Any],
    segments: list[dict[str, Any]],
    frames: list[dict[str, Any]],
    contact_sheets: list[str],
    boards: list[dict[str, Any]],
    board_sheets: list[str],
) -> str:
    lines: list[str] = []
    title = meta.get("title") or "Untitled Video"
    lines.append(f"# Video Multimodal Timeline: {title}")
    lines.append("")
    lines.append("## Metadata")
    lines.append(f"- Platform: `{meta.get('platform', 'unknown')}`")
    if meta.get("uploader"):
        lines.append(f"- Uploader: {meta['uploader']}")
    if meta.get("duration") is not None:
        lines.append(f"- Duration: {fmt_ts(float(meta['duration']))} ({float(meta['duration']):.1f}s)")
    if meta.get("language"):
        lines.append(f"- Language: `{meta['language']}`")
    if meta.get("transcript_source"):
        lines.append(f"- Transcript source: `{meta['transcript_source']}`")
    if meta.get("webpage_url"):
        lines.append(f"- URL: {meta['webpage_url']}")
    if meta.get("chapters"):
        lines.append("- Chapters:")
        for ch in meta["chapters"]:
            lines.append(f"  - `{fmt_ts(float(ch.get('start') or 0))}` {ch.get('title', '')}")
    lines.append("")

    lines.append("## Visual Index (Inspect Contact Sheets First With Your Image Viewer Tool)")
    if contact_sheets:
        lines.append(f"- Keyframe contact sheets ({len(frames)} deduplicated frames):")
        for cs in contact_sheets:
            lines.append(f"  - `{cs}`")
    else:
        lines.append("- Keyframe contact sheets: none (audio-only or no video stream)")
    if board_sheets:
        lines.append(f"- Blackboard composite sheets ({len(boards)} board snapshots):")
        for bs in board_sheets:
            lines.append(f"  - `{bs}`")
    lines.append("")

    lines.append("## Chronological Transcript Aligned with Keyframes")
    lines.append("")

    if not frames:
        for seg in segments:
            lines.append(f"[{fmt_ts(seg['start'])} - {fmt_ts(seg['end'])}] {seg['text']}")
        return "\n".join(lines) + "\n"

    f_idx = 0
    for seg in segments:
        while f_idx < len(frames) and frames[f_idx]["timestamp"] <= seg["start"] + 1.0:
            fr = frames[f_idx]
            lines.append(f"### [{fr['id']}] {fr['time_str']} (`{fr['rel_path']}`)")
            lines.append("")
            f_idx += 1
        lines.append(f"[{fmt_ts(seg['start'])} - {fmt_ts(seg['end'])}] {seg['text']}")
    while f_idx < len(frames):
        fr = frames[f_idx]
        lines.append("")
        lines.append(f"### [{fr['id']}] {fr['time_str']} (`{fr['rel_path']}`)")
        f_idx += 1

    if boards:
        lines.append("")
        lines.append("## Blackboard Composite Snapshots")
        for b in boards:
            lines.append(f"- `{b['id']}` @ `{b['time_str']}` -> `{b['rel_path']}`")
    return "\n".join(lines) + "\n"


def count_cjk(text: str) -> int:
    return len(re.findall(r"[\u4e00-\u9fff]", text))


def audit_markdown(
    md_path: Path,
    transcript_path: Path | None = None,
    strict_style: bool = False,
) -> dict[str, Any]:
    text = md_path.read_text(encoding="utf-8")
    base_dir = md_path.parent
    issues: list[str] = []

    img_matches = re.findall(r"!\[[^\]]*\]\(([^)]+)\)", text)
    referenced_paths: set[Path] = set()
    asset_dirs: set[Path] = set()
    for raw_target in img_matches:
        target = raw_target.strip()
        if target.startswith(("http://", "https://")):
            continue
        if target.startswith("./"):
            issues.append(f"Image path has './' prefix: {target}")
        if " " in target:
            issues.append(f"Image path contains space: {target}")
        if not target.isascii():
            issues.append(f"Image path is not pure ASCII: {target}")
        full = (base_dir / target).resolve()
        if not full.exists():
            issues.append(f"Missing image file: {target}")
        else:
            referenced_paths.add(full)
            if full.parent != base_dir.resolve():
                asset_dirs.add(full.parent)

    orphan_images: list[str] = []
    for adir in sorted(asset_dirs):
        for p in sorted(adir.iterdir()):
            if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
                if p.resolve() not in referenced_paths:
                    orphan_images.append(p.relative_to(base_dir).as_posix())
    if orphan_images:
        issues.append(f"Orphan unreferenced images ({len(orphan_images)}): {orphan_images[:10]}")

    stripped = re.sub(r"```.*?```", "", text, flags=re.S)
    stripped = re.sub(r"`[^`\n]+`", "", stripped)
    display_count = len(re.findall(r"(?<!\\)\$\$", stripped))
    if display_count % 2 != 0:
        issues.append(f"Unbalanced display math '$$' delimiters: count={display_count}")
    no_display = re.sub(r"(?<!\\)\$\$", "", stripped)
    inline_count = len(re.findall(r"(?<!\\)\$", no_display))
    if inline_count % 2 != 0:
        issues.append(f"Unbalanced inline math '$' delimiters: count={inline_count}")

    leak_patterns = [
        (r"auth_key=[A-Za-z0-9._-]{8,}", "auth_key"),
        (r"SESSDATA=[A-Za-z0-9%._-]{8,}", "SESSDATA"),
        (r"bili_jct=[A-Za-z0-9%._-]{8,}", "bili_jct"),
        (r"sk-[A-Za-z0-9]{20,}", "sk-token"),
        (r"gh[op]_[A-Za-z0-9]{20,}", "github-token"),
        (r"Bearer\s+[A-Za-z0-9._-]{20,}", "Bearer-token"),
    ]
    for pat, label in leak_patterns:
        if re.search(pat, text):
            issues.append(f"Possible secret/token leak detected: {label}")

    if strict_style:
        if "~" in stripped or "\uff5e" in stripped:
            issues.append("Forbidden tilde found outside code spans")
        emoji_re = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
        if emoji_re.search(stripped):
            issues.append("Forbidden emoji/status icon found outside code spans")

    retention_info = None
    if transcript_path and transcript_path.exists():
        tr_text = transcript_path.read_text(encoding="utf-8")
        tr_cjk = count_cjk(tr_text)
        md_cjk = count_cjk(text)
        ratio = round(md_cjk / tr_cjk, 4) if tr_cjk > 0 else None
        retention_info = {
            "transcript_cjk": tr_cjk,
            "markdown_cjk": md_cjk,
            "ratio": ratio,
        }

    return {
        "ok": len(issues) == 0,
        "markdown": str(md_path),
        "images_referenced": len(img_matches),
        "orphan_images": len(orphan_images),
        "cjk_total": count_cjk(text),
        "retention": retention_info,
        "issues": issues,
    }


def run_probe(
    source: str,
    *,
    proxy: str | None = None,
    cookies: str | None = None,
    cookies_from_browser: str | None = None,
    referer: str | None = None,
    playlist: bool = False,
) -> dict[str, Any]:
    platform = detect_platform(source)
    chosen_proxy = choose_proxy(platform, proxy)
    if platform in ("local", "direct_media"):
        res = probe_local_or_direct(source, referer=referer)
        res["ok"] = True
        return res
    return probe_ytdlp(
        source,
        platform=platform,
        proxy=chosen_proxy,
        cookies=cookies,
        cookies_from_browser=cookies_from_browser,
        playlist=playlist,
    )


def run_ingest(
    outdir: str | Path,
    *,
    source: str | None = None,
    title: str | None = None,
    cam_url: str | None = None,
    ppt_url: str | None = None,
    board_layout: str = "dual",
    board_crops: list[str] | None = None,
    board_interval: float = 240.0,
    transcript_mode: str = "asr",
    asr_backend: str = "auto",
    language: str = "auto",
    model: str | None = None,
    prompt: str | None = None,
    hf_endpoint: str | None = None,
    audio_only: bool = False,
    max_height: int = 720,
    interval: float | None = None,
    max_frames: int = 36,
    global_thresh: float = 4.5,
    tile_thresh: float = 9.0,
    start: str | None = None,
    end: str | None = None,
    keep_media: bool = False,
    proxy: str | None = None,
    cookies: str | None = None,
    cookies_from_browser: str | None = None,
    referer: str | None = None,
) -> dict[str, Any]:
    out_path = Path(outdir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    start_sec = parse_timestamp(start)
    end_sec = parse_timestamp(end)

    dual_mode = bool(cam_url and ppt_url)
    if not dual_mode and not source:
        raise ValueError("Provide either source or both cam_url and ppt_url")

    t_all = time.time()
    meta: dict[str, Any] = {}
    frames: list[dict[str, Any]] = []
    contact_sheets: list[str] = []
    boards: list[dict[str, Any]] = []
    board_sheets: list[str] = []
    segments: list[dict[str, Any]] = []
    media_dir = out_path / "_media"
    downloaded_cleanup = False

    try:
        if dual_mode:
            assert cam_url and ppt_url
            eff_referer = referer
            cam_probe = probe_local_or_direct(cam_url, referer=eff_referer)
            dur = cam_probe.get("duration") or 2700.0
            meta = {
                "platform": "dual-stream",
                "title": title or "Dual-Stream Lecture",
                "duration": dur,
                "cam_source": sanitize_url(cam_url),
                "ppt_source": sanitize_url(ppt_url),
            }
            if transcript_mode != "none":
                tr = transcribe_local_whisper(
                    cam_url,
                    language=language,
                    model=model,
                    prompt=prompt,
                    referer=eff_referer,
                    start_sec=start_sec,
                    end_sec=end_sec,
                    asr_backend=asr_backend,
                    hf_endpoint=hf_endpoint,
                )
                segments = tr["segments"]
                meta["language"] = tr["language"]
                meta["transcript_source"] = tr["transcript_source"]
            if not audio_only:
                frames = extract_dedup_keyframes(
                    ppt_url,
                    out_path / "frames",
                    prefix="p",
                    interval_sec=interval or 4.0,
                    max_frames=max_frames,
                    global_thresh=global_thresh,
                    tile_thresh=tile_thresh,
                    referer=eff_referer,
                    start_sec=start_sec,
                    end_sec=end_sec,
                    duration_hint=dur,
                )
                contact_sheets = make_contact_sheets(frames, out_path, sheet_prefix="contact_sheet_ppt")
                boards = extract_board_composites(
                    cam_url,
                    out_path / "boards",
                    duration=dur,
                    layout=board_layout,
                    custom_crops=board_crops,
                    step_sec=board_interval,
                    referer=eff_referer,
                    start_sec=start_sec,
                    end_sec=end_sec,
                )
                board_sheets = make_contact_sheets(boards, out_path, sheet_prefix="contact_sheet_board")
        else:
            assert source is not None
            platform = detect_platform(source)
            chosen_proxy = choose_proxy(platform, proxy)
            eff_referer = referer

            if platform in ("local", "direct_media"):
                local_media = source
                pinfo = probe_local_or_direct(source, referer=eff_referer)
                meta = pinfo
                if title:
                    meta["title"] = title
            else:
                local_media_path, yinfo = download_media_ytdlp(
                    source,
                    platform=platform,
                    proxy=chosen_proxy,
                    media_dir=media_dir,
                    audio_only=audio_only,
                    max_height=max_height,
                    cookies=cookies,
                    cookies_from_browser=cookies_from_browser,
                )
                downloaded_cleanup = not keep_media
                local_media = str(local_media_path)
                meta = yinfo
                if title:
                    meta["title"] = title

                if transcript_mode in ("subtitles", "auto"):
                    subs = try_download_subtitles(
                        source,
                        platform=platform,
                        proxy=chosen_proxy,
                        sub_dir=out_path / "_subs",
                        include_auto=(transcript_mode == "subtitles"),
                        cookies=cookies,
                        cookies_from_browser=cookies_from_browser,
                    )
                    if subs:
                        if start_sec is not None:
                            subs = [s for s in subs if s["end"] >= start_sec]
                        if end_sec is not None:
                            subs = [s for s in subs if s["start"] <= end_sec]
                        segments = subs
                        meta["transcript_source"] = "platform-subtitles"
                    shutil.rmtree(out_path / "_subs", ignore_errors=True)

            if transcript_mode != "none" and not segments:
                tr = transcribe_local_whisper(
                    local_media,
                    language=language,
                    model=model,
                    prompt=prompt,
                    referer=eff_referer,
                    start_sec=start_sec,
                    end_sec=end_sec,
                    asr_backend=asr_backend,
                    hf_endpoint=hf_endpoint,
                )
                segments = tr["segments"]
                meta["language"] = tr["language"]
                meta["transcript_source"] = tr["transcript_source"]

            has_video = meta.get("has_video", True)
            if not audio_only and has_video:
                frames = extract_dedup_keyframes(
                    local_media,
                    out_path / "frames",
                    prefix="k",
                    interval_sec=interval,
                    max_frames=max_frames,
                    global_thresh=global_thresh,
                    tile_thresh=tile_thresh,
                    referer=eff_referer if platform == "direct_media" else None,
                    start_sec=start_sec,
                    end_sec=end_sec,
                    duration_hint=meta.get("duration"),
                )
                contact_sheets = make_contact_sheets(frames, out_path, sheet_prefix="contact_sheet")
    finally:
        if downloaded_cleanup and media_dir.exists():
            shutil.rmtree(media_dir, ignore_errors=True)

    tr_txt = (
        "\n".join(f"[{fmt_ts(s['start'])} - {fmt_ts(s['end'])}] {s['text']}" for s in segments)
        + ("\n" if segments else "")
    )
    (out_path / "transcript.txt").write_text(tr_txt, encoding="utf-8")
    (out_path / "transcript.json").write_text(
        json.dumps({"language": meta.get("language"), "segments": segments}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    timeline_md = build_timeline_markdown(meta, segments, frames, contact_sheets, boards, board_sheets)
    (out_path / "timeline.md").write_text(timeline_md, encoding="utf-8")

    manifest = {
        "ok": True,
        "outdir": str(out_path),
        "elapsed_sec": round(time.time() - t_all, 1),
        "meta": meta,
        "transcript_segments": len(segments),
        "transcript_cjk": count_cjk(tr_txt),
        "transcript_chars": len(tr_txt),
        "keyframes": frames,
        "contact_sheets": contact_sheets,
        "boards": boards,
        "board_sheets": board_sheets,
        "files": {
            "timeline": str(out_path / "timeline.md"),
            "transcript_txt": str(out_path / "transcript.txt"),
            "transcript_json": str(out_path / "transcript.json"),
        },
    }
    (out_path / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def run_grab(
    source: str,
    outdir: str | Path,
    timestamps: str,
    *,
    prefix: str = "grab",
    composite: bool = False,
    composite_span: float = 8.0,
    composite_samples: int = 5,
    crop: str | None = None,
    max_height: int = 720,
    proxy: str | None = None,
    cookies: str | None = None,
    cookies_from_browser: str | None = None,
    referer: str | None = None,
) -> dict[str, Any]:
    out_path = Path(outdir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    platform = detect_platform(source)
    chosen_proxy = choose_proxy(platform, proxy)
    eff_referer = referer

    temp_media_dir = None
    work_source = source
    try:
        if platform not in ("local", "direct_media"):
            temp_media_dir = Path(tempfile.mkdtemp(prefix="vr_grab_"))
            dl_path, _ = download_media_ytdlp(
                source,
                platform=platform,
                proxy=chosen_proxy,
                media_dir=temp_media_dir,
                audio_only=False,
                max_height=max_height,
                cookies=cookies,
                cookies_from_browser=cookies_from_browser,
            )
            work_source = str(dl_path)
            eff_referer = None

        crop_box = parse_crop_box(crop) if crop else None
        ts_list = [parse_timestamp(t) for t in timestamps.split(",") if t.strip()]
        outputs = []
        for i, ts in enumerate(ts_list, 1):
            assert ts is not None
            if composite:
                img = grab_composite_frame(
                    work_source,
                    center_sec=ts,
                    span_sec=composite_span,
                    samples=composite_samples,
                    percentile=80.0,
                    referer=eff_referer,
                )
            else:
                img = grab_single_frame(work_source, ts, referer=eff_referer)
            if img is None:
                outputs.append({"timestamp": ts, "ok": False})
                continue
            if crop_box:
                img = crop_relative(img, crop_box)
            fname = f"{prefix}_{i:02d}_{fmt_ts_tag(ts)}.jpg"
            w, h = save_bgr_jpeg(img, out_path / fname, max_w=1280, max_h=720, quality=85)
            outputs.append({
                "ok": True,
                "timestamp": ts,
                "time_str": fmt_ts(ts),
                "path": str(out_path / fname),
                "filename": fname,
                "width": w,
                "height": h,
                "composite": bool(composite),
            })
        return {"ok": True, "outputs": outputs}
    finally:
        if temp_media_dir and temp_media_dir.exists():
            shutil.rmtree(temp_media_dir, ignore_errors=True)


def cmd_probe(args: argparse.Namespace) -> int:
    res = run_probe(
        args.source,
        proxy=args.proxy,
        cookies=args.cookies,
        cookies_from_browser=args.cookies_from_browser,
        referer=args.referer,
        playlist=args.playlist,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def cmd_ingest(args: argparse.Namespace) -> int:
    try:
        manifest = run_ingest(
            args.outdir,
            source=args.source,
            title=args.title,
            cam_url=args.cam_url,
            ppt_url=args.ppt_url,
            board_layout=args.board_layout,
            board_crops=args.board_crop,
            board_interval=args.board_interval,
            transcript_mode=args.transcript_mode,
            asr_backend=args.asr_backend,
            language=args.language,
            model=args.model,
            prompt=args.prompt,
            hf_endpoint=args.hf_endpoint,
            audio_only=args.audio_only,
            max_height=args.max_height,
            interval=args.interval,
            max_frames=args.max_frames,
            global_thresh=args.global_thresh,
            tile_thresh=args.tile_thresh,
            start=args.start,
            end=args.end,
            keep_media=args.keep_media,
            proxy=args.proxy,
            cookies=args.cookies,
            cookies_from_browser=args.cookies_from_browser,
            referer=args.referer,
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


def cmd_grab(args: argparse.Namespace) -> int:
    res = run_grab(
        args.source,
        args.outdir,
        args.timestamps,
        prefix=args.prefix,
        composite=args.composite,
        composite_span=args.composite_span,
        composite_samples=args.composite_samples,
        crop=args.crop,
        max_height=args.max_height,
        proxy=args.proxy,
        cookies=args.cookies,
        cookies_from_browser=args.cookies_from_browser,
        referer=args.referer,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    res = audit_markdown(
        Path(args.markdown).resolve(),
        transcript_path=Path(args.transcript).resolve() if args.transcript else None,
        strict_style=args.strict_style,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="video-reader",
        description="Cross-platform multimodal video reader (Bilibili/YouTube/dual-stream classrooms/local) for AI agents.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("probe", help="Inspect video/playlist metadata without downloading.")
    sp.add_argument("source", help="Video URL (Bilibili/YouTube/direct media/generic) or local path")
    sp.add_argument("--proxy", default=None, help="Explicit proxy URL, or '' to bypass")
    sp.add_argument("--cookies", default=None, help="Path to Netscape cookies.txt")
    sp.add_argument("--cookies-from-browser", default=None, help="Browser name for yt-dlp cookies")
    sp.add_argument("--referer", default=None, help="Optional HTTP Referer header")
    sp.add_argument("--playlist", action="store_true", help="List playlist/multi-P entries")
    sp.set_defaults(func=cmd_probe)

    si = sub.add_parser("ingest", help="Extract transcript + deduplicated keyframes + contact sheets + timeline.md")
    si.add_argument("source", nargs="?", default=None, help="Video URL or local media path")
    si.add_argument("-o", "--outdir", required=True, help="Output bundle directory (recommended under /tmp)")
    si.add_argument("--title", default=None, help="Optional display title override")
    si.add_argument("--cam-url", default=None, help="Dual-stream camera+audio MP4/M3U8 URL")
    si.add_argument("--ppt-url", default=None, help="Dual-stream clean PPT/screen MP4/M3U8 URL")
    si.add_argument("--board-layout", choices=["dual", "center", "none"], default="dual", help="Preset blackboard layout for dual-stream mode")
    si.add_argument("--board-crop", action="append", default=None, help="Custom relative crop x0,y0,x1,y1 in [0,1] (repeatable; overrides --board-layout)")
    si.add_argument("--board-interval", type=float, default=240.0, help="Seconds between blackboard composite snapshots")
    si.add_argument("--transcript-mode", choices=["asr", "auto", "subtitles", "none"], default="asr", help="Transcript mode (default: local Whisper ASR)")
    si.add_argument("--asr-backend", choices=["auto", "mlx", "faster-whisper"], default="auto", help="Local Whisper backend")
    si.add_argument("-l", "--language", default="auto", help="ASR language code ('auto', 'zh', 'en', etc.)")
    si.add_argument("-m", "--model", default=None, help="Optional Whisper model repo or size override")
    si.add_argument("--prompt", default=None, help="Optional domain vocabulary initial prompt for ASR")
    si.add_argument("--hf-endpoint", default=None, help="Optional HuggingFace mirror endpoint URL")
    si.add_argument("--audio-only", action="store_true", help="Skip video download and keyframe extraction")
    si.add_argument("--max-height", type=int, default=720, help="Max video download height for visual extraction")
    si.add_argument("--interval", type=float, default=None, help="Seconds between visual frame samples (auto if omitted)")
    si.add_argument("--max-frames", type=int, default=36, help="Max deduplicated keyframes to keep")
    si.add_argument("--global-thresh", type=float, default=4.5, help="Global MAD change threshold")
    si.add_argument("--tile-thresh", type=float, default=9.0, help="6x4 max-tile MAD change threshold")
    si.add_argument("--start", default=None, help="Optional start timestamp (e.g. 05:00)")
    si.add_argument("--end", default=None, help="Optional end timestamp (e.g. 12:30)")
    si.add_argument("--keep-media", action="store_true", help="Keep downloaded source media under _media/")
    si.add_argument("--proxy", default=None, help="Explicit proxy URL, or '' to bypass")
    si.add_argument("--cookies", default=None, help="Path to Netscape cookies.txt")
    si.add_argument("--cookies-from-browser", default=None, help="Browser name for yt-dlp cookies")
    si.add_argument("--referer", default=None, help="Optional HTTP Referer header")
    si.set_defaults(func=cmd_ingest)

    sg = sub.add_parser("grab", help="Extract exact timestamp frame(s) or blackboard temporal composites.")
    sg.add_argument("source", help="Video URL or local path")
    sg.add_argument("-o", "--outdir", required=True, help="Output directory for grabbed JPEGs")
    sg.add_argument("--timestamps", required=True, help="Comma-separated timestamps (e.g. 01:23,04:56)")
    sg.add_argument("--prefix", default="grab", help="Output filename ASCII prefix")
    sg.add_argument("--composite", action="store_true", help="80th-percentile temporal composite to erase moving speaker")
    sg.add_argument("--composite-span", type=float, default=8.0, help="Span in seconds around timestamp for composite")
    sg.add_argument("--composite-samples", type=int, default=5, help="Number of frames to stack in composite")
    sg.add_argument("--crop", default=None, help="Optional relative crop x0,y0,x1,y1 in [0,1]")
    sg.add_argument("--max-height", type=int, default=720, help="Max height if downloading URL")
    sg.add_argument("--proxy", default=None, help="Explicit proxy URL, or '' to bypass")
    sg.add_argument("--cookies", default=None, help="Path to Netscape cookies.txt")
    sg.add_argument("--cookies-from-browser", default=None, help="Browser name for yt-dlp cookies")
    sg.add_argument("--referer", default=None, help="Optional HTTP Referer header")
    sg.set_defaults(func=cmd_grab)

    sa = sub.add_parser("audit", help="Audit generated Markdown lecture note quality and links.")
    sa.add_argument("markdown", help="Path to Markdown file")
    sa.add_argument("--transcript", default=None, help="Optional transcript.txt path for CJK retention check")
    sa.add_argument("--strict-style", action="store_true", help="Enforce zero tildes and zero emojis outside code")
    sa.set_defaults(func=cmd_audit)

    return p


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
