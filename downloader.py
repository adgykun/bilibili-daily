# -*- coding: utf-8 -*-
"""downloader.py - yutto 下载封装

要点：
    - 运行时用内存中的凭据生成 yutto 的 auth.toml（权限 0600，用完即删），凭据不落仓库
    - 子进程调用 yutto，请求最高清晰度，跟随账号实际可访问的最高画质自动降级
    - 顺带下载弹幕（默认 xml），由 yutto + 系统 ffmpeg 合并音视频
    - 支持分P：对每个分P单独下载并以 _pN 命名；支持只补下载指定分P（分P增量）
    - 把失败归为 risk / permission / network / other，交由上层决定重试或放弃

yutto 版本锁定见 requirements.txt（2.3.1）。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

# yutto 请求的高清晰度上限（8K）；非大会员会自动降级到账号可用最高
MAX_QUALITY = 127

# 失败分类关键词
_RISK_KW = ("-352", "-412", "风控", "请求过于频繁")
_PERMISSION_KW = ("充电", "专属", "付费", "大会员", "需要购买", "需购买",
                  "no permission", "-403", "仅up", "试看", "购买后")
_NETWORK_KW = ("timeout", "timed out", "connection", "network", "连接", "超时",
               "远程", "502", "503", "504", "reset by peer", "temporarily")


def classify_error(text: str) -> str:
    """根据 yutto 输出/错误文本判断失败类型：risk / permission / network / other。"""
    text = text or ""
    low = text.lower()
    if any(k in text for k in _RISK_KW):
        return "risk"
    if any(k in text or k.lower() in low for k in _PERMISSION_KW):
        return "permission"
    if any(k.lower() in low for k in _NETWORK_KW):
        return "network"
    return "other"


def _parse_cookie(cookie: str) -> tuple[str, str]:
    """从整段 Cookie 中提取 SESSDATA 与 bili_jct。"""
    d = {}
    for kv in (cookie or "").split(";"):
        if "=" in kv:
            k, v = kv.split("=", 1)
            d[k.strip()] = v.strip()
    return d.get("SESSDATA", ""), d.get("bili_jct", "")


def _toml_escape(s: str) -> str:
    """转义 TOML 基础字符串里的反斜杠和双引号。"""
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _tail(text: str, limit: int = 400) -> str:
    """截取文本末尾若干字符，作为简短错误信息。"""
    text = (text or "").strip()
    return text[-limit:] if len(text) > limit else text


class Downloader:
    """封装一次运行内的 yutto 下载逻辑。"""

    def __init__(self, cookie: str, work_dir: str, quality: int = MAX_QUALITY,
                 ffmpeg: str = "ffmpeg", timeout: int = 3600):
        self.cookie = cookie or ""
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.quality = quality
        self.ffmpeg = ffmpeg
        self.timeout = timeout
        self.sessdata, self.bili_jct = _parse_cookie(self.cookie)

    def _write_auth(self, path: Path) -> None:
        """生成 yutto 的 auth.toml（0600）。"""
        content = (
            "[profiles.default]\n"
            f'sessdata = "{_toml_escape(self.sessdata)}"\n'
        )
        if self.bili_jct:
            content += f'bili_jct = "{_toml_escape(self.bili_jct)}"\n'
        path.write_text(content, encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass

    def download_bv(self, bvid: str, pages: list[dict], name_builder,
                    only_pages: list[int] | None = None) -> list[dict]:
        """下载一个 BV 的分P。

        参数：
            bvid         : 视频 BV 号
            pages        : view 接口返回的 pages 列表（每项含 page / part / cid）
            name_builder : 回调，入参为某个 page 字典，返回该分P目标文件名基础名（不含后缀）
            only_pages   : 只下载这些分P（分P增量补下载）；None 表示下载全部分P
        """
        auth_path = self.work_dir / "auth.toml"
        self._write_auth(auth_path)
        results: list[dict] = []
        multi = len(pages) > 1
        want = set(only_pages) if only_pages else None
        try:
            for pg in pages:
                page_no = int(pg.get("page") or 1)
                if want is not None and page_no not in want:
                    continue
                base = name_builder(pg)
                part_dir = self.work_dir / f"{bvid}_p{page_no}"
                part_dir.mkdir(parents=True, exist_ok=True)
                outcome = self._run_one(bvid, page_no, part_dir, base, multi, auth_path)
                results.append(outcome)
                if outcome.get("risk_control"):
                    break
        finally:
            try:
                auth_path.unlink()
            except Exception:
                pass
        return results

    def _run_one(self, bvid: str, page_no: int, part_dir: Path, base: str,
                 multi: bool, auth_path: Path) -> dict:
        """调用 yutto 下载单个分P，并归一化文件名、探测分辨率、分类失败。"""
        url = f"https://www.bilibili.com/video/{bvid}"
        cmd = [
            sys.executable, "-m", "yutto", "download", url,
            "--auth-file", str(auth_path),
            "--auth-profile", "default",
            "-q", str(self.quality),
            "-p", str(page_no),
            "-d", str(part_dir),
            "--subpath-template", "{title}",
            "--ffmpeg-path", self.ffmpeg,
            "--no-color", "--no-progress",
        ]
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=self.timeout,
            )
        except subprocess.TimeoutExpired:
            return self._fail(page_no, "下载超时", "network")
        except Exception as e:
            return self._fail(page_no, f"启动 yutto 失败：{e}", "other")

        output = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if proc.returncode != 0:
            kind = classify_error(output)
            return self._fail(page_no, _tail(output) or f"yutto 退出码 {proc.returncode}", kind)

        # 把 part_dir 下的产物按后缀重命名为 base + 原后缀
        video_path = None
        danmaku_path = None
        files: list[str] = []
        for f in sorted(part_dir.iterdir()):
            if not f.is_file():
                continue
            ext = f.suffix.lower()
            target = part_dir / f"{base}{ext}"
            try:
                if f.resolve() != target.resolve():
                    f.replace(target)
            except Exception:
                target = f
            files.append(str(target))
            if ext in (".mp4", ".mkv", ".flv", ".m4v"):
                video_path = str(target)
            elif ext == ".xml":
                danmaku_path = str(target)

        if not video_path:
            return self._fail(page_no, "未找到视频输出文件（可能下载失败）", "other")

        resolution = self.probe_resolution(video_path)
        return {
            "page": page_no,
            "ok": True,
            "risk_control": False,
            "error_kind": "",
            "error": "",
            "files": files,
            "video_path": video_path,
            "danmaku_path": danmaku_path,
            "resolution": resolution,
        }

    @staticmethod
    def _fail(page_no: int, error: str, kind: str) -> dict:
        """构造一个失败结果（携带 error_kind 供上层分类）。"""
        return {
            "page": page_no,
            "ok": False,
            "risk_control": kind == "risk",
            "error_kind": kind,
            "error": error,
            "files": [],
            "video_path": None,
            "danmaku_path": None,
            "resolution": None,
        }

    def probe_resolution(self, path: str) -> str | None:
        """用 ffprobe 读取视频分辨率，返回如 '1920x1080'；失败返回 None。"""
        try:
            r = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", path],
                capture_output=True, text=True, timeout=60,
            )
            out = (r.stdout or "").strip()
            return out or None
        except Exception:
            return None
