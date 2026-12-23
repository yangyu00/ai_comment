"""入口：python -m ai_comment [--once DATE] [--spec N] [--cleanup-only] [--check]"""

from __future__ import annotations

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
