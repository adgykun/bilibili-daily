# -*- coding: utf-8 -*-
"""test_downloader.py - yt-dlp 下载封装测试（错误分类 / cookies 生成 / 画质标签）。"""
import os
import stat
import tempfile
from pathlib import Path

from downloader import classify_error, _height_label, _dims_label, Downloader


def test_dims_label_portrait():
    # 竖屏 1080x1920 应按短边判为 1080P（旧逻辑按高 1920 误判 2K）
    assert _dims_label(1080, 1920) == "1080P"
    assert _dims_label(3840, 2160) == "4K"
    assert _dims_label(None, 1080) == "1080P"


def test_classify_error():
    assert classify_error("HTTP Error 412: Precondition Failed") == "risk"
    assert classify_error("触发风控 -352") == "risk"
    assert classify_error("该视频为大会员专享，请开通会员") == "permission"
    assert classify_error("Connection timed out") == "network"
    assert classify_error("其它未知错误") == "other"


def test_height_label():
    assert _height_label(2160) == "4K"
    assert _height_label(1080) == "1080P"
    assert _height_label(720) == "720P"
    assert _height_label(480) == "480P"


def test_write_cookies_netscape_and_mode():
    d = Downloader("SESSDATA=s1; bili_jct=j1; buvid3=b3; buvid4=b4; DedeUserID=u1", tempfile.mkdtemp())
    p = Path(d.work_dir) / "cookies.txt"
    d._write_cookies(p)
    text = p.read_text(encoding="utf-8")
    assert text.startswith("# Netscape HTTP Cookie File")
    for k in ("SESSDATA", "bili_jct", "buvid3", "buvid4", "DedeUserID"):
        assert k in text
    assert ".bilibili.com" in text
    mode = stat.S_IMODE(os.stat(p).st_mode)
    assert mode == 0o600