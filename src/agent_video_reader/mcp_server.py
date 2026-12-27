#!/usr/bin/env python3
"""Stdio MCP server exposing agent-video-reader tools to AI agents.

Returns lightweight structured JSON with local file paths (never base64 image blobs),
so host agents can read timeline.md and selectively inspect contact sheets or keyframes.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from .cli import audit_markdown, run_grab, run_ingest, run_probe


def _build_server():
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise RuntimeError(
            "MCP support requires the optional 'mcp' dependency. "
            "Install with: pip install 'agent-video-reader[mcp]'"
        ) from exc

    mcp = FastMCP("video-reader")

    @mcp.tool()
    def video_probe(
        source: str,
        playlist: bool = False,
        proxy: str | None = None,
        cookies: str | None = None,
        cookies_from_browser: str | None = None,
        referer: str | None = None,
    ) -> str:
        """Inspect video or playlist metadata (duration, chapters, subtitles) without downloading."""
        res = run_probe(
            source,
            proxy=proxy,
            cookies=cookies,
            cookies_from_browser=cookies_from_browser,
            referer=referer,
            playlist=playlist,
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool()
    def video_ingest(
        source: str | None = None,
        outdir: str | None = None,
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
        start: str | None = None,
        end: str | None = None,
        keep_media: bool = False,
        proxy: str | None = None,
        cookies: str | None = None,
        cookies_from_browser: str | None = None,
        referer: str | None = None,
    ) -> str:
        """Extract timestamped transcript, deduplicated keyframes, contact sheets, and timeline.md.

        Supports Bilibili (direct), YouTube (auto proxy + Node JS runtime), dual-stream cloud
        classrooms (cam_url + ppt_url), generic yt-dlp URLs, and local media.
        Returns manifest JSON with local file paths; read timeline.md and inspect contact sheets
        selectively with your host's file/image viewer tool.
        """
        target_dir = outdir or tempfile.mkdtemp(prefix="video-reader-")
        res: dict[str, Any] = run_ingest(
            target_dir,
            source=source,
            title=title,
            cam_url=cam_url,
            ppt_url=ppt_url,
            board_layout=board_layout,
            board_crops=board_crops,
            board_interval=board_interval,
            transcript_mode=transcript_mode,
            asr_backend=asr_backend,
            language=language,
            model=model,
            prompt=prompt,
            hf_endpoint=hf_endpoint,
            audio_only=audio_only,
            max_height=max_height,
            interval=interval,
            max_frames=max_frames,
            start=start,
            end=end,
            keep_media=keep_media,
            proxy=proxy,
            cookies=cookies,
            cookies_from_browser=cookies_from_browser,
            referer=referer,
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool()
    def video_grab(
        source: str,
        timestamps: str,
        outdir: str | None = None,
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
    ) -> str:
        """Grab exact timestamp frames or 80th-percentile teacher-removal blackboard composites."""
        target_dir = outdir or tempfile.mkdtemp(prefix="video-reader-grab-")
        res = run_grab(
            source,
            target_dir,
            timestamps,
            prefix=prefix,
            composite=composite,
            composite_span=composite_span,
            composite_samples=composite_samples,
            crop=crop,
            max_height=max_height,
            proxy=proxy,
            cookies=cookies,
            cookies_from_browser=cookies_from_browser,
            referer=referer,
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    @mcp.tool()
    def video_audit(
        markdown: str,
        transcript: str | None = None,
        strict_style: bool = False,
    ) -> str:
        """Audit a generated Markdown lecture note (links, orphan images, LaTeX balance, secret scan, CJK retention)."""
        res = audit_markdown(
            Path(markdown).resolve(),
            transcript_path=Path(transcript).resolve() if transcript else None,
            strict_style=strict_style,
        )
        return json.dumps(res, ensure_ascii=False, indent=2)

    return mcp


def main() -> int:
    try:
        server = _build_server()
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
