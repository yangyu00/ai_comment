"""平台级公共默认：三条业务线一致的项只在此定义一次。

从 ``profiles`` 包迁入 ``config`` 包，使 ``config`` 不再反向依赖 ``profiles``：
``config/settings.py`` 读本模块，``profiles`` 通过 re-export 保持旧导入路径可用。
业务线的 ``SETTING_DEFAULTS`` 只写与本表不同的项（差异补丁），不再整表复制。
"""

from __future__ import annotations

from typing import Mapping

PLATFORM_SETTING_DEFAULTS: Mapping = {
    "update_second": 0,
    "update_day_of_month": None,
    "delay_second": 300,
    "batch_size": 12,
    "file_main_suffix": "csv",
    "input_suffix": "",
    "output_suffix": "",
    "interval_seconds": 600,
    "retry_times": 120,
    "upload_retry_times": 3,
    "upload_interval_seconds": 60,
    "model_concurrency": 12,
    "catch_up_on_start": True,
}
