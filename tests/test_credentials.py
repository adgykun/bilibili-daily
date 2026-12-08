# -*- coding: utf-8 -*-
"""test_credentials.py - Fernet 加密状态文件的安全落盘(临时文件+MOVE+bak)与往返测试。"""
from credentials import encrypt_creds, decrypt_creds, CredStore


class FakeWebDAV:
    """用内存字典模拟 WebDAV，覆盖 CredStore 需要的全部方法。"""

    def __init__(self):
        self.store = {}

    def makedirs(self, path):
        return True

    def put(self, path, data, retry: int = 3):
        self.store[path] = data
        return True

    def get(self, path, retry: int = 3):
        return self.store.get(path)

    def exists(self, path):
        return path in self.store

    def copy(self, src, dst, overwrite: bool = True, retry: int = 2):
        if src in self.store:
            self.store[dst] = self.store[src]
            return True
        return False

    def move(self, src, dst, overwrite: bool = True, retry: int = 2):
        if src in self.store:
            self.store[dst] = self.store.pop(src)
            return True
        return False


def test_encrypt_decrypt_roundtrip():
    creds = {"cookie": "SESSDATA=abc; bili_jct=def", "refresh_token": "rt-original"}
    key = "my-simple-passphrase"
    token = encrypt_creds(creds, key)
    assert isinstance(token, bytes) and token != b""
    assert decrypt_creds(token, key) == creds


def test_save_uses_atomic_landing_and_rotation():
    wd = FakeWebDAV()
    cs = CredStore(wd, "secret-key")

    # 首次保存：无正式文件，直接 MOVE tmp → 正式
    assert cs.save({"cookie": "c1", "refresh_token": "t1"}) is True
    assert cs.load()["cookie"] == "c1"

    # 第二次保存：应先把上一份备份为 .bak，再覆盖正式
    assert cs.save({"cookie": "c2", "refresh_token": "t2"}) is True
    assert cs.load()["cookie"] == "c2" and cs.load()["refresh_token"] == "t2"
    assert cs.bak_path in wd.store  # 保留了上一份
    old = decrypt_creds(wd.store[cs.bak_path], "secret-key")
    assert old["cookie"] == "c1"
    # tmp 已被 MOVE 消费，不应残留
    assert cs.tmp_path not in wd.store


def test_wrong_key_cannot_decrypt():
    wd = FakeWebDAV()
    CredStore(wd, "key-A").save({"cookie": "c", "refresh_token": "t"})
    assert CredStore(wd, "key-B").load() is None


def test_save_returns_false_when_put_fails():
    class BadWD(FakeWebDAV):
        def put(self, path, data, retry: int = 3):
            return False

    cs = CredStore(BadWD(), "k")
    assert cs.save({"cookie": "c", "refresh_token": "t"}) is False
