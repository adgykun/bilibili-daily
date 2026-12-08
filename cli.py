#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cli.py - B 站投稿备份工具 命令行版

用法:
    python cli.py --config .env
    python cli.py --config .env --dry-run      # 只做配置/凭据/动态的只读检查，不下载不上传
    python cli.py --config .env --log run.log  # 追加运行日志
    python cli.py --config .env --json         # 以 JSON 输出结果

优先级：命令行参数 > 配置文件 > 环境变量。
"""
from __future__ import annotations

import argparse
import json
import sys

from bili_core import (
    CFG_KEYS, load_env_file, normalize_cfg, validate_cfg,
    run_backup, short_result,
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="B 站 UP 主投稿定时云端备份工具 - 命令行版",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--config", "-c", default=".env", help="配置文件路径（默认 .env）")
    for arg in CFG_KEYS:
        p.add_argument("--" + arg.replace("_", "-"), dest=arg, default=None,
                       help=f"覆盖配置中的 {arg}")
    p.add_argument("--dry-run", action="store_true", help="只做只读检查，不下载不上传")
    p.add_argument("--log", default=None, help="把运行日志追加到指定文件")
    p.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    return p


def main() -> int:
    args = build_parser().parse_args()

    cfg = load_env_file(args.config)
    for k in CFG_KEYS:
        v = getattr(args, k, None)
        if v is not None:
            cfg[k] = v

    cfg = normalize_cfg(cfg)
    ok, msg = validate_cfg(cfg)
    if not ok:
        print(f"[配置错误] {msg}", file=sys.stderr)
        return 2

    if args.dry_run:
        print("[dry-run] 配置校验通过，开始只读检查（不下载/不上传/不推送）...", flush=True)
        res = run_backup(cfg, log_file=args.log, dry_run=True)
        if args.json:
            out = {k: v for k, v in res.items() if k not in ("stdout", "stderr")}
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(res.get("stdout", ""))
            if not res.get("ok"):
                print("--- stderr ---", file=sys.stderr)
                print(res.get("stderr", ""), file=sys.stderr)
        return 0 if res.get("ok") else 1

    print("[启动] B 站投稿备份任务，请耐心等待...", flush=True)
    res = run_backup(cfg, log_file=args.log)

    if args.json:
        out = {k: v for k, v in res.items() if k not in ("stdout", "stderr")}
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(short_result(res))
        if not res.get("ok"):
            print("--- stderr ---", file=sys.stderr)
            print(res.get("stderr", ""), file=sys.stderr)

    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
