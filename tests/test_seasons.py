# -*- coding: utf-8 -*-
"""test_seasons.py - 合集功能测试（链接解析 + 合集列表/合集视频翻页）。"""
from bili_api import BiliClient
from main import parse_up_targets


def test_parse_space_link():
    r = parse_up_targets("https://space.bilibili.com/313310554")
    assert r["mids"] == ["313310554"]
    assert r["seasons"] == []


def test_parse_season_link_lists():
    r = parse_up_targets("https://space.bilibili.com/123/lists/456?type=season")
    assert r["seasons"] == [("123", "456")]
    assert r["mids"] == []


def test_parse_channel_collectiondetail():
    r = parse_up_targets("https://space.bilibili.com/123/channel/collectiondetail?sid=789")
    assert r["seasons"] == [("123", "789")]


def test_parse_mixed_and_digits():
    r = parse_up_targets("https://space.bilibili.com/1 https://space.bilibili.com/2/lists/9")
    assert r["mids"] == ["1"]
    assert ("2", "9") in r["seasons"]
    assert parse_up_targets("123 456")["mids"] == ["123", "456"]


def test_get_user_seasons(monkeypatch):
    c = BiliClient("SESSDATA=x; buvid3=a; buvid4=b")

    def fake_get(url, params=None, wbi=False):
        return {"items_lists": {"seasons_list": [
            {"meta": {"season_id": 456, "name": "合集A", "total": 3,
                      "cover": "http://y/c.jpg", "mid": 123}}],
            "page": {"total": 1}}}

    monkeypatch.setattr(c, "_get", fake_get)
    s = c.get_user_seasons("123")
    assert s[0]["season_id"] == 456
    assert s[0]["name"] == "合集A"
    assert s[0]["total"] == 3
    assert s[0]["cover"] == "https://y/c.jpg"


def test_get_season_archives_pagination(monkeypatch):
    c = BiliClient("SESSDATA=x; buvid3=a; buvid4=b")
    pages = {
        1: {"archives": [{"bvid": "BV1", "title": "t1", "pic": "http://x/a.jpg", "pubdate": 100}],
            "page": {"total": 2, "page_num": 1, "page_size": 1}},
        2: {"archives": [{"bvid": "BV2", "title": "t2", "pic": "http://x/b.jpg", "pubdate": 200}],
            "page": {"total": 2}},
    }

    def fake_get(url, params=None, wbi=False):
        return pages.get(int(params.get("page_num", 1)), {"archives": [], "page": {"total": 2}})

    monkeypatch.setattr(c, "_get", fake_get)
    items = c.get_season_archives("123", "456", page_size=1, max_pages=5)
    assert [i["bvid"] for i in items] == ["BV1", "BV2"]
    assert items[0]["cover"] == "https://x/a.jpg"
    assert items[0]["_source"] == "season"
    assert items[0]["pub_ts"] == 100