# -*- coding: utf-8 -*-
"""bili_api.py - B 站接口封装

包含：
    - WBI 签名算法（纯函数，便于用官方样例做单测对拍）
    - 空间动态列表拉取（x/polymer/web-dynamic/v1/feed/space），沿 offset 翻页直到
      遇到已知项或达到页数上限，筛选出视频投稿
    - 视频详情 / 播放清晰度查询；失效状态区分「确定删除」与「审核中/仅自己可见」
    - buvid3/buvid4 缺失时自动调用 x/frontend/finger/spi 补齐（-352 常见根因）
    - Web 端 Cookie 刷新原子步骤（cookie/info → CorrespondPath → refresh_csrf
      → cookie/refresh → confirm/refresh）。安全落盘顺序由上层 main 编排。

接口依据：pskdje/bilibili-API-collect（space.md / wbi.md / cookie_refresh.md）。
实现思路参考：amtoaer/bili-sync。
"""
from __future__ import annotations

import hashlib
import re
import time
import urllib.parse
from functools import reduce

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

# ---- 接口地址 ----
API_NAV = "https://api.bilibili.com/x/web-interface/nav"
API_SPACE = "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space"
API_VIEW = "https://api.bilibili.com/x/web-interface/view"
API_PLAYURL = "https://api.bilibili.com/x/player/wbi/playurl"
API_SPI = "https://api.bilibili.com/x/frontend/finger/spi"
API_SEASONS = "https://api.bilibili.com/x/polymer/web-space/seasons_series_list"
API_SEASON_ARCHIVES = "https://api.bilibili.com/x/polymer/web-space/seasons_archives_list"
API_COOKIE_INFO = "https://passport.bilibili.com/x/passport-login/web/cookie/info"
API_COOKIE_REFRESH = "https://passport.bilibili.com/x/passport-login/web/cookie/refresh"
API_COOKIE_CONFIRM = "https://passport.bilibili.com/x/passport-login/web/confirm/refresh"
CORRESPOND_URL = "https://www.bilibili.com/correspond/1/{path}"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
REFERER = "https://www.bilibili.com/"

# WBI 重排映射表（官方逆向，长 64）
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
    36, 20, 34, 44, 52,
]

# 清晰度 qn 对照
QUALITY_MAP = {
    127: "8K", 126: "杜比视界", 125: "4K HDR", 120: "4K", 116: "1080P60",
    112: "1080P+", 100: "智能修复", 80: "1080P", 74: "720P60", 64: "720P",
    32: "480P", 16: "360P",
}

# CorrespondPath 用的官方 RSA 公钥（PEM）
CORRESPOND_PUBLIC_KEY = """-----BEGIN PUBLIC KEY-----
MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDLgd2OAkcGVtoE3ThUREbio0Eg
Uc/prcajMKXvkCKFCWhJYJcLkcM2DKKcSeFpD/j6Boy538YXnR6VhcuUJOhH2x71
nzPjfdTcqMz7djHum0qSZA0AyCBDABUqCrfNgCiJ00Ra7GmRj+YCK1NJEuewlb40
JNrRuoEUXpabUzGB8QIDAQAB
-----END PUBLIC KEY-----"""


class BiliApiError(Exception):
    """B 站接口返回非 0 code 时抛出。"""

    def __init__(self, code, message, raw=None):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.raw = raw


class RiskControlError(Exception):
    """触发风控（如 -352）时抛出，调用方应中止本轮而非硬重试。"""


# ------------------------------------------------------------------
# 纯函数（可离线单测）
# ------------------------------------------------------------------
def get_mixin_key(img_key: str, sub_key: str) -> str:
    """把 img_key + sub_key 按重排表打乱，取前 32 位得到 mixin_key。"""
    orig = img_key + sub_key
    return reduce(lambda s, i: s + orig[i], MIXIN_KEY_ENC_TAB, "")[:32]


def sign_wbi(params: dict, img_key: str, sub_key: str, wts: int | None = None) -> str:
    """对查询参数做 WBI 签名，返回可直接拼到 URL 后面的 query 字符串（含 wts、w_rid）。"""
    mixin_key = get_mixin_key(img_key, sub_key)
    if wts is None:
        wts = int(time.time())
    p = {k: "".join(ch for ch in str(v) if ch not in "!'()*") for k, v in params.items()}
    p["wts"] = wts
    p = dict(sorted(p.items()))
    query = urllib.parse.urlencode(p, quote_via=urllib.parse.quote)
    w_rid = hashlib.md5((query + mixin_key).encode()).hexdigest()
    return f"{query}&w_rid={w_rid}"


def gen_correspond_path(timestamp_ms: int) -> str:
    """用 RSA-OAEP(SHA256) 加密 'refresh_{时间戳}'，返回小写十六进制串（CorrespondPath）。"""
    pub = serialization.load_pem_public_key(CORRESPOND_PUBLIC_KEY.encode())
    msg = f"refresh_{timestamp_ms}".encode()
    encrypted = pub.encrypt(
        msg,
        padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()),
                     algorithm=hashes.SHA256(), label=None),
    )
    return encrypted.hex()


def classify_view_error(code) -> str:
    """把视频详情接口的错误码归类为：deleted / auditing / hidden / unknown。

    - deleted  ：确定删除或失效（应报警）
    - auditing ：审核中（只记录，不报警）
    - hidden   ：仅自己可见 / 私密（只记录，不报警）
    - unknown  ：其它未知（只记录，不报警，避免误报）
    """
    if code in (-404, -403):
        return "deleted"
    if code == 62004:
        return "auditing"
    if code in (62002, 62012):
        return "hidden"
    return "unknown"


def _to_https(url: str) -> str:
    """把 http 资源链接升级为 https。"""
    if url and url.startswith("http://"):
        return "https://" + url[len("http://"):]
    return url or ""


class BiliClient:
    """B 站 Web 接口客户端（基于 requests.Session 管理 Cookie）。"""

    def __init__(self, cookie: str = ""):
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": UA, "Referer": REFERER})
        self._wbi_cache = None
        self.set_cookie(cookie)

    # ---- Cookie 管理 ----
    def set_cookie(self, cookie_str: str) -> None:
        """用一整段 Cookie 字符串重置会话。"""
        self.session.cookies.clear()
        for kv in (cookie_str or "").split(";"):
            if "=" in kv:
                k, v = kv.split("=", 1)
                self.session.cookies.set(k.strip(), v.strip())
        self._wbi_cache = None

    def cookie_names(self) -> set:
        """返回当前会话已存在的 Cookie 名集合。"""
        return {c.name for c in self.session.cookies}

    def cookie_header(self) -> str:
        """把当前会话 Cookie 拼回请求头字符串。"""
        return "; ".join(f"{c.name}={c.value}" for c in self.session.cookies)

    def sessdata(self) -> str:
        return self.session.cookies.get("SESSDATA", "")

    def bili_jct(self) -> str:
        return self.session.cookies.get("bili_jct", "")

    # ---- buvid 补齐 ----
    def ensure_buvid(self) -> None:
        """缺少 buvid3/buvid4 时调用 finger/spi 补齐（-352 常见根因）。"""
        names = self.cookie_names()
        if "buvid3" in names and "buvid4" in names:
            return
        try:
            r = self.session.get(API_SPI, timeout=30)
            j = r.json()
        except Exception:
            return
        data = j.get("data") or {}
        if data.get("b_3") and "buvid3" not in names:
            self.session.cookies.set("buvid3", data["b_3"])
        if data.get("b_4") and "buvid4" not in names:
            self.session.cookies.set("buvid4", data["b_4"])

    # ---- 底层请求 ----
    def _get(self, url: str, params: dict | None = None, wbi: bool = False):
        """GET 请求并解析 JSON。wbi=True 时自动对参数签名。"""
        if wbi:
            img, sub = self.get_wbi_keys()
            query = sign_wbi(params or {}, img, sub)
            r = self.session.get(f"{url}?{query}", timeout=30)
        else:
            r = self.session.get(url, params=params or {}, timeout=30)
        try:
            j = r.json()
        except Exception:
            raise BiliApiError(-1, f"非 JSON 响应（HTTP {r.status_code}）", r.text[:300])
        code = j.get("code")
        if code == -352:
            raise RiskControlError("触发风控 -352，请稍后再试")
        if code != 0:
            raise BiliApiError(code, j.get("message", ""), j)
        return j.get("data") or {}

    def get_wbi_keys(self) -> tuple[str, str]:
        """从 nav 接口取 img_key / sub_key（每日更替，本进程内缓存）。"""
        if self._wbi_cache:
            return self._wbi_cache
        r = self.session.get(API_NAV, timeout=30)
        try:
            j = r.json()
        except Exception:
            raise BiliApiError(-1, "nav 接口返回异常")
        wbi = ((j.get("data") or {}).get("wbi_img") or {})
        img_url = wbi.get("img_url", "")
        sub_url = wbi.get("sub_url", "")
        img = img_url.rsplit("/", 1)[-1].split(".")[0]
        sub = sub_url.rsplit("/", 1)[-1].split(".")[0]
        if not img or not sub:
            raise BiliApiError(-1, "无法获取 WBI 密钥（img_key/sub_key 为空）")
        self._wbi_cache = (img, sub)
        return self._wbi_cache

    # ---- 空间动态 ----
    def get_space_dynamics(self, host_mid, page_limit: int = 20,
                           stop_bvids: set | None = None) -> list[dict]:
        """沿 offset 翻页拉取某 UP 主空间动态，只返回视频投稿。

        翻页直到：遇到 stop_bvids 中的已备份 BV（增量边界）／无更多／达到页数上限。
        不再只取第一页，避免 Actions 丢跑几天后漏稿。
        """
        self.ensure_buvid()
        stop_bvids = stop_bvids or set()
        result: list[dict] = []
        seen: set[str] = set()
        offset = ""
        pages = 0
        while pages < page_limit:
            params = {
                "host_mid": str(host_mid),
                "timezone_offset": -480,
                "platform": "web",
                "features": ("itemOpusStyle,listOnlyfans,opusBigCover,onlyfansVote,"
                             "forwardListHidden,decorationCard,commentsNewVersion,"
                             "onlyfansAssetsV2,ugcDelete,onlyfansQaCard"),
            }
            if offset:
                params["offset"] = offset
            data = self._get(API_SPACE, params, wbi=True)
            pages += 1
            hit_stop = False
            for it in data.get("items") or []:
                v = self._extract_video(it)
                if not v or v["bvid"] in seen:
                    continue
                seen.add(v["bvid"])
                if v["bvid"] in stop_bvids:
                    hit_stop = True
                    break
                result.append(v)
            if hit_stop or not data.get("has_more"):
                break
            new_offset = data.get("offset", "")
            if not new_offset or new_offset == offset:
                break
            offset = new_offset
        return result

    @staticmethod
    def _extract_video(item: dict) -> dict | None:
        """从一条动态里提取视频投稿信息；非视频投稿返回 None。"""
        if item.get("type") not in ("DYNAMIC_TYPE_AV", "DYNAMIC_TYPE_UGC_SEASON"):
            return None
        modules = item.get("modules") or {}
        major = (modules.get("module_dynamic") or {}).get("major") or {}
        if major.get("type") not in ("MAJOR_TYPE_ARCHIVE", "MAJOR_TYPE_UGC_SEASON"):
            return None
        archive = major.get("archive") or {}
        bvid = archive.get("bvid")
        if not bvid:
            return None
        author = modules.get("module_author") or {}
        return {
            "bvid": bvid,
            "aid": archive.get("aid", ""),
            "title": archive.get("title", ""),
            "cover": _to_https(archive.get("cover", "")),
            "duration": archive.get("duration_text", ""),
            "pub_ts": author.get("pub_ts") or 0,
            "up_name": author.get("name", ""),
            "up_mid": author.get("mid") or 0,
            "up_avatar": _to_https(author.get("face", "")),
        }

    # ---- 视频详情 / 状态 / 清晰度 ----
    def get_video_status(self, bvid: str) -> tuple[str, dict | None]:
        """获取视频状态，返回 (status, data)。status 见 classify_view_error。"""
        try:
            data = self._get(API_VIEW, {"bvid": bvid})
            return "ok", data
        except BiliApiError as e:
            return classify_view_error(e.code), None

    def get_video_view(self, bvid: str) -> dict | None:
        """兼容用法：仅当状态为 ok 时返回详情数据，否则返回 None。"""
        status, data = self.get_video_status(bvid)
        return data if status == "ok" else None

    def get_best_quality(self, bvid: str, cid: int) -> tuple[int, str]:
        """查询当前账号对该视频可用的最高清晰度，返回 (qn, 画质名称)。"""
        params = {"bvid": bvid, "cid": cid, "qn": 127, "fnver": 0, "fnval": 4048, "fourk": 1}
        try:
            data = self._get(API_PLAYURL, params, wbi=True)
        except (BiliApiError, RiskControlError):
            return 0, "未知"
        formats = data.get("support_formats") or []
        if formats:
            best = max(formats, key=lambda f: f.get("quality", 0))
            qn = int(best.get("quality", 0))
            label = best.get("new_description") or QUALITY_MAP.get(qn, str(qn))
            return qn, label
        aq = data.get("accept_quality") or []
        if aq:
            qn = int(max(aq))
            return qn, QUALITY_MAP.get(qn, str(qn))
        return 0, "未知"

    # ---- 合集（seasons）----
    def get_user_seasons(self, mid, page_size: int = 20, max_pages: int = 10) -> list[dict]:
        """枚举某 UP 创建的所有合集，返回 [{season_id,name,total,cover,mid}]。"""
        page_size = min(int(page_size), 20)  # B 站该接口 page_size > 20 会返回 -400
        out: list[dict] = []
        seen: set = set()
        page = 1
        while page <= max_pages:
            params = {"mid": str(mid), "page_num": page, "page_size": page_size,
                      "web_location": "333.999"}
            data = self._get(API_SEASONS, params, wbi=True)
            il = data.get("items_lists") or {}
            seasons = il.get("seasons_list") or []
            for s in seasons:
                meta = s.get("meta") or {}
                sid = meta.get("season_id")
                if sid and sid not in seen:
                    seen.add(sid)
                    out.append({
                        "season_id": sid,
                        "name": meta.get("name", ""),
                        "total": int(meta.get("total") or 0),
                        "cover": _to_https(meta.get("cover", "")),
                        "mid": meta.get("mid") or mid,
                    })
            pg = il.get("page") or {}
            total = int(pg.get("total") or 0)
            if not seasons or page * page_size >= total:
                break
            page += 1
        return out

    def get_season_archives(self, mid, season_id, page_size: int = 50,
                            max_pages: int = 20) -> list[dict]:
        """拉取某合集内视频（翻页），返回与空间动态一致的 item 结构。"""
        out: list[dict] = []
        seen: set = set()
        page = 1
        while page <= max_pages:
            params = {"mid": str(mid), "season_id": str(season_id), "sort_reverse": "false",
                      "page_num": page, "page_size": page_size, "web_location": "333.999"}
            data = self._get(API_SEASON_ARCHIVES, params, wbi=True)
            archives = data.get("archives") or []
            meta = data.get("meta") or {}
            pg = data.get("page") or {}
            up_mid = meta.get("mid") or mid
            for a in archives:
                bvid = a.get("bvid")
                if not bvid or bvid in seen:
                    continue
                seen.add(bvid)
                out.append({
                    "bvid": bvid,
                    "aid": a.get("aid", ""),
                    "title": a.get("title", ""),
                    "cover": _to_https(a.get("pic", "")),
                    "duration": "",
                    "pub_ts": a.get("pubdate") or a.get("ctime") or 0,
                    "up_name": "",
                    "up_mid": up_mid,
                    "up_avatar": "",
                    "_source": "season",
                    "_season_id": season_id,
                })
            total = int(pg.get("total") or meta.get("total") or 0)
            if not archives or page * page_size >= total:
                break
            page += 1
        return out

    # ---- Cookie 刷新原子步骤 ----
    def cookie_need_refresh(self) -> tuple[bool, int]:
        """检查是否需要刷新 Cookie，返回 (need, timestamp_ms)。"""
        r = self.session.get(API_COOKIE_INFO, params={"csrf": self.bili_jct()}, timeout=30)
        try:
            j = r.json()
        except Exception:
            raise BiliApiError(-1, "cookie/info 接口返回异常")
        if j.get("code") == -101:
            raise BiliApiError(-101, "账号未登录（Cookie 可能已失效）")
        if j.get("code") != 0:
            raise BiliApiError(j.get("code"), j.get("message", ""))
        data = j.get("data") or {}
        return bool(data.get("refresh")), int(data.get("timestamp") or 0)

    def get_refresh_csrf(self, correspond_path: str) -> str:
        """GET 对应页并从中提取 refresh_csrf。"""
        r = self.session.get(CORRESPOND_URL.format(path=correspond_path),
                             headers={"Referer": REFERER}, timeout=30)
        if r.status_code == 404:
            raise BiliApiError(-404, "CorrespondPath 已过期或错误")
        m = re.search(r'<div[^>]*id="1-name"[^>]*>\s*([0-9a-zA-Z]+)\s*</div>', r.text)
        if not m:
            raise BiliApiError(-1, "未能从对应页提取 refresh_csrf")
        return m.group(1).strip()

    def refresh_cookie(self, refresh_csrf: str, refresh_token: str) -> tuple[str, str]:
        """执行刷新；返回 (新的整段 cookie, 新的 refresh_token)。只刷新，不 confirm。"""
        data = {
            "csrf": self.bili_jct(),
            "refresh_csrf": refresh_csrf,
            "source": "main_web",
            "refresh_token": refresh_token,
        }
        r = self.session.post(API_COOKIE_REFRESH, data=data, timeout=30)
        j = r.json()
        if j.get("code") != 0:
            raise BiliApiError(j.get("code"), j.get("message", ""))
        new_token = (j.get("data") or {}).get("refresh_token", "")
        return self.cookie_header(), new_token

    def confirm_refresh(self, old_refresh_token: str) -> bool:
        """确认刷新，使旧 refresh_token 失效。csrf 用新 Cookie 的 bili_jct。"""
        data = {"csrf": self.bili_jct(), "refresh_token": old_refresh_token}
        r = self.session.post(API_COOKIE_CONFIRM, data=data, timeout=30)
        try:
            return r.json().get("code") == 0
        except Exception:
            return False
