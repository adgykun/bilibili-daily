# -*- coding: utf-8 -*-
"""test_pagination.py - 空间动态沿 offset 翻页测试（加固 6）。"""
from bili_api import BiliClient


def _video(bvid):
    return {
        "type": "DYNAMIC_TYPE_AV",
        "modules": {
            "module_dynamic": {"major": {"type": "MAJOR_TYPE_ARCHIVE",
                                          "archive": {"bvid": bvid, "title": "t"}}},
            "module_author": {"pub_ts": 0, "name": "UP", "mid": 1, "face": ""},
        },
    }


def test_pagination_follows_offset_until_known(monkeypatch):
    # Cookie 自带 buvid3/buvid4，ensure_buvid 不会触发网络请求
    c = BiliClient("SESSDATA=x; buvid3=a; buvid4=b")
    pages = {
        None: {"items": [_video("BVnew1"), _video("BVnew2")], "has_more": True, "offset": "o1"},
        "o1": {"items": [_video("BVnew3"), _video("BVold")], "has_more": True, "offset": "o2"},
        "o2": {"items": [_video("BVolder")], "has_more": False},
    }

    def fake_get(url, params=None, wbi=False):
        key = (params or {}).get("offset") or None
        return pages.get(key, {"items": [], "has_more": False})

    monkeypatch.setattr(c, "_get", fake_get)
    res = c.get_space_dynamics("1", page_limit=10, stop_bvids={"BVold"})
    # 翻到第二页遇到已知 BVold 即停止，不含 BVold 及其后的 BVolder
    assert [v["bvid"] for v in res] == ["BVnew1", "BVnew2", "BVnew3"]


def test_page_limit_respected(monkeypatch):
    c = BiliClient("SESSDATA=x; buvid3=a; buvid4=b")

    def fake_get(url, params=None, wbi=False):
        off = (params or {}).get("offset", "")
        return {"items": [_video(f"BV{off or 'first'}")], "has_more": True, "offset": off + "x"}

    monkeypatch.setattr(c, "_get", fake_get)
    res = c.get_space_dynamics("1", page_limit=3, stop_bvids=set())
    assert len(res) == 3  # has_more 一直为真，但受页数上限 3 约束
