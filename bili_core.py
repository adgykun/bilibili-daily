# -*- coding: utf-8 -*-
"""bili_core.py - 多运行形态共享核心层

职责：
    1. 配置规范化与校验（CFG_KEYS）
    2. 用「干净子进程 + 环境变量」调用 main.py（每次全新状态，互不污染）
    3. 收集 stdout/stderr，解析运行摘要

被谁使用：
    - cli.py        命令行版
    - panel.py      Web 面板版
    - main.py       本身也可被直接执行

设计移植自 douyin-daily 的 douyin_core.py。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
MAIN_PY = BASE_DIR / "main.py"
BJ = timezone(timedelta(hours=8))

# 所有支持的配置项：CLI 参数名 -> 环境变量名
CFG_KEYS = {
    "cookie": "BILI_COOKIE",
    "refresh_token": "BILI_REFRESH_TOKEN",
    "cred_key": "CRED_KEY",
    "url": "BILI_URL",
    "webdav_url": "WEBDAV_URL",
    "webdav_user": "WEBDAV_USER",
    "webdav_pass": "WEBDAV_PASS",
    "feishu_webhook": "FEISHU_WEBHOOK",
    "max_per_run": "MAX_PER_RUN",
}

# 必填项（cookie / refresh_token / cred_key 支持从 WebDAV 状态文件引导，故不强制）
REQUIRED_KEYS = ("url", "webdav_url", "webdav_user", "webdav_pass")

DEFAULT_CFG = {
    "max_per_run": "30",
}


def normalize_cfg(cfg: dict) -> dict:
    """把任意 key（别名/大写/环境变量名）归一到标准名，并补默认值。"""
    out = dict(DEFAULT_CFG)
    for std, env in CFG_KEYS.items():
        for k in (std, env, env.lower(), std.upper()):
            if k in cfg and cfg[k] not in (None, ""):
                out[std] = str(cfg[k])
                break
    return out


def validate_cfg(cfg: dict) -> tuple[bool, str]:
    """配置校验，返回 (是否通过, 说明)。"""
    missing = [k for k in REQUIRED_KEYS if not cfg.get(k)]
    if missing:
        return False, "缺少必填项: " + ", ".join(missing)
    try:
        n = int(cfg.get("max_per_run", "30"))
        if n < 1:
            return False, "max_per_run 必须 >= 1"
    except (TypeError, ValueError):
        return False, "max_per_run 必须是数字"
    return True, "OK"


def load_env_file(path: str | Path) -> dict:
    """轻量解析 .env（不依赖 python-dotenv）。"""
    result = {}
    p = Path(path)
    if not p.exists():
        return result
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip().strip('"').strip("'")
        result[k.strip()] = v
    return result


def _build_env(cfg: dict) -> dict:
    """根据配置构造子进程环境变量。"""
    env = os.environ.copy()
    for std, env_name in CFG_KEYS.items():
        if std in cfg:
            env[env_name] = str(cfg[std])
    return env


def parse_summary(stdout: str) -> dict:
    """从 main.py 的 stdout 里提取运行摘要。"""
    summary = {"success": 0, "skipped": 0, "failed": 0}
    m = re.search(r"Run summary:\s*Success (\d+),\s*Skipped (\d+),\s*Failed (\d+)", stdout)
    if m:
        summary = {
            "success": int(m.group(1)),
            "skipped": int(m.group(2)),
            "failed": int(m.group(3)),
        }
    return summary


def run_backup(cfg: dict, timeout: int = 5400, log_file: str | Path | None = None,
               dry_run: bool = False) -> dict:
    """调用 main.py 执行一次备份。

    返回：
        {ok, exit_code, summary, stdout, stderr, elapsed, finished_at}
    """
    cfg = normalize_cfg(cfg)
    ok, msg = validate_cfg(cfg)
    if not ok:
        return {"ok": False, "exit_code": -1, "error": msg,
                "summary": parse_summary(""), "stdout": "", "stderr": msg,
                "elapsed": 0, "finished_at": datetime.now(BJ).isoformat()}

    env = _build_env(cfg)
    if dry_run:
        env["DRY_RUN"] = "1"

    t0 = time.time()
    stdout, stderr, code = "", "", -1
    try:
        proc = subprocess.run(
            [sys.executable, str(MAIN_PY)],
            cwd=str(BASE_DIR), env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
        stdout, stderr, code = proc.stdout, proc.stderr, proc.returncode
    except subprocess.TimeoutExpired as e:
        stderr = f"运行超时（{timeout}s）"
        stdout = (e.stdout or "") if isinstance(e.stdout, str) else ""
    except Exception as e:
        stderr = f"启动失败: {e}"

    elapsed = round(time.time() - t0, 1)
    result = {
        "ok": code == 0,
        "exit_code": code,
        "summary": parse_summary(stdout),
        "stdout": stdout,
        "stderr": stderr,
        "elapsed": elapsed,
        "finished_at": datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S"),
    }
    if log_file:
        lp = Path(log_file)
        lp.parent.mkdir(parents=True, exist_ok=True)
        with open(lp, "a", encoding="utf-8") as f:
            f.write(f"\n===== {result['finished_at']} exit={code} =====\n")
            f.write(stdout)
            if stderr:
                f.write("\n--- stderr ---\n" + stderr)
    return result


def short_result(res: dict) -> str:
    """给 CLI / 面板统一的可读结果。"""
    s = res.get("summary", {})
    flag = "[OK]" if res.get("ok") else "[FAIL]"
    return (f"{flag} 退出码={res.get('exit_code')} "
            f"新增={s.get('success', 0)} 跳过={s.get('skipped', 0)} "
            f"失败={s.get('failed', 0)} 耗时={res.get('elapsed')}s")
