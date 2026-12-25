"""平台级公共默认：三条业务线一致的项只在此定义一次。

``config/settings.py`` 的三个 dataclass 直接引用本表作为字段默认值，
``_SETTINGS_DEFAULTS`` / ``_MODEL_DEFAULTS`` / ``_SFTP_DEFAULTS`` 仍由
``dataclasses.fields()`` 派生，但不再重复写任何默认值；业务线的
``SETTING_DEFAULTS`` 只写与本表不同的项（差异补丁），不整表复制。
"""

from __future__ import annotations

from typing import Mapping

PLATFORM_SETTING_DEFAULTS: Mapping = {
    # ---- Settings 字段 ----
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
    "retention_days": 30,
    "retention_dry_run": False,
    "max_empty_comment_ratio": 0.2,
    # ---- 可观测性与取消收尾 ----
    "status_heartbeat_seconds": 60,
    "status_stale_seconds": 300,
    "cancel_grace_seconds": 5,
    # ---- 子配置字段（SftpSettings / ModelSettings）----
    "sftp_port": 22,
    "model_temperature": 0.0,
    "model_timeout_seconds": 120.0,
    "model_max_retries": 3,
}
