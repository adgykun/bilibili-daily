# -*- coding: utf-8 -*-
"""test_invalid_status.py - 失效状态区分测试（加固 8）。

确定删除/失效才报警，审核中/仅自己可见只记录不报警。
"""
from bili_api import classify_view_error


def test_classify_view_error():
    # 确定删除 / 失效 → deleted（应报警）
    assert classify_view_error(-404) == "deleted"
    assert classify_view_error(-403) == "deleted"
    # 审核中 → auditing（不报警）
    assert classify_view_error(62004) == "auditing"
    # 仅自己可见 / 私密 → hidden（不报警）
    assert classify_view_error(62002) == "hidden"
    assert classify_view_error(62012) == "hidden"
    # 其它未知 → unknown（不报警，避免误报）
    assert classify_view_error(99999) == "unknown"
