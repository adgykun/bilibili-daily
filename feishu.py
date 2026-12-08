# -*- coding: utf-8 -*-
"""feishu.py - 飞书机器人推送

移植 douyin-daily 的推送策略：
    - post 富文本消息，发送失败重试 2 次
    - P0 故障报警（含故障时间 / 类型 / 根因 / 排查指引）
    - "异常提醒同一自然日最多一次" 的记账由调用方（main.py 通过 history["_notify"]）控制
"""
from __future__ import annotations

import time
from datetime import datetime, timezone, timedelta

import requests

BJ = timezone(timedelta(hours=8))


class Feishu:
    """飞书自定义机器人客户端。"""

    def __init__(self, webhook: str):
        self.webhook = webhook or ""

    def push(self, title: str, content: str, retry: int = 2) -> bool:
        """发送一条 post 富文本消息。content 中可用 <br> 表示换行。

        返回是否发送成功。未配置 webhook 时直接返回 False。
        """
        if not self.webhook:
            return False
        # 统一把 HTML 轻标记转换为纯文本，再按行拆成飞书 post 的段落
        text = (content.replace("<br>", "\n").replace("<b>", "")
                .replace("</b>", "").replace("<i>", "").replace("</i>", ""))
        lines = [ln for ln in text.split("\n") if ln.strip()]
        payload = {
            "msg_type": "post",
            "content": {"post": {"zh_cn": {
                "title": title,
                "content": [[{"tag": "text", "text": ln}] for ln in lines],
            }}},
        }
        for _ in range(retry + 1):
            try:
                r = requests.post(self.webhook, json=payload, timeout=15)
                j = r.json()
                if r.status_code == 200 and j.get("code", j.get("StatusCode", -1)) == 0:
                    return True
            except Exception:
                pass
            time.sleep(3)
        return False

    def p0(self, msg: str, detail: str = "", err_type: str = "UNKNOWN") -> bool:
        """发送 P0 级故障报警，附带排查指引。"""
        now_str = datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")
        title = f"【B站备份告警】{msg}"
        content = (
            f"发生时间：{now_str}<br>"
            f"故障类型：{err_type}<br>"
            f"根因诊断：<br>{detail.replace(chr(10), '<br>')}<br><br>"
            f"排查与修复建议：<br>"
            f"  1. 进入仓库 Settings -> Secrets and variables -> Actions<br>"
            f"  2. 检查 BILI_COOKIE / BILI_REFRESH_TOKEN / CRED_KEY / WEBDAV_* 是否有效<br>"
            f"  3. 确认 B 站账号登录状态正常、未被风控<br>"
            f"  4. 重新手动触发 workflow 验证"
        )
        return self.push(title, content)
