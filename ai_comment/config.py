"""遗留字典配置层（惰性）：仅在显式访问字典时由当前 Settings 投影一次。

新代码一律使用 ``Settings`` / ``settings.transport_config()``；本模块仅为仍以
``from ai_comment.config import QA_config`` 引用的外部旧脚本保留兼容入口，
导入模块本身不再触发配置加载，也不再制造第二份进程内配置缓存。
"""

from __future__ import annotations

from ai_comment.settings import get_settings

_LEGACY_NAMES = frozenset({
    "scheduler_config", "QA_config", "file_config",
    "sftp_connect_config", "llm_config",
})


def _project_settings() -> dict:
    s = get_settings()
    return {
        "scheduler_config": {
            "UPDATE_HOUR": s.update_hour,
            "UPDATE_MINUTE": s.update_minute,
            "UPDATE_SECOND": s.update_second,
            "UPDATE_DAY_OF_MONTH": s.update_day_of_month,
            "DELAY_SECOND": s.delay_second,
        },
        "QA_config": {
            "TYPE_IDS": sorted(s.type_ids),
            "BATCH_SIZE": s.batch_size,
        },
        "file_config": {
            "INPUT_PREFIX": s.input_prefix,
            "OUTPUT_PREFIX_CSV": s.output_prefix_csv,
            "LOCAL_INPUT_DIR": str(s.local_input_dir),
            "LOCAL_OUTPUT_DIR": str(s.local_output_dir),
            "REMOTE_INPUT_DIR": s.remote_input_dir,
            "REMOTE_OUTPUT_DIR": s.remote_output_dir,
            "FILE_MAIN_SUFFIX": s.file_main_suffix,
            "INTERVAL_SECONDS": s.interval_seconds,
            "RETRY_TIMES": s.retry_times,
        },
        "sftp_connect_config": {
            "SFTP_HOSTNAME": s.sftp.host,
            "SFTP_USERNAME": s.sftp.username,
            "SFTP_PORT": s.sftp.port,
            "SFTP_PASSWORD": s.sftp.password,
        },
        "llm_config": {
            "BASE_URL": s.model.base_url,
            "MODEL_NAME": s.model.name,
            "MODEL_KEY": s.model.api_key,
        },
    }


def __getattr__(name: str):
    if name in _LEGACY_NAMES:
        return _project_settings()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = tuple(sorted(_LEGACY_NAMES))
