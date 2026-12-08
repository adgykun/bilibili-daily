# -*- coding: utf-8 -*-
"""test_workflow.py - 校验 workflow 的并发/权限/cron(UTC)/ffmpeg 加固项。"""
from pathlib import Path

WF = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "bilibili-daily.yml"


def test_workflow_hardening():
    text = WF.read_text(encoding="utf-8")
    # 固定并发组 + 不取消进行中的任务
    assert "concurrency:" in text
    assert "group: bilibili-daily" in text
    assert "cancel-in-progress: false" in text
    # 写权限（用于回写 history.json）
    assert "permissions:" in text
    assert "contents: write" in text
    # cron 为 UTC，已换算为北京 06:17 / 10:23 / 18:37
    assert "cron: '17 22 * * *'" in text
    assert "cron: '23 2 * * *'" in text
    assert "cron: '37 10 * * *'" in text
    # ffmpeg 显式检查步骤
    assert "ffmpeg -version" in text
