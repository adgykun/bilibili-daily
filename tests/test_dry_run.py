# -*- coding: utf-8 -*-
"""test_dry_run.py - main() 在 DRY_RUN 模式下的离线端到端集成测试。

不联网、不下载、不上传、不推送，验证 dry-run 分支可走通并输出预期摘要。
"""
import main


class FakeWebDAV:
    def __init__(self, *a, **k):
        self.store = {}
        self.last_error = ""

    def get(self, path, retry: int = 3):
        return self.store.get(path)

    def put(self, path, data, retry: int = 3):
        self.store[path] = data
        return True

    def makedirs(self, path):
        return True

    def exists(self, path):
        return path in self.store

    def copy(self, src, dst, overwrite: bool = True, retry: int = 2):
        return True

    def move(self, src, dst, overwrite: bool = True, retry: int = 2):
        return True


class FakeClient:
    def __init__(self, cookie: str = ""):
        self.cookie = cookie

    def cookie_need_refresh(self):
        return (False, 0)

    def cookie_header(self):
        return self.cookie

    def set_cookie(self, c):
        self.cookie = c

    def get_space_dynamics(self, host_mid, page_limit: int = 20, stop_bvids=None):
        return [{
            "bvid": "BV1TEST", "title": "测试视频", "up_name": "测试UP",
            "up_mid": 123, "pub_ts": 0, "cover": "", "up_avatar": "",
        }]


def test_dry_run_offline(monkeypatch, capsys):
    monkeypatch.setattr(main, "DRY_RUN", True)
    monkeypatch.setattr(main, "COOKIE", "SESSDATA=x; bili_jct=y")
    monkeypatch.setattr(main, "REFRESH_TOKEN", "rt")
    monkeypatch.setattr(main, "CRED_KEY", "")
    monkeypatch.setattr(main, "URL_RAW", "https://space.bilibili.com/123")
    monkeypatch.setattr(main, "WD_URL", "https://dav.example.com")
    monkeypatch.setattr(main, "MAX_PER_RUN", 5)
    monkeypatch.setattr(main, "WebDAV", lambda *a, **k: FakeWebDAV())
    monkeypatch.setattr(main, "BiliClient", FakeClient)

    code = main.main()
    out = capsys.readouterr().out

    assert code == 0
    assert "[dry-run]" in out
    assert "Run summary: Success 0" in out
