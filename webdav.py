# -*- coding: utf-8 -*-
"""webdav.py - WebDAV 网盘客户端

兼容坚果云 / Alist / 群晖等 WebDAV 服务，提供：
    - 自动逐级创建目录（MKCOL，已存在不报错）
    - 流式上传大文件（带指数退避重试）
    - 下载 / 存在性判断 / 删除
上传失败会把可读的错误原因记录到 last_error，便于飞书战报诊断。

设计移植自 douyin-daily 的 wd / wd_mkdir / wd_put / wd_put_file，抽成独立类。
"""
from __future__ import annotations

import time
from typing import Optional

import requests


class WebDAV:
    """一个极简的 WebDAV 客户端。"""

    def __init__(self, url: str, user: str, password: str, timeout: int = 600):
        self.base = (url or "").rstrip("/")
        self.auth = (user, password)
        self.timeout = timeout
        self.last_error = ""

    def _url(self, path: str) -> str:
        """拼接完整 URL。"""
        return f"{self.base}/{path.lstrip('/')}"

    def mkdir(self, path: str, retry: int = 2) -> bool:
        """创建单级目录。已存在（405）视为成功。"""
        for i in range(retry):
            try:
                r = requests.request("MKCOL", self._url(path), auth=self.auth, timeout=30)
                # 405 通常表示目录已存在
                if r.status_code in (200, 201, 204, 405):
                    return True
            except Exception as e:
                self.last_error = f"创建目录异常（{e}）"
            time.sleep(1 * (i + 1))
        # 兜底：用 PROPFIND 判断目录是否已经存在
        return self.exists(path)

    def makedirs(self, path: str) -> bool:
        """逐级创建多级目录，例如 a/b/c。"""
        parts = [p for p in path.strip("/").split("/") if p]
        cur = ""
        ok = True
        for p in parts:
            cur = f"{cur}/{p}" if cur else p
            ok = self.mkdir(cur) and ok
        return ok

    def exists(self, path: str) -> bool:
        """判断远端路径是否存在（文件或目录）。"""
        try:
            r = requests.request(
                "PROPFIND", self._url(path), auth=self.auth,
                headers={"Depth": "0"}, timeout=30,
            )
            return r.status_code in (200, 207)
        except Exception:
            return False

    def put(self, path: str, data: bytes, retry: int = 3) -> bool:
        """上传内存中的字节内容。"""
        return self._put_common(path, data=data, retry=retry)

    def put_file(self, remote_path: str, local_path: str, retry: int = 3) -> bool:
        """上传本地文件（流式读取，适合大视频）。"""
        return self._put_common(remote_path, local_path=local_path, retry=retry)

    def _put_common(self, path, data=None, local_path=None, retry: int = 3) -> bool:
        """上传实现的统一入口：要么传 data，要么传 local_path。"""
        self.last_error = "未知网盘写入错误"
        for i in range(retry):
            try:
                if local_path is not None:
                    with open(local_path, "rb") as f:
                        r = requests.put(
                            self._url(path), data=f, auth=self.auth,
                            headers={"Content-Type": "application/octet-stream"},
                            timeout=self.timeout,
                        )
                else:
                    r = requests.put(
                        self._url(path), data=data, auth=self.auth,
                        headers={"Content-Type": "application/octet-stream"},
                        timeout=self.timeout,
                    )
                if r.status_code in (200, 201, 204):
                    self.last_error = ""
                    return True
                self.last_error = self._explain(r.status_code)
            except requests.exceptions.Timeout:
                self.last_error = "网盘上传超时（网络波动或服务过慢）"
            except requests.exceptions.ConnectionError:
                self.last_error = "网盘连接失败（无法建立连接）"
            except Exception as e:
                self.last_error = f"网盘上传异常（{e}）"
            time.sleep(5 * (i + 1))
        return False

    @staticmethod
    def _explain(code: int) -> str:
        """把 HTTP 状态码翻译成可读的错误原因。"""
        return {
            401: "WebDAV 认证失败（账号或应用密码错误）",
            403: "WebDAV 拒绝访问（权限不足）",
            404: "WebDAV 目标文件夹不存在或路径错误",
            507: "WebDAV 网盘存储空间已满",
        }.get(code, f"WebDAV 响应 HTTP {code}")

    def get(self, path: str, retry: int = 3) -> Optional[bytes]:
        """下载远端文件内容；不存在时返回 None。"""
        self.last_error = ""
        for i in range(retry):
            try:
                r = requests.get(self._url(path), auth=self.auth, timeout=self.timeout)
                if r.status_code == 200:
                    return r.content
                if r.status_code == 404:
                    self.last_error = "文件不存在"
                    return None
                self.last_error = f"下载失败 HTTP {r.status_code}"
            except Exception as e:
                self.last_error = f"下载异常（{e}）"
            time.sleep(3 * (i + 1))
        return None

    def delete(self, path: str) -> bool:
        """删除远端文件（404 也视为成功）。"""
        try:
            r = requests.delete(self._url(path), auth=self.auth, timeout=60)
            return r.status_code in (200, 204, 404)
        except Exception:
            return False

    def move(self, src_path: str, dst_path: str, overwrite: bool = True, retry: int = 2) -> bool:
        """MOVE：服务端原子移动（用于 tmp → 正式文件的原子替换）。"""
        headers = {"Destination": self._url(dst_path),
                   "Overwrite": "T" if overwrite else "F"}
        for i in range(retry):
            try:
                r = requests.request("MOVE", self._url(src_path), auth=self.auth,
                                     headers=headers, timeout=120)
                if r.status_code in (200, 201, 204):
                    return True
                self.last_error = f"MOVE 失败 HTTP {r.status_code}"
            except Exception as e:
                self.last_error = f"MOVE 异常（{e}）"
            time.sleep(2 * (i + 1))
        return False

    def copy(self, src_path: str, dst_path: str, overwrite: bool = True, retry: int = 2) -> bool:
        """COPY：服务端复制（用于生成 .bak 备份）。"""
        headers = {"Destination": self._url(dst_path),
                   "Overwrite": "T" if overwrite else "F"}
        for i in range(retry):
            try:
                r = requests.request("COPY", self._url(src_path), auth=self.auth,
                                     headers=headers, timeout=120)
                if r.status_code in (200, 201, 204):
                    return True
                self.last_error = f"COPY 失败 HTTP {r.status_code}"
            except Exception as e:
                self.last_error = f"COPY 异常（{e}）"
            time.sleep(2 * (i + 1))
        return False
