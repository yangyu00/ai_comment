"""遗留字典配置层：由 ai_comment.settings 投影而来，源码不再含明文凭据。

新代码请直接使用 ``Settings`` / ``settings.transport_config()``；
本模块仅为仍以 ``from config import ...`` 引用的旧脚本保留兼容。
"""

from __future__ import annotations

from ai_comment.settings import get_settings


def _project_settings():
    s = get_settings()

    scheduler_config = {
        "UPDATE_HOUR": s.update_hour,
        "UPDATE_MINUTE": s.update_minute,
        "UPDATE_SECOND": s.update_second,
        "UPDATE_DAY_OF_MONTH": s.update_day_of_month,
        "DELAY_SECOND": s.delay_second,
    }

    QA_config = {
        "TYPE_IDS": sorted(s.type_ids),
        "BATCH_SIZE": s.batch_size,
    }

    file_config = {
        "INPUT_PREFIX": s.input_prefix,
        "OUTPUT_PREFIX_CSV": s.output_prefix_csv,
        "LOCAL_INPUT_DIR": str(s.local_input_dir),
        "LOCAL_OUTPUT_DIR": str(s.local_output_dir),
        "REMOTE_INPUT_DIR": s.remote_input_dir,
        "REMOTE_OUTPUT_DIR": s.remote_output_dir,
        "FILE_MAIN_SUFFIX": s.file_main_suffix,
        "INTERVAL_SECONDS": s.interval_seconds,
        "RETRY_TIMES": s.retry_times,
    }

    sftp_connect_config = {
        "SFTP_HOSTNAME": s.sftp.host,
        "SFTP_USERNAME": s.sftp.username,
        "SFTP_PORT": s.sftp.port,
        "SFTP_PASSWORD": s.sftp.password,
    }

    mysql_config = {
        "MYSQL_HOST": s.mysql_host,
        "MYSQL_USER": s.mysql_user,
        "MYSQL_PORT": s.mysql_port,
        "MYSQL_PASSWORD": s.mysql_password,
        "MYSQL_DB": s.mysql_db,
        "MYSQL_CHARSET": s.mysql_charset,
    }

    llm_config = {
        "BASE_URL": s.model.base_url,
        "MODEL_NAME": s.model.name,
        "MODEL_KEY": s.model.api_key,
    }

    return (scheduler_config, QA_config, file_config,
            sftp_connect_config, mysql_config, llm_config)


(scheduler_config, QA_config, file_config,
 sftp_connect_config, mysql_config, llm_config) = _project_settings()
