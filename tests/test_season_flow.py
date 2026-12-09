# -*- coding: utf-8 -*-
"""test_season_flow.py - 合集收集→queued 入队→消费 的离线集成测试。

不联网、不下载：用 Fake 客户端/下载器/网盘跑一遍 main() 的合集分支，
确认能正常枚举合集、写入 queued、并被任务队列消费（这里下载故意失败→记为 failed）。
"""
import os
import tempfile
import main


class FakeWebDAV:
    def __init__(self, *a, **k):
        self.last_error = ""

    def makedirs(self, p):
        return True

    def put_file(self, remote, local, retry=3):
        return True

    def put(self, path, data, retry=3):
        return True

    def get(self, path, retry=3):
        return None

    def exists(self, path):
        return False

    def move(self, *a, **k):
        return True

    def copy(self, *a, **k):
        return True


class FakeDownloader:
    def __init__(self, cookie, work_dir):
        pass

    def download_bv(self, bvid, pages, name_builder, only_pages=None):
        # 故意失败，验证 record_fail 分支且不抛异常
        return [{"page": 1, "ok": False, "risk_control": False, "error_kind": "other",
                 "error": "fake fail", "files": [], "video_path": None,
                 "danmaku_path": None, "resolution": None}]


class FakeClient:
    def __init__(self, cookie=""):
        self.cookie = cookie

    def cookie_need_refresh(self):
        return (False, 0)

    def cookie_header(self):
        return self.cookie

    def set_cookie(self, c):
        self.cookie = c

    def get_space_dynamics(self, host_mid, page_limit=20, stop_bvids=None):
        return []

    def get_user_seasons(self, mid, page_size=50, max_pages=10):
        return [{"season_id": "456", "name": "测试合集", "total": 2, "cover": "", "mid": mid}]

    def get_season_archives(self, mid, season_id, page_size=50, max_pages=20):
        return [
            {"bvid": "BVSEA1", "title": "s1", "cover": "", "pub_ts": 0, "up_name": "",
             "up_mid": mid, "up_avatar": "", "_source": "season", "_season_id": season_id},
            {"bvid": "BVSEA2", "title": "s2", "cover": "", "pub_ts": 0, "up_name": "",
             "up_mid": mid, "up_avatar": "", "_source": "season", "_season_id": season_id},
        ]

    def get_video_status(self, bvid):
        return ("ok", {"pages": [{"page": 1, "cid": 1, "part": bvid}]})

    def get_best_quality(self, bvid, cid):
        return (80, "1080P")


def test_season_collect_and_consume(monkeypatch):
    tmp = tempfile.mkdtemp()
    hist = os.path.join(tmp, "history.json")
    monkeypatch.setattr(main, "HIST_FILE", hist)
    monkeypatch.setattr(main, "DRY_RUN", False)
    monkeypatch.setattr(main, "COOKIE", "SESSDATA=x; bili_jct=y")
    monkeypatch.setattr(main, "REFRESH_TOKEN", "")
    monkeypatch.setattr(main, "CRED_KEY", "")
    monkeypatch.setattr(main, "URL_RAW", "https://space.bilibili.com/123")
    monkeypatch.setattr(main, "WD_URL", "https://dav.example.com")
    monkeypatch.setattr(main, "FEISHU_WEBHOOK", "")
    monkeypatch.setattr(main, "MAX_PER_RUN", 5)
    monkeypatch.setattr(main, "FETCH_SEASONS", True)
    monkeypatch.setattr(main, "SEASON_MAX_PAGES", 20)
    monkeypatch.setattr(main, "has_ffmpeg", lambda: True)
    monkeypatch.setattr(main, "WebDAV", lambda *a, **k: FakeWebDAV())
    monkeypatch.setattr(main, "BiliClient", FakeClient)
    monkeypatch.setattr(main, "Downloader", FakeDownloader)

    code = main.main()
    assert code == 0

    import json
    data = json.load(open(hist, encoding="utf-8"))
    # 合集视频被枚举并入队，随后被任务消费（下载失败 → failed）
    assert "BVSEA1" in data and "BVSEA2" in data
    assert data["BVSEA1"]["status"] == "failed"
    # _seasons 记录已写入
    assert "456" in data.get("_seasons", {})