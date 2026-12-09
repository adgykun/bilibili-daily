# -*- coding: utf-8 -*-
"""downloader.py - 投稿下载封装（引擎：yt-dlp，已弃用 yutto）

设计约束（本次验证确认）：
    - 运行时从 BILI_COOKIE 生成 Netscape 格式 cookies 文件（含 buvid3/buvid4，
      权限 0600，下载结束即删除），凭据不落仓库、不落日志。
    - 格式 bestvideo+bestaudio/best，--merge-output-format mp4；从 info json 读取
      实际分辨率/格式，回传给上层写入 history、文件名与飞书战报。
    - 分P 按 playlist 条目处理（--playlist-items N），命名保留 _pN。
    - 弹幕单独走 comment.bilibili.com/{cid}.xml 抓取（不依赖 yt-dlp）。
    - 识别风控（412/429/-352 等）、权限/付费、网络类错误，交由上层中止或分类重试。

对外接口保持不变：Downloader(cookie, work_dir) / download_bv(bvid, pages, name_builder, only_pages)
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

_COOKIE_KEYS = ["SESSDATA", "bili_jct", "buvid3", "buvid4", "DedeUserID", "DedeUserID__ckMd5"]

_RISK_KW = ("-352", "-412", "412", "429", "风控", "请求过于频繁", "too frequent", "risk control")
_PERMISSION_KW = ("会员专享", "大会员", "充电", "专属", "付费", "需购买", "premium", "vip")
_NETWORK_KW = ("timeout", "timed out", "connection", "network", "连接", "超时",
               "temporary failure", "reset by peer", "502", "503", "504", "unable to connect")


def classify_error(text: str) -> str:
    """根据 yt-dlp 输出判断失败类型：risk / permission / network / other。"""
    text = text or ""
    low = text.lower()
    if any(k in text or k.lower() in low for k in _RISK_KW):
        return "risk"
    if any(k in text or k.lower() in low for k in _PERMISSION_KW):
        return "permission"
    if any(k.lower() in low for k in _NETWORK_KW):
        return "network"
    return "other"


def _parse_cookie(cookie: str) -> dict:
    d = {}
    for kv in (cookie or "").split(";"):
        if "=" in kv:
            k, v = kv.split("=", 1)
            d[k.strip()] = v.strip()
    return d


def _dims_label(w, h):
    """按“短边”min(宽,高)判定清晰度；竖屏 1080x1920 不会被 1920 高误判成 2K。"""
    vals = [int(x) for x in (w, h) if x]
    return _height_label(min(vals)) if vals else None


def _height_label(h: int) -> str:
    """按高度给画质标签（用于 history / 文件名 / 战报）。"""
    if h >= 2160:
        return "4K"
    if h >= 1440:
        return "2K"
    if h >= 1080:
        return "1080P"
    if h >= 720:
        return "720P"
    if h >= 480:
        return "480P"
    if h >= 360:
        return "360P"
    return f"{h}P"


def _tail(text: str, limit: int = 500) -> str:
    text = (text or "").strip()
    return text[-limit:] if len(text) > limit else text


class Downloader:
    """封装一次运行内的 yt-dlp 下载逻辑。"""

    def __init__(self, cookie: str, work_dir: str, quality=None,
                 ffmpeg: str | None = None, timeout: int = 3600):
        self.cookie = cookie or ""
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.ffmpeg = ffmpeg or shutil.which("ffmpeg") or "ffmpeg"
        self.timeout = timeout
        self.jar = _parse_cookie(self.cookie)

    def _write_cookies(self, path: Path) -> None:
        """生成 Netscape cookies.txt（含 buvid3/buvid4），权限 0600。"""
        with open(path, "w", encoding="utf-8") as f:
            f.write("# Netscape HTTP Cookie File\n")
            for k in _COOKIE_KEYS:
                v = self.jar.get(k)
                if v:
                    f.write(f".bilibili.com\tTRUE\t/\tFALSE\t0\t{k}\t{v}\n")
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass

    def download_bv(self, bvid: str, pages: list[dict], name_builder,
                    only_pages: list[int] | None = None) -> list[dict]:
        """下载一个 BV 的分P，返回每个分P的结果字典列表。"""
        results: list[dict] = []
        want = set(only_pages) if only_pages else None
        ck = self.work_dir / f"cookies_{bvid}.txt"
        self._write_cookies(ck)
        try:
            for pg in pages:
                page_no = int(pg.get("page") or 1)
                if want is not None and page_no not in want:
                    continue
                base = name_builder(pg)
                part_dir = self.work_dir / f"{bvid}_p{page_no}"
                part_dir.mkdir(parents=True, exist_ok=True)
                outcome = self._run_one(bvid, page_no, pg, part_dir, base, ck, len(pages) > 1)
                results.append(outcome)
                if outcome.get("risk_control"):
                    break
        finally:
            try:
                ck.unlink()
            except Exception:
                pass
        return results

    def _run_one(self, bvid, page_no, pg, part_dir: Path, base: str, ck: Path, multi: bool) -> dict:
        url = f"https://www.bilibili.com/video/{bvid}"
        cmd = [
            sys.executable, "-m", "yt_dlp", url,
            "--cookies", str(ck),
            "-f", "bv*[vcodec^=avc1]+ba/bv*+ba/b",
            "--impersonate", "chrome",
            "--add-header", "Referer:https://www.bilibili.com/",
            "--add-header", "Origin:https://www.bilibili.com",
            "--user-agent", UA,
            "--merge-output-format", "mp4",
            "--ffmpeg-location", self.ffmpeg,
            "-o", str(part_dir / "%(title)s.%(ext)s"),
            "--write-info-json",
            "--no-progress", "--newline",
            "--retries", "3", "--fragment-retries", "3",
            "--http-chunk-size", "10M",
        ]
        if multi:
            cmd += ["--playlist-items", str(page_no)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=self.timeout)
        except subprocess.TimeoutExpired:
            return self._fail(page_no, "下载超时", "network")
        except Exception as e:
            return self._fail(page_no, f"启动 yt-dlp 失败：{e}", "other")

        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if proc.returncode != 0:
            kind = classify_error(out)
            print(f"[yt-dlp-fail] rc={proc.returncode} kind={kind} :: {_tail(out, 900)}", flush=True)
            return self._fail(page_no, _tail(out) or f"yt-dlp 退出码 {proc.returncode}", kind)

        # 1) 从 info json 取实际分辨率/画质
        resolution = None
        quality_label = None
        info_files = list(part_dir.glob("*.info.json"))
        if info_files:
            try:
                info = json.loads(info_files[0].read_text(encoding="utf-8"))
                w, h = info.get("width"), info.get("height")
                if not h:
                    for f in info.get("requested_formats") or []:
                        if f.get("height"):
                            h, w = f.get("height"), f.get("width")
                            break
                if h:
                    resolution = f"{w}x{h}" if w else f"{h}P"
                    quality_label = _dims_label(w, h)
            except Exception:
                pass

        # 2) 重命名视频产物为 base + 后缀
        vids = [p for p in part_dir.iterdir()
                if p.suffix.lower() in (".mp4", ".mkv", ".webm", ".flv", ".m4v")]
        if not vids:
            return self._fail(page_no, "未找到视频输出文件", "other")
        vp = vids[0]
        target = part_dir / f"{base}{vp.suffix.lower()}"
        try:
            if vp.resolve() != target.resolve():
                vp.replace(target)
        except Exception:
            target = vp
        files = [str(target)]

        # 3) 弹幕单独抓 XML（不依赖 yt-dlp）
        danmaku_path = None
        cid = pg.get("cid")
        if cid:
            dm = self._fetch_danmaku(cid)
            if dm:
                dp = part_dir / f"{base}.xml"
                dp.write_bytes(dm)
                danmaku_path = str(dp)
                files.append(danmaku_path)

        for f in info_files:
            try:
                f.unlink()
            except Exception:
                pass

        return {
            "page": page_no, "ok": True, "risk_control": False, "error_kind": "", "error": "",
            "files": files, "video_path": str(target), "danmaku_path": danmaku_path,
            "resolution": resolution, "quality_label": quality_label,
        }

    @staticmethod
    def _fetch_danmaku(cid) -> bytes | None:
        """抓取弹幕 XML（comment.bilibili.com）。"""
        try:
            r = requests.get(f"https://comment.bilibili.com/{cid}.xml",
                             headers={"User-Agent": UA, "Referer": "https://www.bilibili.com/"},
                             timeout=30)
            if r.status_code == 200 and r.content.strip().startswith(b"<?xml"):
                return r.content
        except Exception:
            pass
        return None

    @staticmethod
    def _fail(page_no: int, error: str, kind: str) -> dict:
        return {
            "page": page_no, "ok": False, "risk_control": kind == "risk",
            "error_kind": kind, "error": error, "files": [],
            "video_path": None, "danmaku_path": None,
            "resolution": None, "quality_label": None,
        }