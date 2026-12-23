"""集中配置：运行参数、路径工厂与外部连接信息。

- 所有凭据只从 ``AC_*`` 环境变量读取，源码不保留明文；
- 环境变量用声明表统一读取，默认值只写一次，避免多处漂移；
- 输入目录为 ``inbox/``，输出固定在 ``output/``；文件名契约由路径工厂统一生成；
- ``transport_config()`` 是流水线各任务唯一的运行时配置来源。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Mapping, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent

logger = logging.getLogger(__name__)

DEFAULT_TYPE_IDS = frozenset({"1", "2", "3"})


class ConfigurationError(RuntimeError):
    """必需配置缺失或非法。"""


@dataclass(frozen=True)
class SftpSettings:
    host: str = ""
    port: int = 22
    username: str = ""
    password: str = ""


@dataclass(frozen=True)
class ModelSettings:
    base_url: str = ""
    name: str = ""
    api_key: str = ""
    temperature: float = 0.0
    timeout_seconds: float = 120.0
    max_retries: int = 3


@dataclass(frozen=True)
class Settings:
    # 调度（原 scheduler_config）
    update_hour: int = 17
    update_minute: int = 55
    update_second: int = 0
    update_day_of_month: Optional[int] = None
    delay_second: int = 300

    # 业务（原 QA_config）
    type_ids: frozenset = DEFAULT_TYPE_IDS
    batch_size: int = 12

    # 文件命名契约（下游按位置解析，勿随意修改）
    input_prefix: str = "F09219"
    output_prefix_csv: str = "WA0285"
    file_main_suffix: str = "csv"
    local_input_dir: Path = PROJECT_ROOT / "inbox"
    local_output_dir: Path = PROJECT_ROOT / "output"
    remote_input_dir: str = "/ftpdata2/data_reverse/wangsi/app_file"
    remote_output_dir: str = "/bassgpfs2/data_reverse/wangsi"
    interval_seconds: int = 600
    retry_times: int = 120

    # 保留期清理
    retention_days: int = 30
    retention_dry_run: bool = False

    # MySQL 预留配置（主流程未使用，不参与必填校验）
    mysql_host: str = ""
    mysql_user: str = ""
    mysql_port: int = 3306
    mysql_password: str = ""
    mysql_db: str = ""
    mysql_charset: str = "utf8mb4"

    sftp: SftpSettings = field(default_factory=SftpSettings)
    model: ModelSettings = field(default_factory=ModelSettings)

    # ---- 路径与文件名工厂 ----
    @staticmethod
    def file_inner_time_str(trigger_time: datetime) -> str:
        """触发时间 → 文件名中的 14 位时间戳，如 2025-12-21 → 20251221000000。"""
        return f"{trigger_time.year}{trigger_time.month:02d}{trigger_time.day:02d}000000"

    def input_filename(self, trigger_time: datetime) -> str:
        return f"{self.input_prefix}{self.file_inner_time_str(trigger_time)}.{self.file_main_suffix}"

    def input_path(self, trigger_time: datetime) -> Path:
        return self.local_input_dir / self.input_filename(trigger_time)

    def remote_input_path(self, trigger_time: datetime) -> str:
        return f"{self.remote_input_dir.rstrip('/')}/{self.input_filename(trigger_time)}"

    def output_filename(self, trigger_time: datetime) -> str:
        return f"{self.output_prefix_csv}{self.file_inner_time_str(trigger_time)}.{self.file_main_suffix}"

    def output_path(self, trigger_time: datetime) -> Path:
        return self.local_output_dir / self.output_filename(trigger_time)

    def remote_output_path(self, trigger_time: datetime) -> str:
        return f"{self.remote_output_dir.rstrip('/')}/{self.output_filename(trigger_time)}"

    def ensure_directories(self) -> None:
        self.local_input_dir.mkdir(parents=True, exist_ok=True)
        self.local_output_dir.mkdir(parents=True, exist_ok=True)

    def transport_config(self, trigger_time: datetime) -> dict:
        """流水线任务的运行时配置；键名与遗留 ``config.py`` 字典完全一致。"""
        return {
            "trigger_time": trigger_time,
            "TYPE_IDS": sorted(self.type_ids),
            "BATCH_SIZE": self.batch_size,
            "INPUT_PREFIX": self.input_prefix,
            "OUTPUT_PREFIX_CSV": self.output_prefix_csv,
            "LOCAL_INPUT_DIR": str(self.local_input_dir),
            "LOCAL_OUTPUT_DIR": str(self.local_output_dir),
            "REMOTE_INPUT_DIR": self.remote_input_dir,
            "REMOTE_OUTPUT_DIR": self.remote_output_dir,
            "FILE_MAIN_SUFFIX": self.file_main_suffix,
            "INTERVAL_SECONDS": self.interval_seconds,
            "RETRY_TIMES": self.retry_times,
            "SFTP_HOSTNAME": self.sftp.host,
            "SFTP_PORT": self.sftp.port,
            "SFTP_USERNAME": self.sftp.username,
            "SFTP_PASSWORD": self.sftp.password,
            "BASE_URL": self.model.base_url,
            "MODEL_NAME": self.model.name,
            "MODEL_KEY": self.model.api_key,
            "MODEL_TEMPERATURE": self.model.temperature,
            "MODEL_TIMEOUT_SECONDS": self.model.timeout_seconds,
            "MODEL_MAX_RETRIES": self.model.max_retries,
        }

    def trigger_time(self, now: datetime) -> datetime:
        """当天调度时刻 + 延时秒数（与原有 main.py 计算方式一致）。"""
        return _trigger_time_of(now, self)

    # ---- 构造与校验 ----
    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "Settings":
        e = env if env is not None else os.environ
        values = {spec.attr: _read_env(e, spec) for spec in _SETTINGS_FIELDS}
        model_values = {spec.attr: _read_env(e, spec) for spec in _MODEL_FIELDS}
        sftp_values = {spec.attr: _read_env(e, spec) for spec in _SFTP_FIELDS}

        raw_types = e.get("AC_TYPE_IDS", "")
        values["type_ids"] = (
            frozenset(part.strip() for part in raw_types.split(",") if part.strip())
            if raw_types.strip()
            else DEFAULT_TYPE_IDS
        )
        values["local_input_dir"] = _resolve_dir(e, "AC_LOCAL_INPUT_DIR", PROJECT_ROOT / "inbox")
        values["local_output_dir"] = _resolve_dir(e, "AC_LOCAL_OUTPUT_DIR", PROJECT_ROOT / "output")

        raw_day = e.get("AC_UPDATE_DAY_OF_MONTH", "")
        values["update_day_of_month"] = int(raw_day) if raw_day.strip() else None

        values["sftp"] = SftpSettings(**sftp_values)
        values["model"] = ModelSettings(**model_values)
        return cls(**values)

    def validate(self, strict: bool = True) -> None:
        """strict=False 用于 --cleanup-only / --check；凭据缺失时不会静默启动。"""
        if strict:
            required = {
                "AC_SFTP_HOST": self.sftp.host,
                "AC_SFTP_USER": self.sftp.username,
                "AC_SFTP_PASSWORD": self.sftp.password,
                "AC_MODEL_BASE_URL": self.model.base_url,
                "AC_MODEL_NAME": self.model.name,
                "AC_MODEL_KEY": self.model.api_key,
            }
            missing = sorted(name for name, value in required.items() if not value)
            if missing:
                raise ConfigurationError("缺少必需环境变量：" + ", ".join(missing))
        if not 0 <= self.update_hour <= 23:
            raise ConfigurationError("AC_UPDATE_HOUR 必须在 0~23 之间")
        if not 0 <= self.update_minute <= 59 or not 0 <= self.update_second <= 59:
            raise ConfigurationError("AC_UPDATE_MINUTE / AC_UPDATE_SECOND 必须在 0~59 之间")
        if self.update_day_of_month is not None and not 1 <= self.update_day_of_month <= 31:
            raise ConfigurationError("AC_UPDATE_DAY_OF_MONTH 必须在 1~31 之间")
        if self.delay_second < 0:
            raise ConfigurationError("AC_DELAY_SECOND 不能为负")
        if self.batch_size < 1:
            raise ConfigurationError("AC_BATCH_SIZE 必须大于等于 1")
        if not self.type_ids:
            raise ConfigurationError("AC_TYPE_IDS 不能为空")
        if self.interval_seconds <= 0:
            raise ConfigurationError("AC_INTERVAL_SECONDS 必须大于 0")
        if self.retry_times < 0:
            raise ConfigurationError("AC_RETRY_TIMES 不能为负")
        if self.retention_days < 1:
            raise ConfigurationError("AC_RETENTION_DAYS 必须大于等于 1")
        if self.model.timeout_seconds <= 0:
            raise ConfigurationError("AC_MODEL_TIMEOUT_SECONDS 必须大于 0")
        if self.model.max_retries < 0:
            raise ConfigurationError("AC_MODEL_MAX_RETRIES 不能为负")
        if not 1 <= self.sftp.port <= 65535:
            raise ConfigurationError("AC_SFTP_PORT 必须在 1~65535 之间")


def _trigger_time_of(now: datetime, settings: "Settings") -> datetime:
    """当天调度时刻 + 延时秒数（与 main.py 原有计算方式一致）。"""
    return datetime(
        now.year, now.month, now.day,
        settings.update_hour, settings.update_minute, settings.update_second,
    ) + timedelta(seconds=settings.delay_second)


# ---- 环境变量声明表：一行一个键，类型与默认值集中在这里 ----
@dataclass(frozen=True)
class _EnvField:
    attr: str
    key: str
    default: object
    kind: str = "str"        # str | int | float | bool


_SETTINGS_FIELDS = (
    _EnvField("update_hour", "AC_UPDATE_HOUR", 17, "int"),
    _EnvField("update_minute", "AC_UPDATE_MINUTE", 55, "int"),
    _EnvField("update_second", "AC_UPDATE_SECOND", 0, "int"),
    _EnvField("delay_second", "AC_DELAY_SECOND", 300, "int"),
    _EnvField("batch_size", "AC_BATCH_SIZE", 12, "int"),
    _EnvField("input_prefix", "AC_INPUT_PREFIX", "F09219"),
    _EnvField("output_prefix_csv", "AC_OUTPUT_PREFIX_CSV", "WA0285"),
    _EnvField("file_main_suffix", "AC_FILE_MAIN_SUFFIX", "csv"),
    _EnvField("remote_input_dir", "AC_REMOTE_INPUT_DIR", "/ftpdata2/data_reverse/wangsi/app_file"),
    _EnvField("remote_output_dir", "AC_REMOTE_OUTPUT_DIR", "/bassgpfs2/data_reverse/wangsi"),
    _EnvField("interval_seconds", "AC_INTERVAL_SECONDS", 600, "int"),
    _EnvField("retry_times", "AC_RETRY_TIMES", 120, "int"),
    _EnvField("retention_days", "AC_RETENTION_DAYS", 30, "int"),
    _EnvField("retention_dry_run", "AC_RETENTION_DRY_RUN", False, "bool"),
    _EnvField("mysql_host", "AC_MYSQL_HOST", ""),
    _EnvField("mysql_user", "AC_MYSQL_USER", ""),
    _EnvField("mysql_port", "AC_MYSQL_PORT", 3306, "int"),
    _EnvField("mysql_password", "AC_MYSQL_PASSWORD", ""),
    _EnvField("mysql_db", "AC_MYSQL_DB", ""),
    _EnvField("mysql_charset", "AC_MYSQL_CHARSET", "utf8mb4"),
)

_MODEL_FIELDS = (
    _EnvField("base_url", "AC_MODEL_BASE_URL", ""),
    _EnvField("name", "AC_MODEL_NAME", ""),
    _EnvField("api_key", "AC_MODEL_KEY", ""),
    _EnvField("temperature", "AC_MODEL_TEMPERATURE", 0.0, "float"),
    _EnvField("timeout_seconds", "AC_MODEL_TIMEOUT_SECONDS", 120.0, "float"),
    _EnvField("max_retries", "AC_MODEL_MAX_RETRIES", 3, "int"),
)

_SFTP_FIELDS = (
    _EnvField("host", "AC_SFTP_HOST", ""),
    _EnvField("port", "AC_SFTP_PORT", 22, "int"),
    _EnvField("username", "AC_SFTP_USER", ""),
    _EnvField("password", "AC_SFTP_PASSWORD", ""),
)

_TRUE_VALUES = {"1", "true", "yes", "on"}


def _read_env(env: Mapping[str, str], spec: _EnvField) -> object:
    raw = env.get(spec.key)
    if raw is None or raw == "":
        return spec.default
    if spec.kind == "str":
        return raw
    if spec.kind == "int":
        return int(raw)
    if spec.kind == "float":
        return float(raw)
    if spec.kind == "bool":
        return raw.strip().lower() in _TRUE_VALUES
    raise ConfigurationError(f"未知的环境变量类型: {spec.kind}")


def _resolve_dir(env: Mapping[str, str], key: str, default: Path) -> Path:
    raw = env.get(key, "")
    if not raw.strip():
        return default
    path = Path(raw.strip())
    return path if path.is_absolute() else PROJECT_ROOT / path


# ---- 进程内单例：保证 config.py 兼容层与 cli 读到同一份配置 ----
_SETTINGS_CACHE: Optional[Settings] = None


def get_settings() -> Settings:
    global _SETTINGS_CACHE
    if _SETTINGS_CACHE is None:
        _SETTINGS_CACHE = Settings.from_env()
    return _SETTINGS_CACHE


def use_settings(settings: Settings) -> None:
    """测试注入（离线回归用）。"""
    global _SETTINGS_CACHE
    _SETTINGS_CACHE = settings


def reset_settings() -> None:
    global _SETTINGS_CACHE
    _SETTINGS_CACHE = None
