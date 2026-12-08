# -*- coding: utf-8 -*-
"""test_resource_guard.py - 资源护栏纯函数测试（加固 3）。"""
from main import budget_exceeded, is_first_run


def test_budget_exceeded():
    assert budget_exceeded(0, 100, 100) is False   # 恰好等于上限不算超
    assert budget_exceeded(50, 60, 100) is True     # 超了
    assert budget_exceeded(0, 0, 0) is False


def test_is_first_run():
    assert is_first_run({"_meta": {}, "_notify": {}, "_avatars": {}}) is True
    assert is_first_run({"BV1abc": {"status": "ok"}}) is False
