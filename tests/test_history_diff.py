# -*- coding: utf-8 -*-
"""test_history_diff.py - history 增量去重与 URL 清洗逻辑测试。"""
from main import classify_videos, parse_up_mids, safe_name


def test_classify_videos_split():
    vids = [{"bvid": "BV1"}, {"bvid": "BV2"}, {"bvid": "BV3"}]
    backed = {"BV2"}
    new, skip = classify_videos(vids, backed)
    assert [v["bvid"] for v in new] == ["BV1", "BV3"]
    assert [v["bvid"] for v in skip] == ["BV2"]


def test_classify_all_new_then_idempotent():
    vids = [{"bvid": "BV1"}]
    new, skip = classify_videos(vids, set())
    assert len(new) == 1 and len(skip) == 0
    # 第二次运行：BV1 已备份，应全部跳过（幂等）
    new2, skip2 = classify_videos(vids, {"BV1"})
    assert len(new2) == 0 and len(skip2) == 1


def test_parse_up_mids_from_links_and_text():
    raw = "看看 https://space.bilibili.com/123456/dynamic 和 https://space.bilibili.com/789 ，谢谢"
    assert parse_up_mids(raw) == ["123456", "789"]


def test_parse_up_mids_pure_digits():
    assert parse_up_mids("123 456,789") == ["123", "456", "789"]


def test_safe_name_strips_illegal_chars():
    # 连续非法字符会被合并为一个下划线
    assert safe_name('a/b:c*d?"e<>f|g') == "a_b_c_d_e_f_g"
