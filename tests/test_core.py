"""Offline unit tests for agent-video-reader."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from agent_video_reader.cli import (
    audit_markdown,
    choose_proxy,
    compute_visual_diff,
    crop_relative,
    detect_platform,
    fmt_ts,
    fmt_ts_tag,
    parse_crop_box,
    parse_timestamp,
    parse_vtt_segments,
    resolve_board_regions,
    sanitize_url,
)


def test_sanitize_url_redacts_secrets() -> None:
    url = "https://example.com/video.mp4?auth_key=abc123456&SESSDATA=xyz987654&page=1"
    cleaned = sanitize_url(url)
    assert "abc123456" not in cleaned
    assert "xyz987654" not in cleaned
    assert "REDACTED" in cleaned
    assert "page=1" in cleaned


def test_detect_platform_and_proxy(tmp_path: Path) -> None:
    sample = tmp_path / "lec.mp4"
    sample.write_bytes(b"")

    assert detect_platform(str(sample)) == "local"
    assert detect_platform("https://www.bilibili.com/video/BV1xx411c7mD") == "bilibili"
    assert detect_platform("https://b23.tv/abcdef") == "bilibili"
    assert detect_platform("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "youtube"
    assert detect_platform("https://youtu.be/dQw4w9WgXcQ") == "youtube"
    assert detect_platform("https://cdn.example.com/a/b.mp4") == "direct_media"
    assert detect_platform("https://vimeo.com/123456") == "generic"

    assert choose_proxy("bilibili", None) == ""
    assert choose_proxy("direct_media", None) == ""
    assert choose_proxy("local", None) == ""
    assert choose_proxy("youtube", "http://127.0.0.1:9999") == "http://127.0.0.1:9999"


def test_timestamp_helpers() -> None:
    assert parse_timestamp("90") == 90.0
    assert parse_timestamp("02:30") == 150.0
    assert parse_timestamp("01:02:03.5") == 3723.5
    assert parse_timestamp("") is None
    assert fmt_ts(150) == "02:30"
    assert fmt_ts(3723) == "01:02:03"
    assert fmt_ts_tag(3723) == "01h02m03s"


def test_crop_and_board_regions() -> None:
    assert parse_crop_box("0.1,0.2,0.8,0.9") == (0.1, 0.2, 0.8, 0.9)
    with pytest.raises(ValueError):
        parse_crop_box("0.1,0.2,0.3")
    with pytest.raises(ValueError):
        parse_crop_box("0.8,0.2,0.1,0.9")

    assert [t for t, _ in resolve_board_regions("center")] == ["c"]
    assert [t for t, _ in resolve_board_regions("dual")] == ["L", "R"]
    assert resolve_board_regions("none") == []
    custom = resolve_board_regions("dual", custom_crops=["0.1,0.1,0.5,0.5"])
    assert custom == [("b1", (0.1, 0.1, 0.5, 0.5))]

    img = np.zeros((100, 200, 3), dtype=np.uint8)
    cropped = crop_relative(img, (0.25, 0.1, 0.75, 0.6))
    assert cropped.shape == (50, 100, 3)


def test_compute_visual_diff() -> None:
    a = np.zeros((180, 320), dtype=np.uint8)
    b = a.copy()
    g0, t0, f0 = compute_visual_diff(a, b)
    assert (g0, t0, f0) == (0.0, 0.0, 0.0)

    b[0:45, 0:53] = 200
    g1, t1, f1 = compute_visual_diff(a, b)
    assert g1 > 0
    assert t1 > 100
    assert f1 > 0.5


def test_parse_vtt_segments(tmp_path: Path) -> None:
    vtt = tmp_path / "sample.vtt"
    vtt.write_text(
        "WEBVTT\n\n"
        "00:00:01.000 --> 00:00:03.500\n"
        "<c>Hello</c> world\n\n"
        "00:00:03.500 --> 00:00:05.000\n"
        "Hello world\n\n"
        "00:00:05.000 --> 00:00:08.000\n"
        "Second line\n",
        encoding="utf-8",
    )
    segs = parse_vtt_segments(vtt)
    assert segs == [
        {"start": 1.0, "end": 3.5, "text": "Hello world"},
        {"start": 5.0, "end": 8.0, "text": "Second line"},
    ]


def test_audit_markdown_checks(tmp_path: Path) -> None:
    assets = tmp_path / "assets_lec"
    assets.mkdir()
    (assets / "k01.jpg").write_bytes(b"fakejpeg")
    (assets / "orphan.jpg").write_bytes(b"orphan")

    md = tmp_path / "note.md"
    md.write_text(
        "# Test Note\n\n"
        "![slide](assets_lec/k01.jpg)\n\n"
        "Formula $a + b = c$\n"
        "Bad link ![missing](./assets_lec/missing.jpg)\n"
        "Secret auth_key=1234567890abcdef\n"
        "Approx ~5 min\n",
        encoding="utf-8",
    )
    tr = tmp_path / "transcript.txt"
    tr.write_text("这是一段中文课程讲解文本\n", encoding="utf-8")

    res = audit_markdown(md, transcript_path=tr, strict_style=True)
    assert res["ok"] is False
    joined = "\n".join(res["issues"])
    assert "Missing image file" in joined
    assert "'./' prefix" in joined
    assert "Orphan unreferenced images" in joined
    assert "auth_key" in joined
    assert "tilde" in joined.lower()

    clean_md = tmp_path / "clean.md"
    clean_md.write_text(
        "# 干净笔记\n\n"
        "![diagram](assets_lec/k01.jpg)\n\n"
        "公式 $$E = mc^2$$\n"
        "中文内容保留测试。\n",
        encoding="utf-8",
    )
    (assets / "orphan.jpg").unlink()
    ok_res = audit_markdown(clean_md, transcript_path=tr, strict_style=True)
    assert ok_res["ok"] is True
    assert ok_res["retention"]["markdown_cjk"] > 0
