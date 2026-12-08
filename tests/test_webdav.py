# -*- coding: utf-8 -*-
"""test_webdav.py - WebDAV 上传重试与错误分类测试（用 mock 替换 requests）。"""
import webdav as wdmod
from webdav import WebDAV


class Resp:
    def __init__(self, code):
        self.status_code = code


def test_put_retries_then_succeeds(monkeypatch):
    calls = {"n": 0}

    def fake_put(url, data=None, auth=None, headers=None, timeout=None):
        calls["n"] += 1
        return Resp(500 if calls["n"] == 1 else 201)

    monkeypatch.setattr(wdmod.requests, "put", fake_put)
    monkeypatch.setattr(wdmod.time, "sleep", lambda s: None)

    w = WebDAV("https://dav.example.com/dav", "u", "p")
    assert w.put("a/b.txt", b"hello") is True
    assert calls["n"] == 2  # 第一次 500，第二次 201
    assert w.last_error == ""


def test_put_auth_error_message(monkeypatch):
    monkeypatch.setattr(wdmod.requests, "put", lambda *a, **k: Resp(401))
    monkeypatch.setattr(wdmod.time, "sleep", lambda s: None)

    w = WebDAV("https://dav.example.com/dav", "u", "p")
    assert w.put("a.txt", b"x", retry=1) is False
    assert "认证失败" in w.last_error


def test_explain_codes():
    assert "存储空间已满" in WebDAV._explain(507)
    assert "不存在" in WebDAV._explain(404)
    assert "HTTP 418" in WebDAV._explain(418)
