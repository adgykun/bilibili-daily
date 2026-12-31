# -*- coding: utf-8 -*-
"""credentials.py - 凭据加密与云端持久化

要点（与抖音版最大差异）：
    - B 站 Web Cookie 可通过官方 refresh 流程续期，refresh_token 每次刷新都会轮换，
      新值必须立即持久化，否则下次无法刷新。
    - 凭据 JSON（含 SESSDATA / refresh_token 等）绝不明文进仓库、进日志：
      用 Fernet 对称加密后，上传到 WebDAV 的 bilibili/_state/credentials.enc。
    - 安全落盘（加固）：先写 credentials.enc.tmp，把已存在的正式文件复制一份为
      credentials.enc.bak，再用 MOVE 原子替换正式文件；任何一步失败即视为落盘失败。
    - 每轮优先从 WebDAV 读取最新凭据；仅首次无远端文件时，用 Secrets 引导并回写。
"""
from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timezone, timedelta

from cryptography.fernet import Fernet

BJ = timezone(timedelta(hours=8))
STATE_DIR = "bilibili/_state"
STATE_PATH = STATE_DIR + "/credentials.enc"


def _normalize_key(cred_key: str) -> bytes:
    """把用户提供的 CRED_KEY 规整为合法的 Fernet key。

    优先按原样使用（若本身是合法的 urlsafe base64 32 字节 key）；
    否则用 SHA256 派生一个稳定 key，保证任意口令都能用。
    """
    cred_key = (cred_key or "").strip()
    if cred_key:
        try:
            raw = base64.urlsafe_b64decode(cred_key.encode())
            if len(raw) == 32:
                return cred_key.encode()
        except Exception:
            pass
    digest = hashlib.sha256(cred_key.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def encrypt_creds(creds: dict, cred_key: str) -> bytes:
    """把凭据字典加密成密文字节。"""
    f = Fernet(_normalize_key(cred_key))
    return f.encrypt(json.dumps(creds, ensure_ascii=False).encode("utf-8"))


def decrypt_creds(token: bytes, cred_key: str) -> dict:
    """把密文字节解密回凭据字典。"""
    f = Fernet(_normalize_key(cred_key))
    return json.loads(f.decrypt(token).decode("utf-8"))


class CredStore:
    """凭据的云端加密存储器。"""

    def __init__(self, webdav, cred_key: str, state_path: str = STATE_PATH):
        self.webdav = webdav
        self.cred_key = cred_key
        self.state_path = state_path
        self.tmp_path = state_path + ".tmp"
        self.bak_path = state_path + ".bak"

    def load(self) -> dict | None:
        """从 WebDAV 读取并解密凭据；不存在或解密失败返回 None。"""
        data = self.webdav.get(self.state_path)
        if not data:
            return None
        try:
            return decrypt_creds(data, self.cred_key)
        except Exception:
            return None

    def save(self, creds: dict) -> bool:
        """安全落盘：写 .tmp → 备份上一份为 .bak → MOVE 覆盖正式文件。

        返回是否整体成功；任一步失败返回 False（调用方据此决定是否 confirm）。
        """
        creds = dict(creds)
        creds["updated_at"] = datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")
        self.webdav.makedirs(STATE_DIR)
        data = encrypt_creds(creds, self.cred_key)

        # 1. 写临时文件
        if not self.webdav.put(self.tmp_path, data):
            print("[cred] 写入临时文件失败：" + (self.webdav.last_error or "未知原因"), flush=True)
            return False
        # 2. 若已存在正式文件，先备份为 .bak（COPY 失败则 GET+PUT 兜底）
        if self.webdav.exists(self.state_path):
            if not self.webdav.copy(self.state_path, self.bak_path):
                print("[cred] 复制旧凭据为 .bak 失败（" + (self.webdav.last_error or "未知原因") + "），改用下载后重传", flush=True)
                old = self.webdav.get(self.state_path)
                if old is None:
                    print("[cred] 下载旧凭据失败：" + (self.webdav.last_error or "未知原因"), flush=True)
                    return False
                if not self.webdav.put(self.bak_path, old):
                    print("[cred] 重传旧凭据为 .bak 失败：" + (self.webdav.last_error or "未知原因"), flush=True)
                    return False
        # 3. MOVE 原子替换正式文件
        if self.webdav.move(self.tmp_path, self.state_path, overwrite=True):
            return True
        print("[cred] MOVE 替换正式文件失败：" + (self.webdav.last_error or "未知原因") + "，尝试删除旧文件后重试", flush=True)
        # 兜底一：部分 WebDAV 服务不支持覆盖已存在的目标（409），先删旧文件再 MOVE（.bak 已保留上一份）
        self.webdav.delete(self.state_path)
        if self.webdav.move(self.tmp_path, self.state_path, overwrite=True):
            return True
        print("[cred] 删除旧文件后 MOVE 仍失败：" + (self.webdav.last_error or "未知原因") + "，改用直接 PUT 覆盖", flush=True)
        # 兜底二：把 .tmp 内容读回后直接 PUT 到正式路径
        tmp_data = self.webdav.get(self.tmp_path)
        if tmp_data is not None and self.webdav.put(self.state_path, tmp_data):
            self.webdav.delete(self.tmp_path)
            return True
        print("[cred] 直接 PUT 覆盖也失败：" + (self.webdav.last_error or "未知原因"), flush=True)
        return False

    def bootstrap(self, cookie: str, refresh_token: str) -> dict:
        """首次引导：用 Secrets 提供的内容初始化并回写。"""
        creds = {"cookie": cookie, "refresh_token": refresh_token}
        self.save(creds)
        return creds
