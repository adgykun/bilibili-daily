# -*- coding: utf-8 -*-
"""test_parts_increment.py - 分P增量与近期判断纯函数测试（加固 4）。"""
from datetime import date
from main import pending_pages, is_recent


def test_pending_pages():
    assert pending_pages(0, 1) == [1]
    assert pending_pages(1, 3) == [2, 3]
    assert pending_pages(3, 3) == []
    assert pending_pages(2, 1) == []       # 总P数反而更少，无需补
    assert pending_pages(None, 2) == [1, 2]


def test_is_recent():
    today = date(2026, 12, 8)
    assert is_recent("2026-12-01", 30, today) is True
    assert is_recent("2026-01-01", 30, today) is False
    assert is_recent("", 30, today) is False
    assert is_recent("bad-date", 30, today) is False
