# ==============================================================================
# main.py - B 站 UP 主投稿定时云端备份
#
# 核心流程：
#   读凭据(WebDAV 加密文件优先, Secrets 引导) → 检查/刷新 Cookie(先落盘后 confirm)
#   → 空间动态 API 沿 offset 翻页拉新投稿 → 与 history.json 去重
#   → 资源护栏下用 yutto 下载 → 上传 WebDAV(成功即删本地) → 分P增量 → 失效抽查
#   → 保存 history → 飞书战报
#
# 加固要点：
#   - 续期安全顺序：refresh 拿到新凭据 → 加密落盘(tmp+MOVE+bak) → 再 confirm；落盘失败则 P0
#   - 资源护栏：MAX_BYTES_PER_RUN 单轮字节上限；首轮默认只建基线不下载(FIRST_RUN_SEED_ONLY)
#   - 分P增量：近 30 天视频比对分P数，只补新增分P
#   - 失败分类：权限/付费→skipped 不再重试；网络→最多 3 次→abandoned 且通知一次
#   - 失效判定：确定删除才报警，审核中/仅自己可见只记录
# ==============================================================================
from __future__ import annotations

import json
import os
import random
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests

from webdav import WebDAV
from feishu import Feishu
from credentials import CredStore
from bili_api import BiliClient, BiliApiError, RiskControlError, gen_correspond_path
from downloader import Downloader

BJ = timezone(timedelta(hours=8))
DATE = datetime.now(BJ).strftime("%Y-%m-%d")
HIST_FILE = "history.json"

# ---- 配置（从环境变量读取）----
COOKIE = os.environ.get("BILI_COOKIE", "")
REFRESH_TOKEN = os.environ.get("BILI_REFRESH_TOKEN", "")
CRED_KEY = os.environ.get("CRED_KEY", "")
# 凭据重置开关：设为 1 时忽略 WebDAV 旧状态，用 Secrets 中的 BILI_COOKIE / BILI_REFRESH_TOKEN 覆盖落盘（一次性换号用）
RESET_CREDS = os.environ.get("RESET_CREDS", "") == "1"
URL_RAW = os.environ.get("BILI_URL", "")
WD_URL = os.environ.get("WEBDAV_URL", "").rstrip("/")
WD_USER = os.environ.get("WEBDAV_USER", "")
WD_PASS = os.environ.get("WEBDAV_PASS", "")
FEISHU_WEBHOOK = os.environ.get("FEISHU_WEBHOOK", "")
MAX_PER_RUN = int(os.environ.get("MAX_PER_RUN", "30"))
# 单轮下载总字节上限（默认 2GB）
MAX_BYTES_PER_RUN = int(os.environ.get("MAX_BYTES_PER_RUN", str(2 * 1024 ** 3)))
# 首轮只建基线不下载（默认开启；设为 0/false 关闭）
FIRST_RUN_SEED_ONLY = os.environ.get("FIRST_RUN_SEED_ONLY", "1") not in ("0", "false", "False", "")
# 分P增量回扫近多少天
RECENT_DAYS = int(os.environ.get("RECENT_DAYS", "30"))
# 动态翻页页数上限
PAGE_LIMIT = int(os.environ.get("PAGE_LIMIT", "20"))
# 失效抽查每轮抽样数量
INVALID_SAMPLE = int(os.environ.get("INVALID_SAMPLE", "10"))
# 是否自动枚举并备份 UP 的所有合集（1=是，0=否）
FETCH_SEASONS = os.environ.get("FETCH_SEASONS", "1") not in ("0", "false", "False", "")
# 单合集翻页上限
SEASON_MAX_PAGES = int(os.environ.get("SEASON_MAX_PAGES", "20"))
DRY_RUN = os.environ.get("DRY_RUN", "") in ("1", "true", "True")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


# ------------------------------------------------------------------
# 历史记录读写
# ------------------------------------------------------------------
def load_history() -> dict:
    """读取 history.json；损坏时回退为空字典。"""
    if os.path.exists(HIST_FILE):
        try:
            with open(HIST_FILE, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def save_history(history: dict) -> None:
    """原子写入 history.json。"""
    tmp = HIST_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)
    os.replace(tmp, HIST_FILE)


# ------------------------------------------------------------------
# 通用辅助（纯函数，便于单测）
# ------------------------------------------------------------------
def parse_up_mids(raw: str) -> list[str]:
    """从 BILI_URL 中清洗出所有 UP 主 mid（兼容空间链接 / 分享文本 / 纯数字）。"""
    if not raw:
        return []
    found = re.findall(r'https?://[^\s,\n\r，;；"\'<>（）()【】《》「」『』“”‘’。！？：、]+', raw)
    mids: list[str] = []
    for u in found:
        m = re.search(r"space\.bilibili\.com/(\d+)", u)
        if m and m.group(1) not in mids:
            mids.append(m.group(1))
    if not found:
        for tok in re.split(r"[\s,，;；]+", raw):
            if tok.isdigit() and tok not in mids:
                mids.append(tok)
    return mids


def parse_up_targets(raw: str) -> dict:
    """解析 BILI_URL，返回 {"mids": [...], "seasons": [(mid, season_id), ...]}。

    兼容：UP 空间主页链接、合集链接（/lists/{sid}、/channel/collectiondetail?sid=）、纯数字 mid。
    """
    mids: list[str] = []
    seasons: list[tuple] = []
    if not raw:
        return {"mids": mids, "seasons": seasons}
    found = re.findall(r'https?://[^\s,\n\r，;；"\'<>（）()【】《》「」『』“”‘’。！？：、]+', raw)
    for u in found:
        m = re.search(r"space\.bilibili\.com/(\d+)(/[^\s]*)?", u)
        if not m:
            continue
        mid = m.group(1)
        rest = m.group(2) or ""
        sid = None
        ms = re.search(r"/(?:lists|list)/(\d+)", rest)
        if ms:
            sid = ms.group(1)
        if sid is None:
            ms = re.search(r"[?&]sid=(\d+)", u)
            if ms:
                sid = ms.group(1)
        if sid:
            if (mid, sid) not in seasons:
                seasons.append((mid, sid))
        elif mid not in mids:
            mids.append(mid)
    if not found:
        for tok in re.split(r"[\s,，;；]+", raw):
            if tok.isdigit() and tok not in mids:
                mids.append(tok)
    return {"mids": mids, "seasons": seasons}


def classify_videos(vids: list[dict], backed_set: set) -> tuple[list[dict], list[dict]]:
    """把一批动态按是否已在 history 中拆分为 (新增列表, 已备份跳过列表)。"""
    new, skip = [], []
    for v in vids:
        (skip if v.get("bvid") in backed_set else new).append(v)
    return new, skip


def safe_name(s: str, limit: int = 60) -> str:
    """清理字符串中的非法文件名与目录字符。"""
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", s or "").strip()
    s = re.sub(r"\s+", " ", s)
    return (s[:limit] or "untitled")


def fmt_date(ts) -> str:
    """把发布秒级时间戳格式化为北京时间的日期。"""
    try:
        if ts:
            return datetime.fromtimestamp(int(ts), BJ).strftime("%Y-%m-%d")
    except Exception:
        pass
    return DATE


def is_first_run(history: dict) -> bool:
    """history 中是否还没有任何 BV 记录（用于首轮基线判断）。"""
    return not any(k.startswith("BV") for k in history)


def is_recent(pub_date: str, days: int = 30, today=None) -> bool:
    """判断发布日期是否在最近 days 天内。"""
    if not pub_date:
        return False
    try:
        d = datetime.strptime(pub_date, "%Y-%m-%d").date()
    except Exception:
        return False
    today = today or datetime.now(BJ).date()
    return 0 <= (today - d).days <= days


def pending_pages(existing_parts: int, total_pages: int) -> list[int]:
    """依据已备份分P数与当前分P总数，计算待补下载的分P号列表。"""
    existing_parts = int(existing_parts or 0)
    if total_pages <= existing_parts:
        return []
    return list(range(existing_parts + 1, int(total_pages) + 1))


def budget_exceeded(used: int, size: int, limit: int) -> bool:
    """判断再加 size 字节是否会超出本轮预算。"""
    return (int(used) + int(size)) > int(limit)


def next_fail_state(kind: str, prev_count: int) -> tuple[str, int, bool]:
    """根据失败类型与历史次数，得出 (新状态, 新次数, 是否需通知)。

    - permission：直接 skipped，不再重试
    - network：累加；达到 3 次转 abandoned 并通知
    - other：记 failed，继续累加
    """
    if kind == "permission":
        return "skipped", int(prev_count), False
    c = int(prev_count) + 1
    if kind == "network":
        if c >= 3:
            return "abandoned", c, True
        return "failed", c, False
    return "failed", c, False


def should_retry(rec: dict) -> bool:
    """是否需要重试（仅网络类失败且未达上限）。"""
    return (rec.get("status") == "failed" and rec.get("fail_kind") == "network"
            and int(rec.get("fail_count", 0)) < 3)


def has_ffmpeg() -> bool:
    """检查系统是否可用 ffmpeg。"""
    return shutil.which("ffmpeg") is not None


def fetch_bytes(url: str) -> bytes | None:
    """下载图片等小文件（带伪装头）。"""
    if not url:
        return None
    try:
        r = requests.get(url, headers={"User-Agent": UA, "Referer": "https://www.bilibili.com/"},
                         timeout=60)
        if r.status_code == 200:
            return r.content
    except Exception:
        pass
    return None


# ------------------------------------------------------------------
# 续期（安全顺序：先落盘后 confirm）
# ------------------------------------------------------------------
def perform_refresh(client, store, refresh_token: str, dry_run: bool = False):
    """按需刷新 Cookie。

    返回 (did_refresh, cookie, refresh_token, err)。
    安全顺序：refresh → 加密落盘 → 成功后再 confirm；落盘失败则 err 非空且【不】confirm。
    """
    need, ts = client.cookie_need_refresh()
    print(f"[cred] Cookie 刷新检查：need_refresh={need}")
    if not need:
        return False, client.cookie_header(), refresh_token, ""
    if dry_run:
        print("[cred][dry-run] 检测到需要刷新 Cookie（本次不实际刷新）")
        return False, client.cookie_header(), refresh_token, ""

    correspond = gen_correspond_path(ts)
    refresh_csrf = client.get_refresh_csrf(correspond)
    _cookie, new_token = client.refresh_cookie(refresh_csrf, refresh_token)
    new_cookie = client.cookie_header()

    # 1) 先加密落盘（tmp+MOVE+bak）；失败则不 confirm，避免 refresh_token 失控
    if store is not None:
        if not store.save({"cookie": new_cookie, "refresh_token": new_token}):
            return False, new_cookie, new_token, "凭据加密落盘失败，已跳过 confirm 以防 refresh_token 失控"

    # 2) 落盘成功后再 confirm（使旧 refresh_token 失效）
    try:
        if not client.confirm_refresh(refresh_token):
            print("[cred][warn] confirm 返回非成功，但新凭据已落盘，可继续使用")
    except Exception as e:
        print(f"[cred][warn] confirm 调用异常：{e}（新凭据已落盘）")
    return True, new_cookie, new_token, ""


def record_fail(history: dict, bvid: str, it: dict, up_name: str, kind: str,
                fails: list, st: dict) -> None:
    """记录一次下载失败并按类型更新状态（skipped / failed / abandoned）。"""
    rec = history.get(bvid)
    if not isinstance(rec, dict):
        rec = {}
    status, count, need_notify = next_fail_state(kind, rec.get("fail_count", 0))
    rec.update({
        "bvid": bvid,
        "title": it.get("title") or rec.get("title", ""),
        "up": up_name,
        "mid": it.get("up_mid") or rec.get("mid"),
        "pub_date": rec.get("pub_date") or fmt_date(it.get("pub_ts")),
        "status": status,
        "fail_kind": kind,
        "fail_count": count,
    })
    if need_notify and not rec.get("abandon_notified"):
        rec["abandon_notified"] = True
        fails.append(f"{bvid} 连续网络失败达上限，已标记 abandoned：{rec.get('title', '')}")
    history[bvid] = rec
    try:
        save_history(history)
    except Exception:
        pass
    st["fail"] += 1


# ------------------------------------------------------------------
# 飞书战报生成
# ------------------------------------------------------------------
def build_report(stats: dict, fails: list[str], invalid_now: list[str], cookie_issue: str) -> tuple[str, str]:
    """组装统一战报，返回 (标题, 内容)。内容用 <br> 分行。"""
    now_str = datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")
    tot_new = sum(s["new"] for s in stats.values())
    tot_skip = sum(s["skip"] for s in stats.values())
    tot_fail = sum(s["fail"] for s in stats.values())

    title = "【B站投稿云端备份战报】" if tot_new > 0 else "【B站投稿备份异常战报】"
    blocks = []
    for name, s in stats.items():
        blocks.append(
            f"UP 主：{name}（mid {s['mid']}）<br>"
            f"  · 新增备份：{s['new']} 个<br>"
            f"  · 跳过重复：{s['skip']} 个<br>"
            f"  · 备份失败：{s['fail']} 个"
        )
    if not blocks:
        blocks.append("本轮未捕获到任何 UP 主投稿。")
    summary = (f"运行时间：{now_str}<br>"
               f"全局新增：{tot_new} 个　跳过：{tot_skip} 个　失败：{tot_fail} 个")
    lines = [f"监视 UP 主 {len(stats)} 位。", "<br>".join(blocks), summary]

    if invalid_now:
        lines.append("失效提醒（已备份但当前确认删除/失效）：")
        for b in invalid_now[:10]:
            lines.append(f"  · {b}")
        if len(invalid_now) > 10:
            lines.append(f"  · ...等共 {len(invalid_now)} 个")
    if fails:
        lines.append("异常 / 失败明细：")
        for f in fails[:8]:
            lines.append(f"  · {f}")
        if len(fails) > 8:
            lines.append(f"  · ...等共 {len(fails)} 项")
    if cookie_issue:
        lines.insert(0, f"【凭据提示】{cookie_issue}<br>----------------------------------------<br>")
    return title, "<br>".join(lines)


def report_and_exit(feishu: Feishu, msg: str, detail: str, err_type: str, code: int = 0) -> int:
    """发送 P0 报警后退出（用于不可继续的致命错误）。"""
    print(f"[fatal] {msg} {detail}")
    if not DRY_RUN:
        feishu.p0(msg, detail, err_type)
    return code


# ------------------------------------------------------------------
# 主流程
# ------------------------------------------------------------------
def main() -> int:
    history = load_history()
    history.setdefault("_meta", {"version": 1})
    avatars = history.setdefault("_avatars", {})
    hist_seasons = history.setdefault("_seasons", {})

    wd = WebDAV(WD_URL, WD_USER, WD_PASS)
    feishu = Feishu(FEISHU_WEBHOOK)

    # 0. ffmpeg 检查（真实运行必须；缺失 fail-fast 并 P0）
    if not DRY_RUN and not has_ffmpeg():
        return report_and_exit(feishu, "缺少 ffmpeg", "运行环境未找到 ffmpeg，yutto 无法合并音视频。请安装 ffmpeg。",
                               "NO_FFMPEG", 2)

    # 1. 获取凭据：优先 WebDAV 加密状态文件，缺失则用 Secrets 引导
    store = CredStore(wd, CRED_KEY) if CRED_KEY else None
    creds = store.load() if store is not None else None
    if RESET_CREDS and COOKIE and store is not None and not DRY_RUN:
        # 凭据重置：用 Secrets 里的新凭据覆盖 WebDAV 加密状态，避免继续用已失效的旧状态
        creds = {"cookie": COOKIE, "refresh_token": REFRESH_TOKEN}
        if not store.save(creds):
            return report_and_exit(feishu, "凭据重置失败", "用 Secrets 覆盖 WebDAV 加密凭据状态时落盘失败。",
                                   "CRED_SAVE_FAIL", 2)
        print("[cred] 已按 RESET_CREDS 用 Secrets 覆盖 WebDAV 加密凭据状态")
    elif creds:
        print("[cred] 已从 WebDAV 读取加密凭据状态")
    if creds is None:
        if not COOKIE:
            return report_and_exit(
                feishu, "缺少 B 站凭据",
                "既没有从 WebDAV 读到凭据状态文件，也未配置 BILI_COOKIE。请配置 BILI_COOKIE / BILI_REFRESH_TOKEN / CRED_KEY。",
                "NO_CREDENTIAL", 2,
            )
        creds = {"cookie": COOKIE, "refresh_token": REFRESH_TOKEN}
        print("[cred] 使用 Secrets 首次引导凭据")
        if store is not None and not DRY_RUN:
            store.save(creds)

    cookie = creds.get("cookie", "")
    refresh_token = creds.get("refresh_token", "")
    client = BiliClient(cookie)

    # 2. 检查/刷新 Cookie（安全顺序）
    try:
        did, new_cookie, new_token, err = perform_refresh(client, store, refresh_token, DRY_RUN)
    except RiskControlError as e:
        return report_and_exit(feishu, "刷新 Cookie 触发风控", str(e), "REFRESH_RISK", 0)
    except BiliApiError as e:
        return report_and_exit(
            feishu, "Cookie 失效",
            f"Cookie 检查失败（{e}）。可能需要在 Secrets 更新 BILI_COOKIE / BILI_REFRESH_TOKEN。",
            "COOKIE_INVALID", 0,
        )
    except Exception as e:
        return report_and_exit(feishu, "Cookie 检查网络异常", f"无法连接 B 站接口：{e}", "NETWORK", 0)
    if err:
        return report_and_exit(feishu, "凭据落盘失败", err, "CRED_SAVE_FAIL", 0)
    if did:
        cookie = new_cookie
        client.set_cookie(cookie)
        print("[cred] Cookie 已刷新、refresh_token 已轮换并加密落盘")

    # 3. 解析 UP 主列表
    mids = parse_up_mids(URL_RAW)
    if not mids:
        return report_and_exit(feishu, "BILI_URL 未解析到有效 UP 主", f"原始内容：{URL_RAW[:120]}", "NO_URL", 2)
    print(f"[info] 待监视 UP 主 {len(mids)} 位：{mids}")

    # 4. 拉动态（沿 offset 翻页）做增量 diff
    backed_bvids = {k for k in history if k.startswith("BV")}
    stats: dict[str, dict] = {}
    new_items: list[dict] = []
    fails: list[str] = []

    for mid in mids:
        try:
            vids = client.get_space_dynamics(mid, page_limit=PAGE_LIMIT, stop_bvids=backed_bvids)
        except RiskControlError as e:
            save_history(history)
            return report_and_exit(feishu, "拉取空间动态触发风控",
                                   f"mid={mid}：{e}。本轮已中止，等下一轮。", "FETCH_RISK", 0)
        except BiliApiError as e:
            fails.append(f"UP {mid} 动态拉取失败：{e}")
            continue
        except Exception as e:
            fails.append(f"UP {mid} 动态拉取异常：{e}")
            continue
        up_name = safe_name(vids[0]["up_name"]) if vids else f"UP_{mid}"
        st = stats.setdefault(up_name, {"mid": mid, "new": 0, "skip": 0, "fail": 0})
        new_part, skip_part = classify_videos(vids, backed_bvids)
        st["skip"] += len(skip_part)
        for v in new_part:
            new_items.append(v)
            backed_bvids.add(v["bvid"])

    # dry-run：到此为止
    if DRY_RUN:
        print(f"[dry-run] 新增投稿 {len(new_items)} 个（受 MAX_PER_RUN={MAX_PER_RUN} 限制）：")
        for v in new_items[:MAX_PER_RUN]:
            print(f"  - {v['bvid']} {v['title']}")
        print(f"[dry-run] 监视 UP 主 {len(stats)} 位；凭据、加密状态文件、动态接口只读校验完成")
        print(f"[info] Run summary: Success 0, Skipped {sum(s['skip'] for s in stats.values())}, Failed 0")
        return 0

    # 5. 首轮基线：history 为空时默认只建基线不下载（可用 FIRST_RUN_SEED_ONLY=0 关闭）
    if is_first_run(history) and FIRST_RUN_SEED_ONLY and new_items:
        now_str = datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")
        for v in new_items:
            up_name = safe_name(v["up_name"]) or f"UP_{v['up_mid']}"
            history[v["bvid"]] = {
                "bvid": v["bvid"], "title": v["title"], "up": up_name, "mid": v["up_mid"],
                "pub_date": fmt_date(v["pub_ts"]), "status": "baseline", "parts": 0,
                "added_at": now_str,
            }
        save_history(history)
        feishu.push("【B站备份已建立基线】",
                    f"首次运行，已记录 {len(new_items)} 条历史投稿作为基线（不下载）。<br>"
                    f"后续运行仅增量下载新投稿；如需首轮立即下载，可将变量 FIRST_RUN_SEED_ONLY 设为 0。")
        print(f"[baseline] 首轮建立基线 {len(new_items)} 条，未下载")
        print(f"[info] Run summary: Success 0, Skipped {sum(s['skip'] for s in stats.values())}, Failed 0")
        return 0

    # 5.5 合集：枚举 UP 全部合集 + 指定合集链接，拉取后与 history 去重
    targets = parse_up_targets(URL_RAW)
    mid_name = {}
    for _up_name, _s in stats.items():
        if _s.get("mid") is not None:
            mid_name[str(_s.get("mid"))] = _up_name
    season_jobs: list[tuple] = []  # (mid, sid, meta)
    if FETCH_SEASONS:
        for _up_name, _s in list(stats.items()):
            _mid = _s.get("mid")
            if not _mid:
                continue
            try:
                _ses = client.get_user_seasons(_mid)
            except RiskControlError as e:
                save_history(history)
                return report_and_exit(feishu, "枚举合集触发风控", f"mid={_mid}：{e}", "SEASON_RISK", 0)
            except Exception as e:
                fails.append(f"UP {_mid} 合集枚举失败：{e}")
                continue
            for _se in _ses:
                season_jobs.append((str(_mid), str(_se["season_id"]), _se))
    for (_mid, _sid) in targets["seasons"]:
        season_jobs.append((str(_mid), str(_sid), {"season_id": _sid, "name": "", "total": 0}))

    _seen_season = set()
    for (_mid, _sid, _se) in season_jobs:
        if (_mid, _sid) in _seen_season:
            continue
        _seen_season.add((_mid, _sid))
        _prev = hist_seasons.get(_sid)
        _cur_total = int(_se.get("total") or 0)
        try:
            if _prev is None or _cur_total > int((_prev or {}).get("total") or 0):
                _items = client.get_season_archives(_mid, _sid, max_pages=SEASON_MAX_PAGES)
            else:
                _items = client.get_season_archives(_mid, _sid, max_pages=1)
        except RiskControlError as e:
            save_history(history)
            return report_and_exit(feishu, "拉取合集触发风控", f"season={_sid}：{e}", "SEASON_RISK", 0)
        except Exception as e:
            fails.append(f"合集 {_sid} 拉取失败：{e}")
            continue
        _up = safe_name(mid_name.get(_mid, "")) or f"UP_{_mid}"
        _added = 0
        for _it in _items:
            _bv = _it["bvid"]
            if _bv in backed_bvids:
                continue
            if not isinstance(history.get(_bv), dict):
                history[_bv] = {"bvid": _bv, "title": _it.get("title", ""), "up": _up,
                                "mid": _it.get("up_mid") or _mid, "pub_date": fmt_date(_it.get("pub_ts")),
                                "status": "queued", "season_id": _sid, "cover": _it.get("cover", ""),
                                "added_at": datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")}
                _added += 1
            backed_bvids.add(_bv)
        _pulled_all = (not _cur_total) or (len(_items) >= _cur_total)
        _rec = hist_seasons.get(_sid) or {}
        _rec.update({"mid": _mid, "name": _se.get("name", ""),
                     "synced_at": datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")})
        if _pulled_all:
            _rec["total"] = _cur_total or len(_items)
        hist_seasons[_sid] = _rec
        if _added:
            print(f"[season] {_sid}（{_se.get('name', '')}）新增待备份 {_added} 个")

    # 6. 构建任务：新投稿 + 近 30 天回扫（网络失败重试 / 分P增量）
    tasks: list[dict] = []
    seen_task: set[str] = set()
    for it in new_items:
        tasks.append({"it": it, "only_pages": None, "reason": "new"})
        seen_task.add(it["bvid"])
    # 合集发现后写入 queued 的待下载条目（不受近 30 天限制）
    for bvid, rec in list(history.items()):
        if not bvid.startswith("BV") or not isinstance(rec, dict) or bvid in seen_task:
            continue
        if rec.get("status") == "queued":
            tasks.append({"it": {"bvid": bvid, "title": rec.get("title", ""), "up_name": rec.get("up", ""),
                                 "up_mid": rec.get("mid"), "pub_ts": 0, "cover": rec.get("cover", ""),
                                 "up_avatar": ""}, "only_pages": None, "reason": "season"})
            seen_task.add(bvid)
    for bvid, rec in list(history.items()):
        if not bvid.startswith("BV") or not isinstance(rec, dict) or bvid in seen_task:
            continue
        if not is_recent(rec.get("pub_date"), RECENT_DAYS):
            continue
        base_it = {
            "bvid": bvid, "title": rec.get("title", ""), "up_name": rec.get("up", ""),
            "up_mid": rec.get("mid"), "pub_ts": 0, "cover": rec.get("cover", ""), "up_avatar": "",
        }
        if should_retry(rec):
            tasks.append({"it": base_it, "only_pages": None, "reason": "retry"})
            seen_task.add(bvid)
        elif rec.get("status") == "ok":
            tasks.append({"it": base_it, "only_pages": "auto", "reason": "newparts"})
            seen_task.add(bvid)

    # 7. 执行任务（资源护栏 + 上传即删 + 失败分类）
    work_dir = tempfile.mkdtemp(prefix="bili_dl_")
    downloader = Downloader(cookie, work_dir)
    success = 0
    budget_left = MAX_BYTES_PER_RUN
    risk_abort = False
    try:
        for idx, task in enumerate(tasks):
            if idx >= MAX_PER_RUN:
                print(f"[limit] 已达本轮处理上限 {MAX_PER_RUN}，停止后续任务")
                break
            if budget_left <= 0:
                print("[budget] 本轮字节预算用尽，停止后续下载")
                break
            it = task["it"]
            bvid = it["bvid"]
            up_name = safe_name(it.get("up_name") or (f"UP_{it.get('up_mid')}" if it.get("up_mid") else "UP_unknown"))
            st = stats.setdefault(up_name, {"mid": it.get("up_mid"), "new": 0, "skip": 0, "fail": 0})

            # 获取视频状态/详情
            try:
                status, view = client.get_video_status(bvid)
            except RiskControlError as e:
                fails.append(f"获取视频详情触发风控：{e}")
                risk_abort = True
                break
            except Exception as e:
                record_fail(history, bvid, it, up_name, "network", fails, st)
                continue
            if status == "deleted":
                rec = history.get(bvid) or {}
                rec.update({"bvid": bvid, "title": it.get("title", ""), "up": up_name,
                            "status": "unavailable", "note": "稿件已删除/失效"})
                history[bvid] = rec
                save_history(history)
                print(f"[skip] {bvid} 稿件已删除/失效，标记 unavailable")
                continue
            if status in ("auditing", "hidden", "unknown"):
                print(f"[skip] {bvid} 当前不可见（{status}），本轮跳过不下载")
                continue

            pages = (view or {}).get("pages") or [{"page": 1, "cid": 0, "part": it.get("title", "")}]
            rec = history.get(bvid)
            existing_parts = int(rec.get("parts", 0)) if isinstance(rec, dict) and rec.get("status") == "ok" else 0
            if task["reason"] == "newparts":
                only_pages = pending_pages(existing_parts, len(pages))
                if not only_pages:
                    continue  # 无新增分P
            else:
                only_pages = None

            try:
                qn, label = client.get_best_quality(bvid, pages[0].get("cid", 0))
            except Exception:
                qn, label = 0, "未知"
            pub_date = fmt_date(it.get("pub_ts")) if it.get("pub_ts") else (rec.get("pub_date") if isinstance(rec, dict) else DATE)
            title = safe_name(it.get("title") or (rec.get("title") if isinstance(rec, dict) else ""))

            def name_builder(pg, _t=title, _d=pub_date, _m=len(pages) > 1):
                if _m:
                    return f"{_d}_{_t}_p{int(pg.get('page') or 1)}"
                return f"{_d}_{_t}"

            try:
                results = downloader.download_bv(bvid, pages, name_builder, only_pages=only_pages)
            except Exception as e:
                record_fail(history, bvid, it, up_name, "other", fails, st)
                continue
            if any(r.get("risk_control") for r in results):
                fails.append(f"{bvid} 下载触发风控，本轮中止")
                risk_abort = True
                break

            # 上传（成功即删本地；字节护栏）
            uploaded, resolutions, ok_parts, bv_bytes, budget_hit = [], [], 0, 0, False
            wd.makedirs(f"bilibili/{up_name}")
            for r in results:
                if not r["ok"]:
                    record_fail(history, bvid, it, up_name, r.get("error_kind", "other"), fails, st)
                    continue
                ok_parts += 1
                size = os.path.getsize(r["video_path"]) if r.get("video_path") and os.path.exists(r["video_path"]) else 0
                if budget_exceeded(bv_bytes, size, budget_left):
                    for f in r["files"]:
                        try:
                            os.remove(f)
                        except Exception:
                            pass
                    budget_hit = True
                    break
                bv_bytes += size
                if r.get("resolution"):
                    resolutions.append(r["resolution"])
                _qlab = r.get("quality_label") or label or "未知"
                for local in r["files"]:
                    remote = f"bilibili/{up_name}/[{_qlab}]_{Path(local).name}"
                    if wd.put_file(remote, local):
                        uploaded.append(remote)
                        try:
                            os.remove(local)  # 上传成功立即删本地
                        except Exception:
                            pass
                    else:
                        fails.append(f"{bvid} 上传失败：{wd.last_error}")
            budget_left -= bv_bytes

            if uploaded and ok_parts > 0:
                actual_label = next((r.get("quality_label") for r in results if r.get("quality_label")), label)
                prev_files = rec.get("files", []) if isinstance(rec, dict) else []
                total_parts = max(existing_parts, max(only_pages) if only_pages else len(pages))
                history[bvid] = {
                    "bvid": bvid,
                    "title": it.get("title") or (rec.get("title") if isinstance(rec, dict) else ""),
                    "up": up_name,
                    "mid": it.get("up_mid") or (rec.get("mid") if isinstance(rec, dict) else None),
                    "pub_date": pub_date,
                    "qn": qn,
                    "quality": actual_label,
                    "resolution": resolutions[0] if resolutions else "",
                    "parts": total_parts,
                    "files": prev_files + uploaded,
                    "backed_up_at": datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S"),
                    "status": "ok",
                    "fail_count": 0,
                }
                success += 1
                st["new"] += 1
                save_history(history)
                print(f"[ok] {bvid} 已备份（画质 {actual_label}，本次 {ok_parts} P）")

            # 封面 / 头像（仅新视频）
            if task["reason"] == "new" and uploaded:
                cover_url = it.get("cover")
                if cover_url:
                    cd = fetch_bytes(cover_url)
                    if cd:
                        wd.makedirs(f"bilibili/{up_name}/封面")
                        wd.put(f"bilibili/{up_name}/封面/{pub_date}_{title}.jpg", cd)
                av = it.get("up_avatar")
                if av and avatars.get(up_name) != av:
                    ad = fetch_bytes(av)
                    if ad and wd.put(f"bilibili/{up_name}/avatar_{DATE}.jpg", ad):
                        avatars[up_name] = av

            if budget_hit:
                print("[budget] 单视频超出剩余字节预算，停止后续下载")
                break
            time.sleep(random.randint(2, 6))
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    # 8. 失效抽查（区分 确定删除 vs 审核中/仅自己可见）
    invalid_now: list[str] = []
    backed_ok = [k for k in history if k.startswith("BV")
                 and isinstance(history[k], dict) and history[k].get("status") == "ok"]
    if backed_ok:
        sample = random.sample(backed_ok, min(len(backed_ok), INVALID_SAMPLE))
        for bvid in sample:
            try:
                status, _ = client.get_video_status(bvid)
            except RiskControlError:
                break
            except Exception:
                continue
            rec = history.get(bvid, {})
            if status == "deleted":
                rec["status"] = "invalid"
                if not rec.get("invalid_notified"):
                    invalid_now.append(f"{bvid} {rec.get('title', '')}")
                    rec["invalid_notified"] = True
                history[bvid] = rec
            elif status in ("auditing", "hidden", "unknown"):
                rec["last_status"] = status  # 仅记录，不报警，避免误报
                history[bvid] = rec

    # 9. 保存 + 战报
    save_history(history)
    tot_new = sum(s["new"] for s in stats.values())
    tot_skip = sum(s["skip"] for s in stats.values())
    tot_fail = sum(s["fail"] for s in stats.values())
    print(f"[info] Run summary: Success {tot_new}, Skipped {tot_skip}, Failed {tot_fail}")
    if fails:
        print(f"[diag] fails({len(fails)}): " + " | ".join(str(x) for x in fails[:8]))
    if invalid_now:
        print(f"[diag] invalid_now({len(invalid_now)}): " + " | ".join(str(x) for x in invalid_now[:8]))

    if risk_abort:
        feishu.p0("下载触发风控，本轮中止",
                  "遇到 -352 类风控，已停止本轮下载，等待下一轮。请勿频繁手动触发。", "DOWNLOAD_RISK")

    has_change = (tot_new > 0) or (tot_fail > 0) or bool(fails) or bool(invalid_now)
    if not has_change:
        print("[info] 本轮无新增、无失败、无失效，跳过飞书推送（幂等空转）")
        return 0

    title, content = build_report(stats, fails, invalid_now, "")
    if not feishu.push(title, content):
        print("[warn] 飞书推送失败（已重试），请检查 FEISHU_WEBHOOK", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
