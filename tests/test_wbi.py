# -*- coding: utf-8 -*-
"""test_wbi.py - WBI 签名 / CorrespondPath 的离线对拍测试。

用 bilibili-API-collect 官方文档给出的样例向量做断言，确保签名实现无偏差。
"""
from bili_api import get_mixin_key, sign_wbi, gen_correspond_path

IMG = "7cd084941338484aae1ad9425b84077c"
SUB = "4932caff0ff746eab6f01bf08b70ac45"


def test_get_mixin_key():
    assert get_mixin_key(IMG, SUB) == "ea1db124af3c7062474693fa704f4ff8"


def test_sign_wbi_official_sample():
    """官方样例：foo=114, bar=514, zab=1919810, wts=1702204169 的 w_rid 应完全一致。"""
    query = sign_wbi({"foo": "114", "bar": "514", "zab": "1919810"}, IMG, SUB, wts=1702204169)
    assert query == "bar=514&foo=114&wts=1702204169&zab=1919810&w_rid=8f6f2b5b3d485fe1886cec6a0be8c5d4"


def test_sign_wbi_chinese_and_space_encoding():
    """空格应编码为 %20、中文转义字母大写。"""
    query = sign_wbi({"foo": "one one four", "bar": "五一四", "baz": "1919810"}, IMG, SUB, wts=1702204169)
    assert "foo=one%20one%20four" in query
    assert "bar=%E4%BA%94%E4%B8%80%E5%9B%9B" in query


def test_correspond_path_hex_shape():
    """CorrespondPath 应为 1024 位 RSA 的 OAEP 密文（128 字节 → 256 个十六进制字符）。"""
    path = gen_correspond_path(1700000000000)
    assert len(path) == 256
    assert all(c in "0123456789abcdef" for c in path)
