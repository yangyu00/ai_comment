# -*- coding: utf-8 -*-
"""兼容入口：等价于项目根执行 ``python -m ai_comment``（常驻每日调度）。

新的统一入口见 ai_comment/cli.py；本文件仅保留旧部署命令的可用性。
"""

import sys
from pathlib import Path

# 兼容 shim：允许仍从 ai_comment/ 目录内执行 `python main.py`
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ai_comment.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
