# -*- coding: utf-8 -*-
"""test_failure_class.py - 失败分类与重试/放弃状态机测试（加固 5）。"""
from main import next_fail_state, should_retry
from downloader import classify_error


def test_next_fail_state():
    # 权限/付费类：直接 skipped，不重试、不通知
    assert next_fail_state("permission", 0) == ("skipped", 0, False)
    # 网络类：累加，前两次 failed，第三次 abandoned 并通知
    assert next_fail_state("network", 0) == ("failed", 1, False)
    assert next_fail_state("network", 1) == ("failed", 2, False)
    assert next_fail_state("network", 2) == ("abandoned", 3, True)
    # 其它：failed 累加
    assert next_fail_state("other", 0) == ("failed", 1, False)


def test_should_retry():
    assert should_retry({"status": "failed", "fail_kind": "network", "fail_count": 1}) is True
    assert should_retry({"status": "failed", "fail_kind": "network", "fail_count": 3}) is False
    assert should_retry({"status": "skipped", "fail_kind": "permission", "fail_count": 0}) is False
    assert should_retry({"status": "ok"}) is False


def test_classify_error():
    assert classify_error("触发风控 -352，请稍后再试") == "risk"
    assert classify_error("该视频为充电专属，请充电后观看") == "permission"
    assert classify_error("Connection timed out") == "network"
    assert classify_error("其他未知错误") == "other"
