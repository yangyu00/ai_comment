# -*- coding: utf-8 -*-
"""兼容入口：等价于 ``python -m ai_comment --once <日期> [--spec N]``。

新的统一入口见 ai_comment/cli.py；本文件仅保留旧补跑命令的可用性。
"""

import argparse
import sys
from pathlib import Path

# 兼容 shim：允许仍从 ai_comment/ 目录内执行 `python spec_run_once.py -t ...`
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ai_comment.cli import main  # noqa: E402


def _legacy_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--time", "-t", type=str, help="输入格式为 %Y-%m-%d")
    parser.add_argument("--spec", type=int, default=0, help="指定某一任务执行, 从1开始")
    args = parser.parse_args()
    argv = []
    if args.time:
        argv.extend(["--once", args.time])
    if args.spec:
        argv.extend(["--spec", str(args.spec)])
    return argv


if __name__ == "__main__":
    raise SystemExit(main(_legacy_args()))
