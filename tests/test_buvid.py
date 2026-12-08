# -*- coding: utf-8 -*-
"""test_buvid.py - buvid3/buvid4 补齐测试（加固 7）。"""
from bili_api import BiliClient


class _Resp:
    def __init__(self, j):
        self._j = j

    def json(self):
        return self._j


def test_ensure_buvid_fills_when_missing(monkeypatch):
    c = BiliClient("SESSDATA=x")

    def fake_get(url, params=None, timeout=None):
        return _Resp({"code": 0, "data": {"b_3": "B3VAL", "b_4": "B4VAL"}})

    monkeypatch.setattr(c.session, "get", fake_get)
    c.ensure_buvid()
    assert c.session.cookies.get("buvid3") == "B3VAL"
    assert c.session.cookies.get("buvid4") == "B4VAL"


def test_ensure_buvid_skips_when_present(monkeypatch):
    c = BiliClient("SESSDATA=x; buvid3=a; buvid4=b")

    def boom(*a, **k):
        raise AssertionError("已有 buvid3/buvid4 时不应请求 spi 接口")

    monkeypatch.setattr(c.session, "get", boom)
    c.ensure_buvid()  # 不抛异常即通过
