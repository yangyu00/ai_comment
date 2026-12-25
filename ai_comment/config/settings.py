"""集中配置：平台默认值、路径工厂与任务配置投影。

- ``Settings`` 及其两个子配置的字段默认值直接引用 ``config/defaults.py`` 的
  ``PLATFORM_SETTING_DEFAULTS``（唯一事实源，不含任何业务线专属值）；
  命名、调度、轮询、身份标识等业务差异由 ``profiles/<name>/`` 的 ``SETTING_DEFAULTS`` 差异补丁
  给出，``from_env()`` 逐层合并。
- **业务线契约键不可被环境变量覆盖**：三条业务线共用同一份 env，若允许同名
  覆盖命名/调度类键，一个值会同时作用于三个实例、抹平差异补丁（前缀/后缀/调度串线）。
  契约键 = ``_PROFILE_RESERVED_FIELDS`` ∪ 各业务线差异补丁声明的键，env 中出现即报配置错；
  只有平台级键（凭据、并发、保留期、可观测性、两个本地目录等）接受同名覆盖。
- ``_SETTINGS_FIELDS`` / ``_MODEL_FIELDS`` / ``_SFTP_FIELDS`` 只声明键名与类型，
  默认值由 ``dataclasses.fields()`` 派生。
- 项目根 = 模块导入时的启动工作目录（容器 ``-w /app``，裸机在项目根运行），
  源码挂载与安装到 site-packages 行为一致。求值早于 ``apply_env_file()``，
  故 ``AC_PROJECT_ROOT`` 只能来自进程环境变量，不能写在 ``.env`` 里。
- ``transport_config()`` 是流水线任务唯一的运行时配置来源，含已解析好的四个路径。
"""

from __future__ import annotations

import dataclasses
import logging
import os
from dataclasses import MISSING, dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Mapping, Optional

from .defaults import PLATFORM_SETTING_DEFAULTS
from ai_comment.profiles import DEFAULT_PROFILE, PROFILE_NAMES, get_profile

def _resolve_project_root() -> Path:
    """项目根唯一解析点：显式 AC_PROJECT_ROOT 优先，否则回落到启动时工作目录。

    本函数在模块导入时求值，早于 ``apply_env_file()``，因此只认进程环境变量；
    写在 ``.env`` 里的同名键不会生效（文档口径已同步限定）。

    容器挂卷模式（``-v <项目根>:/app -w /app``）不需要设置；安装到 site-packages
    后从别处启动、或工作目录与项目根不一致时，必须显式指定，避免产物静默落到别处。
    """
    raw = (os.environ.get("AC_PROJECT_ROOT") or "").strip()
    return Path(raw).expanduser().resolve() if raw else Path.cwd()


PROJECT_ROOT = _resolve_project_root()

logger = logging.getLogger(__name__)


class ConfigurationError(RuntimeError):
    """必需配置缺失或非法。"""


@dataclass(frozen=True)
class SftpSettings:
    host: str = ""
    port: int = PLATFORM_SETTING_DEFAULTS["sftp_port"]
    username: str = ""
    password: str = ""


@dataclass(frozen=True)
class ModelSettings:
    base_url: str = ""
    name: str = ""
    api_key: str = ""
    temperature: float = PLATFORM_SETTING_DEFAULTS["model_temperature"]
    timeout_seconds: float = PLATFORM_SETTING_DEFAULTS["model_timeout_seconds"]
    max_retries: int = PLATFORM_SETTING_DEFAULTS["model_max_retries"]


@dataclass(frozen=True)
class Settings:
    # 业务线：frontline（默认）| suixiao | zhixiao；业务差异由 profile 预设给出
    profile: str = DEFAULT_PROFILE
    input_suffix: str = PLATFORM_SETTING_DEFAULTS["input_suffix"]      # 空 = 回落 file_main_suffix
    output_suffix: str = PLATFORM_SETTING_DEFAULTS["output_suffix"]     # 空 = 回落 file_main_suffix

    # 裸值只是平台中性兜底；from_env() 合并「平台公共默认 → 业务差异补丁 → 平台级覆盖」
    # 后，契约键必被前两层定值，裸值不会进入生产实例（Settings() 仍可构造裸实例）
    update_hour: int = 0
    update_minute: int = 0
    update_second: int = PLATFORM_SETTING_DEFAULTS["update_second"]
    update_day_of_month: Optional[int] = PLATFORM_SETTING_DEFAULTS["update_day_of_month"]
    delay_second: int = PLATFORM_SETTING_DEFAULTS["delay_second"]

    type_ids: frozenset = frozenset()
    batch_size: int = PLATFORM_SETTING_DEFAULTS["batch_size"]

    # 文件命名契约（下游按位置解析，勿随意修改）
    input_prefix: str = ""
    output_prefix_csv: str = ""
    file_main_suffix: str = PLATFORM_SETTING_DEFAULTS["file_main_suffix"]
    local_input_dir: Path = PROJECT_ROOT / "inbox"
    local_output_dir: Path = PROJECT_ROOT / "output"
    remote_input_dir: str = ""
    remote_output_dir: str = ""
    interval_seconds: int = PLATFORM_SETTING_DEFAULTS["interval_seconds"]
    retry_times: int = PLATFORM_SETTING_DEFAULTS["retry_times"]

    # 回传侧独立的重试预算（与取数预算解耦，避免一次网络抖动就人工介入）
    upload_retry_times: int = PLATFORM_SETTING_DEFAULTS["upload_retry_times"]
    upload_interval_seconds: int = PLATFORM_SETTING_DEFAULTS["upload_interval_seconds"]

    # 模型侧并发上限：与分块行数解耦，避免调大 batch_size 压垮模型服务
    model_concurrency: int = PLATFORM_SETTING_DEFAULTS["model_concurrency"]

    # 月度业务线启动时检测「本窗口已过触发时刻但产物缺失」并立即补跑一次
    catch_up_on_start: bool = PLATFORM_SETTING_DEFAULTS["catch_up_on_start"]

    # 保留期清理
    retention_days: int = PLATFORM_SETTING_DEFAULTS["retention_days"]
    retention_dry_run: bool = PLATFORM_SETTING_DEFAULTS["retention_dry_run"]

    # 模型侧故障保护：空评语占比超过该比例即判批次失败（0~1）
    max_empty_comment_ratio: float = PLATFORM_SETTING_DEFAULTS["max_empty_comment_ratio"]

    # 批次状态心跳 / 健康检查陈旧阈值 / 取消后释放锁前的收尾窗口
    status_heartbeat_seconds: int = PLATFORM_SETTING_DEFAULTS["status_heartbeat_seconds"]
    status_stale_seconds: int = PLATFORM_SETTING_DEFAULTS["status_stale_seconds"]
    cancel_grace_seconds: int = PLATFORM_SETTING_DEFAULTS["cancel_grace_seconds"]

    sftp: SftpSettings = field(default_factory=SftpSettings)
    model: ModelSettings = field(default_factory=ModelSettings)

    # ---- 路径与文件名工厂 ----
    def profile_obj(self):
        """当前业务线的静态描述（不含 IO，由 config 层下发给任务侧）。"""
        return get_profile(self.profile)

    def effective_suffix(self, kind: str) -> str:
        """输入 / 输出实际后缀；未单独配置时回落到 AC_FILE_MAIN_SUFFIX。"""
        own = self.input_suffix if kind == "input" else self.output_suffix
        return own or self.file_main_suffix

    def inner_time_str(self, trigger_time: datetime) -> str:
        """按当前业务线契约生成文件名内的 14 位时间戳。"""
        return self.profile_obj().file_inner_time_str(trigger_time)

    def input_filename(self, trigger_time: datetime) -> str:
        return f"{self.input_prefix}{self.inner_time_str(trigger_time)}.{self.effective_suffix('input')}"

    def input_path(self, trigger_time: datetime) -> Path:
        return self.local_input_dir / self.input_filename(trigger_time)

    def remote_input_path(self, trigger_time: datetime) -> str:
        return f"{self.remote_input_dir.rstrip('/')}/{self.input_filename(trigger_time)}"

    def output_filename(self, trigger_time: datetime) -> str:
        return f"{self.output_prefix_csv}{self.inner_time_str(trigger_time)}.{self.effective_suffix('output')}"

    def output_path(self, trigger_time: datetime) -> Path:
        return self.local_output_dir / self.output_filename(trigger_time)

    def remote_output_path(self, trigger_time: datetime) -> str:
        return f"{self.remote_output_dir.rstrip('/')}/{self.output_filename(trigger_time)}"

    def lock_path(self) -> Path:
        """本业务线批次的跨进程互斥锁文件（位于已忽略的 output/ 下）。

        按业务线分锁：三条业务线同时常驻时互不阻塞，同一业务线跨进程/跨容器仍互斥。
        """
        return self.local_output_dir / f".batch.{self.profile}.lock"

    def ensure_directories(self) -> None:
        self.local_input_dir.mkdir(parents=True, exist_ok=True)
        self.local_output_dir.mkdir(parents=True, exist_ok=True)

    def transport_config(self, trigger_time: datetime) -> dict:
        """流水线任务的唯一运行时配置来源：仅含任务侧实际读取的键。"""
        profile = self.profile_obj()
        return {
            "trigger_time": trigger_time,
            "PROFILE": self.profile,
            "PROMPT_REGISTRY": profile.prompt_registry,
            "PROMPT_KEY": profile.prompt_key,
            "TYPE_IDS": sorted(self.type_ids),
            "BATCH_SIZE": self.batch_size,
            "INTERVAL_SECONDS": self.interval_seconds,
            "RETRY_TIMES": self.retry_times,
            "UPLOAD_RETRY_TIMES": self.upload_retry_times,
            "UPLOAD_INTERVAL_SECONDS": self.upload_interval_seconds,
            "MODEL_CONCURRENCY": self.model_concurrency,
            "EXPECTED_INPUT_COLUMNS": profile.input_column_count,
            "INPUT_PATH": str(self.input_path(trigger_time)),
            "OUTPUT_PATH": str(self.output_path(trigger_time)),
            "REMOTE_INPUT_PATH": self.remote_input_path(trigger_time),
            "REMOTE_OUTPUT_PATH": self.remote_output_path(trigger_time),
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
            "MAX_EMPTY_COMMENT_RATIO": self.max_empty_comment_ratio,
        }

    def trigger_time(self, now: datetime) -> datetime:
        """当天调度时刻 + 延时秒数。"""
        return datetime(
            now.year, now.month, now.day,
            self.update_hour, self.update_minute, self.update_second,
        ) + timedelta(seconds=self.delay_second)

    def schedule_cycle_seconds(self) -> int:
        """两次唤起之间的保守间隔，供常驻批次的超期兜底使用。

        每天调度取 24h；按月调度取最短月 28 天，避免按「日」兜底把
        本可轮询数天的月度批次在 24 小时后强行掐断。
        """
        return 24 * 3600 * (28 if self.update_day_of_month is not None else 1)

    # ---- 构造与校验 ----
    @classmethod
    def default(cls) -> "Settings":
        """与生产同一条构造路径的默认实例（供测试与自检使用）。"""
        return cls.from_env({})

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None,
                 profile: Optional[str] = None) -> "Settings":
        """构造单条业务线的配置实例。

        合并顺序：平台公共默认（dataclass 字段默认值引用 defaults.py）→ 业务线差异补丁
        → 平台级同名环境变量覆盖。业务线契约键（命名/调度/轮询/目录差异等）由差异补丁或
        平台公共默认定死，``reject_contract_overrides()`` 会拒绝 env 中的同名键，避免
        三条业务线共用一份 env 时互相串线。``profile`` 由平台常驻调度显式注入，
        ``AC_PROFILE`` 仍可用于单实例构造（``--check`` / ``--once`` 定位与离线测试）。
        凭据等平台级配置始终来自同一份 env，子配置字段也走同一套合并口径。
        """
        e = env if env is not None else os.environ
        reject_contract_overrides(e)
        profile_name = ((profile or "").strip()
                        or (e.get("AC_PROFILE", "") or "").strip()
                        or _SETTINGS_DEFAULTS["profile"])
        try:
            profile_obj = get_profile(profile_name)
        except ValueError as exc:
            raise ConfigurationError(str(exc)) from exc
        defaults = {**_SETTINGS_DEFAULTS, **PLATFORM_SETTING_DEFAULTS,
                    **profile_obj.setting_defaults}
        contract = contract_fields()

        def resolve(spec, fallback, prefix=""):
            # 子配置在平台公共默认里带 model_ / sftp_ 前缀（如 model_temperature），
            # dataclass 字段名则是 temperature；按前缀取合并后的值，差异补丁才能生效。
            value = defaults.get(f"{prefix}{spec.attr}", fallback) if prefix else defaults[spec.attr]
            # 契约键只认合并后的差异补丁；其余按平台级键读取
            return value if spec.attr in contract else _read_env(e, spec, value)

        # profile 由下面的 profile_name 统一解析（含 AC_PROFILE 兜底）。
        values = {spec.attr: resolve(spec, defaults[spec.attr])
                  for spec in _SETTINGS_FIELDS if spec.attr != "profile"}
        model_values = {
            spec.attr: resolve(spec, _MODEL_DEFAULTS[spec.attr], prefix="model_")
            for spec in _MODEL_FIELDS
        }
        sftp_values = {
            spec.attr: resolve(spec, _SFTP_DEFAULTS[spec.attr], prefix="sftp_")
            for spec in _SFTP_FIELDS
        }
        values["profile"] = profile_name

        # 以下四项不走 _EnvSpec 声明表；契约键取合并值，两个本地目录属平台级键
        values["type_ids"] = defaults["type_ids"]
        values["local_input_dir"] = _resolve_dir(
            e, "AC_LOCAL_INPUT_DIR", defaults["local_input_dir"])
        values["local_output_dir"] = _resolve_dir(
            e, "AC_LOCAL_OUTPUT_DIR", defaults["local_output_dir"])
        values["update_day_of_month"] = defaults["update_day_of_month"]

        values["sftp"] = SftpSettings(**sftp_values)
        values["model"] = ModelSettings(**model_values)
        return cls(**values)

    def validate(self, strict: bool = True) -> None:
        """strict=False 用于 --cleanup-only / --check；凭据缺失时不会静默启动。"""
        if self.profile not in PROFILE_NAMES:
            raise ConfigurationError(
                f"未知业务线 AC_PROFILE={self.profile!r}，可选：{', '.join(PROFILE_NAMES)}")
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
            raise ConfigurationError(
                "业务线契约 AC_TYPE_IDS 不能为空（请在 profiles/<业务线>/__init__.py "
                "的 SETTING_DEFAULTS 中修正，不接受同名环境变量覆盖）")
        if self.interval_seconds <= 0:
            raise ConfigurationError("AC_INTERVAL_SECONDS 必须大于 0")
        if self.retry_times < 0:
            raise ConfigurationError("AC_RETRY_TIMES 不能为负")
        if self.upload_retry_times < 1:
            raise ConfigurationError("AC_UPLOAD_RETRY_TIMES 必须大于等于 1")
        if self.upload_interval_seconds <= 0:
            raise ConfigurationError("AC_UPLOAD_INTERVAL_SECONDS 必须大于 0")
        if self.model_concurrency < 1:
            raise ConfigurationError("AC_MODEL_CONCURRENCY 必须大于等于 1")
        if self.retention_days < 1:
            raise ConfigurationError("AC_RETENTION_DAYS 必须大于等于 1")
        if self.model.timeout_seconds <= 0:
            raise ConfigurationError("AC_MODEL_TIMEOUT_SECONDS 必须大于 0")
        if self.model.max_retries < 0:
            raise ConfigurationError("AC_MODEL_MAX_RETRIES 不能为负")
        if not 1 <= self.sftp.port <= 65535:
            raise ConfigurationError("AC_SFTP_PORT 必须在 1~65535 之间")
        if not self.input_prefix or not self.output_prefix_csv:
            raise ConfigurationError("AC_INPUT_PREFIX / AC_OUTPUT_PREFIX_CSV 不能为空")
        if not self.effective_suffix("input") or not self.effective_suffix("output"):
            raise ConfigurationError(
                "AC_FILE_MAIN_SUFFIX / AC_INPUT_SUFFIX / AC_OUTPUT_SUFFIX 解析后不能为空")
        if not 0 <= self.max_empty_comment_ratio <= 1:
            raise ConfigurationError("AC_MAX_EMPTY_COMMENT_RATIO 必须在 0~1 之间")
        if self.status_heartbeat_seconds <= 0:
            raise ConfigurationError("AC_STATUS_HEARTBEAT_SECONDS 必须大于 0")
        if self.status_stale_seconds <= self.status_heartbeat_seconds:
            raise ConfigurationError(
                "AC_STATUS_STALE_SECONDS 必须大于 AC_STATUS_HEARTBEAT_SECONDS")
        if self.cancel_grace_seconds < 0:
            raise ConfigurationError("AC_CANCEL_GRACE_SECONDS 不能为负")


# ---- 环境变量声明表：只声明键名与类型，默认值从 dataclass 派生 ----
@dataclass(frozen=True)
class _EnvSpec:
    attr: str
    key: str
    kind: str = "str"        # str | int | float | bool


_SETTINGS_FIELDS = (
    _EnvSpec("profile", "AC_PROFILE"),
    _EnvSpec("input_suffix", "AC_INPUT_SUFFIX"),
    _EnvSpec("output_suffix", "AC_OUTPUT_SUFFIX"),
    _EnvSpec("update_hour", "AC_UPDATE_HOUR", "int"),
    _EnvSpec("update_minute", "AC_UPDATE_MINUTE", "int"),
    _EnvSpec("update_second", "AC_UPDATE_SECOND", "int"),
    _EnvSpec("delay_second", "AC_DELAY_SECOND", "int"),
    _EnvSpec("batch_size", "AC_BATCH_SIZE", "int"),
    _EnvSpec("input_prefix", "AC_INPUT_PREFIX"),
    _EnvSpec("output_prefix_csv", "AC_OUTPUT_PREFIX_CSV"),
    _EnvSpec("file_main_suffix", "AC_FILE_MAIN_SUFFIX"),
    _EnvSpec("remote_input_dir", "AC_REMOTE_INPUT_DIR"),
    _EnvSpec("remote_output_dir", "AC_REMOTE_OUTPUT_DIR"),
    _EnvSpec("interval_seconds", "AC_INTERVAL_SECONDS", "int"),
    _EnvSpec("retry_times", "AC_RETRY_TIMES", "int"),
    _EnvSpec("upload_retry_times", "AC_UPLOAD_RETRY_TIMES", "int"),
    _EnvSpec("upload_interval_seconds", "AC_UPLOAD_INTERVAL_SECONDS", "int"),
    _EnvSpec("model_concurrency", "AC_MODEL_CONCURRENCY", "int"),
    _EnvSpec("catch_up_on_start", "AC_CATCH_UP_ON_START", "bool"),
    _EnvSpec("retention_days", "AC_RETENTION_DAYS", "int"),
    _EnvSpec("retention_dry_run", "AC_RETENTION_DRY_RUN", "bool"),
    _EnvSpec("max_empty_comment_ratio", "AC_MAX_EMPTY_COMMENT_RATIO", "float"),
    _EnvSpec("status_heartbeat_seconds", "AC_STATUS_HEARTBEAT_SECONDS", "int"),
    _EnvSpec("status_stale_seconds", "AC_STATUS_STALE_SECONDS", "int"),
    _EnvSpec("cancel_grace_seconds", "AC_CANCEL_GRACE_SECONDS", "int"),
)

_MODEL_FIELDS = (
    _EnvSpec("base_url", "AC_MODEL_BASE_URL"),
    _EnvSpec("name", "AC_MODEL_NAME"),
    _EnvSpec("api_key", "AC_MODEL_KEY"),
    _EnvSpec("temperature", "AC_MODEL_TEMPERATURE", "float"),
    _EnvSpec("timeout_seconds", "AC_MODEL_TIMEOUT_SECONDS", "float"),
    _EnvSpec("max_retries", "AC_MODEL_MAX_RETRIES", "int"),
)

_SFTP_FIELDS = (
    _EnvSpec("host", "AC_SFTP_HOST"),
    _EnvSpec("port", "AC_SFTP_PORT", "int"),
    _EnvSpec("username", "AC_SFTP_USER"),
    _EnvSpec("password", "AC_SFTP_PASSWORD"),
)


# ---- 业务线契约键：不允许被同名环境变量覆盖 ----
# 三条业务线共用一份 env。允许覆盖命名/调度类键时，一个值会同时作用于三个
# Settings 实例，抹平 profile 差异补丁（前缀/后缀/调度/轮询串线）。契约键 =
# 显式列出的命名/调度/轮询/目录契约键 ∪ 各业务线差异补丁实际声明的键，
# 新增业务线或新增差异项自动纳入，无需再维护第二张白名单。
_PROFILE_RESERVED_FIELDS = frozenset({
    "update_hour", "update_minute", "update_second", "update_day_of_month",
    "delay_second", "input_prefix", "output_prefix_csv", "file_main_suffix",
    "input_suffix", "output_suffix", "type_ids", "remote_input_dir",
    "remote_output_dir", "interval_seconds", "retry_times",
})

# 不走 _EnvSpec 声明表、由 from_env 特殊解析的键，补进「属性 → 键名」映射
_EXTRA_ENV_KEYS = {
    "type_ids": "AC_TYPE_IDS",
    "update_day_of_month": "AC_UPDATE_DAY_OF_MONTH",
}

# 「字段/补丁名 → 环境变量键名」，同时含 Settings 字段名与子配置在平台表里的
# 前缀名（如 sftp_port / model_temperature），差异补丁新增项自动纳入拒绝校验
_KEY_BY_ATTR = {spec.attr: spec.key for spec in _SETTINGS_FIELDS}
_KEY_BY_ATTR.update({f"sftp_{spec.attr}": spec.key for spec in _SFTP_FIELDS})
_KEY_BY_ATTR.update({f"model_{spec.attr}": spec.key for spec in _MODEL_FIELDS})
_KEY_BY_ATTR.update(_EXTRA_ENV_KEYS)


@lru_cache(maxsize=1)
def contract_fields() -> frozenset:
    """业务线契约键全集（供 from_env、覆盖拒绝校验与文档自检复用）。"""
    keys = set(_PROFILE_RESERVED_FIELDS)
    for name in PROFILE_NAMES:
        keys.update(get_profile(name).setting_defaults)
    return frozenset(keys)


def reject_contract_overrides(env: Mapping[str, str]) -> None:
    """契约键出现在 env 中即报配置错，不静默忽略、不串线。"""
    illegal = sorted(key for attr, key in _KEY_BY_ATTR.items()
                     if attr in contract_fields() and (env.get(key) or "").strip())
    if illegal:
        raise ConfigurationError(
            "业务线契约键不允许通过环境变量覆盖（请在 "
            "ai_comment/profiles/<业务线>/__init__.py 的 SETTING_DEFAULTS 中修改，"
            "或改 config/defaults.py 的平台公共默认）：" + ", ".join(illegal))


def _field_defaults(cls) -> dict:
    """返回 dataclass 字段名到字段默认值的映射。"""
    result = {}
    for f in dataclasses.fields(cls):
        if f.default is not MISSING:
            result[f.name] = f.default
        elif f.default_factory is not MISSING:  # 仅子配置对象，由 from_env 显式构造
            result[f.name] = f.default_factory()
    return result


_SETTINGS_DEFAULTS = _field_defaults(Settings)
_MODEL_DEFAULTS = _field_defaults(ModelSettings)
_SFTP_DEFAULTS = _field_defaults(SftpSettings)

_TRUE_VALUES = {"1", "true", "yes", "on"}


def resolve_profiles(env: Optional[Mapping[str, str]] = None) -> tuple[str, ...]:
    """解析常驻模式启用的业务线集合，默认全部注册业务线同时运作。

    ``AC_PROFILES`` 逗号分隔，用于维护期临时停用某条业务线；未设置或为空时
    返回 ``PROFILE_NAMES`` 全集（frontline / suixiao / zhixiao 平级同启）。
    未知名字直接报配置错，不静默忽略；顺序按书写顺序去重后保持。
    """
    e = env if env is not None else os.environ
    raw = (e.get("AC_PROFILES") or "").strip()
    if not raw:
        return PROFILE_NAMES
    names = tuple(dict.fromkeys(part.strip() for part in raw.split(",") if part.strip()))
    if not names:
        raise ConfigurationError("AC_PROFILES 不能为空")
    unknown = [name for name in names if name not in PROFILE_NAMES]
    if unknown:
        raise ConfigurationError(
            f"AC_PROFILES 含未知业务线: {', '.join(unknown)}；可选：{', '.join(PROFILE_NAMES)}")
    return names


def _read_env(env: Mapping[str, str], spec: _EnvSpec, default: object) -> object:
    raw = env.get(spec.key)
    if raw is None or raw == "":
        return default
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
