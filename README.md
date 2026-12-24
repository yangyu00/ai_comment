# ai_comment

营业厅人员 **AI 绩效评语生成** 的批处理平台，承载三条**平级**业务线：`frontline`、`suixiao`、`zhixiao`。包名 `ai_comment` 只是平台/工程名，不代表某条业务线高一级；三条业务的契约、提示词与预设都在 `ai_comment/profiles/<name>/` 下。

**一次启动即同时运行三条业务线**：`frontline` / `suixiao` / `zhixiao` 各自按自己的调度时刻独立唤起，不是指定一条启动。以 frontline 为例，一句话链路是 SFTP 当天唯一 `F09219` 文件 → 逐条大模型生成三段式评语 → `WA0285` 明细并立即回传；其触发时间由该业务线预设的 `AC_UPDATE_HOUR:AC_UPDATE_MINUTE` + `AC_DELAY_SECOND` 决定（17:55 唤起、18:00 触发），另两条分别是每月 2 日 00:00 与每日 17:00。

---

## 1. 工程化现状总览

| 项 | 现状 |
| --- | --- |
| 分层 | 平台层 `config / contract / pipeline / prompts / runtime / clients` 六层 + `profiles/` 三条业务线；依赖单向，无 `sys.path` hack |
| 业务线 | `profiles/frontline`、`profiles/suixiao`、`profiles/zhixiao` 目录平级，各自持有提示词、契约与预设，共用全部平台能力；常驻启动后三条并行调度 |
| 配置 | `Settings` 字段只是平台中性兜底；业务默认值由各业务线 `SETTING_DEFAULTS` 单源给出；声明表只写键名与类型；无全局单例，实例由 `cli` 显式下传 |
| 项目根 | 启动工作目录（`Path.cwd()`）；容器 `-w /app`，裸机在项目根运行 |
| 依赖 | `requirements.txt` 为唯一事实源，带主版本上界；`pyproject.toml` 动态依赖读取它；容器镜像分依赖层与源码层（`COPY . /app`） |
| 数据契约 | 平台 `contract/` 只管空值口径与宽松评语解析；列数、渲染与输出行分别由各业务线 `profiles/<name>/` 持有 |
| 提示词 | 平台 `prompts/` 只留 `PromptPackage` / `PromptRegistry` 抽象；frontline 的 ai01/ai02 等具体文案与阈值下沉到业务线目录，无按路径动态导入 |
| 原子性 | 输入 / 输出均用带 PID 的 `.part` 原子写，并发实例不互覆盖，异常均清理半成品 |
| 客户端 | `clients/` 集中外部 IO；paramiko 连接/信道带超时且异常分型（连接类快速失败 / 文件未就绪可重试），aiohttp 整批次复用会话 |
| 调度 | `runtime/scheduler.py` 顺序调度；`cli.run_all_scheduled` 用 `asyncio.gather` 并行常驻全部启用业务线，各线按自己的 `schedule_at` 参数唤起；锁按业务线隔离，常驻与 `--once` 补跑同线共用进程内 `asyncio.Lock` + 跨进程 `fcntl` 双重互斥 |
| 磁盘有界 | `retention.cleanup()` 启动前、常驻每次批次结束后各执行一次；活跃 `.part/.tmp` 有 1 小时保护 |
| 日志与退出码 | `runtime/logging_conf.py` 唯一格式定义处；0 成功、2 配置/连接错、3 运行失败（带 traceback） |
| 测试 | `tests/` 17 个文件 179 项全离线 unittest，含注入假模型客户端的全链路回归 |

---

## 2. frontline 业务线做什么

输入是一行一个人员/厅店的产能与同类型厅排名数据，输出同样是一行一条记录，仅把「评语」列换成如下 JSON 字符串：

```json
{"title1": "能力定位", "content1": "...", "title2": "关键数据", "content2": "...", "title3": "训练建议", "content3": "..."}
```

三段式评语的结构与标题由 `profiles/frontline/render.py` 固定：`_SECTIONS` 按「能力定位 / 关键数据参照 / 针对性训练建议」三个标签从模型自由文本切出 `content1` / `content2` / `content3`，`_TITLES` 给出 `title1` / `title2` / `title3` 分别为「能力定位 / 关键数据 / 训练建议」，未匹配到的段内容为空串。

评级口径由 `profiles/frontline/prompts.py` 的 `RatingRules` 阈值表给出：以**同类型厅**（旗舰厅 / 标准厅 / 社区厅 / 乡镇厅）内排名百分比为基准，分别评定销售能力（等效产能）、转型能力（外拓、触点转化、邀约）和服务能力（平均受理时长），再由模型基于「优势—短板」矛盾生成定位与改进建议。两套口径差异在阈值与等级后缀词：ai01 销售 30/50/90、转型 30/70、销售第三档「一般且有待提升」、服务中档「稳定但效率有待提升」；ai02 销售 30/50/80、转型 30/80、销售第三档「一般」、服务中档「稳定」。系统提示词与用户提示词模板冻结在 `profiles/frontline/text.py`，由 `RatingRules` 填入 `SYS_PROMPT_TEMPLATE` 的 `${sales_top}` / `${sales_good}` / `${tc_top}` 三个数字与 `${sales_rules}` / `${tc_rules}` 两行等级规则，其余文案冻结不动。

### 处理流水线

`cli.run_pipeline()` 用 `SequentialTaskScheduler` 把三个异步任务串成一个批次，任一任务失败即中止该批次并上抛：

| 顺序 | 任务 | 职责 |
| --- | --- | --- |
| 1 | `pipeline/fetch.py::sftp_get` | 等待触发时间后，按 `AC_INTERVAL_SECONDS` 间隔、`AC_RETRY_TIMES` 次重试原子拉取远端输入文件；耗尽即抛 `SftpFetchError` |
| 2 | `pipeline/generate.py::ai_comment` | 分块读取输入、构造提示词、批次级复用模型会话并发调用、解析并原子写出结果 CSV |
| 3 | `pipeline/upload.py::sftp_put` | 校验结果文件存在且非空后回传；失败即抛 `SftpUploadError` |

常驻模式下 `schedule_at` 每天在调度时刻唤起批次创建，批次 `trigger_time` = 当天调度时刻 + `AC_DELAY_SECOND`；到达触发时间前的等待由 `sftp_get` 内部完成。所有同步 IO（paramiko、保留期清理）都走 `asyncio.to_thread`，不阻塞事件循环。
远端输入文件 `F09219{YYYYMMDD}000000.csv` 由上游生成并放到 `AC_REMOTE_INPUT_DIR`，其获取渠道 / 责任人占位为 `<上游数据提供方>`；仓库只提供 `io_samples/` 对照样例，不提供生产取值。`sftp_get` 在 `AC_RETRY_TIMES` 次轮询耗尽后抛 `SftpFetchError`，批次转 `BatchFailedError` 并以退出码 3 结束。属外部依赖。
`suixiao` / `zhixiao` 的输入 `F09277{YYYYMM}01000000.AVL` / `F09276{YYYYMMDD}000000.AVL` 由上游放到各自 `AC_REMOTE_INPUT_DIR`，获取渠道 / 责任人占位为 `<上游数据提供方>`；仓库只提供 `io_samples/` 对照样例，不提供生产取值；轮询耗尽同样抛 `SftpFetchError`，批次转 `BatchFailedError` 并以退出码 3 结束。属外部依赖。

---

## 3. 目录结构

```
.
├── pyproject.toml / requirements.txt   # 后者为依赖唯一事实源（带上界）；pandas / aiohttp / paramiko
├── .env.example                        # 唯一部署模板，三条业务线共用（AC_PROFILES 启用集合）
├── .env.full.example                   # 全量可覆盖项参考清单（业务专属值均注释化）
├── .gitignore / .dockerignore           # .gitignore 忽略 inbox/、output/、日志与 .part/.tmp 等
├── README.md / how_to_run.txt          # 架构与数据契约 / 容器运行说明
├── Dockerfile / run.sh                 # 运行时镜像 / 一键启动脚本
├── io_samples/                         # 三条业务线各自的输入 / 输出对照样例
│   ├── frontline/                      # 20 列 TSV（F09219 → WA0285）
│   ├── suixiao/                        # 4 列 TSV，字段形态取自真实 AVL 的 head -10
│   └── zhixiao/                        # 输入 3 列 / 输出 4 列 TSV，取自真实 AVL 的 head -10
├── inbox/                              # SFTP 拉回的当天输入（运行期生成，已忽略）
├── output/                             # 唯一输出目录（运行期生成，已忽略；含 .batch.<业务线>.lock）
├── tests/                              # 17 个文件、179 项全离线 unittest
├── ai_comment/                         # 可安装 Python 包（平台名，不是业务线名）
│   ├── __main__.py / cli.py             # 统一入口、参数解析、多业务线并行常驻与退出码
│   ├── config/                          # settings.py（中性兜底 + 路径工厂）、env.py
│   ├── contract/                        # normalize.py（空值口径）、comment_payload.py（宽松评语解析）
│   ├── prompts/                         # base.py（PromptPackage）、registry.py（PromptRegistry）
│   ├── profiles/                        # 三条平级业务线，平台层不含任何业务契约/文案
│   │   ├── frontline/                   # columns / base / render / text / prompts + SETTING_DEFAULTS
│   │   ├── suixiao/                     # contract / text + SETTING_DEFAULTS
│   │   └── zhixiao/                     # contract / text + SETTING_DEFAULTS
│   ├── pipeline/                        # fetch.py / generate.py / upload.py / atomic_io.py
│   ├── runtime/                         # scheduler.py / retention.py / logging_conf.py / lock.py
│   └── clients/                         # model_client.py / sftp_client.py
```

依赖方向：`cli` → `profiles` / `pipeline` / `runtime` → `clients` / `contract` / `config`。业务线目录只被 `profiles` 注册表加载，业务线之间不互相引用私有契约（共用的宽松 JSON 解析在 `contract/comment_payload.py`）；平台各层不反向引用业务契约；外部 IO 只集中在 `clients/`，便于测试注入假客户端。

---

## 4. 配置

启动顺序固定为 `configure_logging → apply_env_file → resolve_profiles → 逐业务线 Settings.from_env(profile=...) → validate`。进程环境变量优先于 `.env`；`.env` 只在启动时读一次；日志只打印键名不打印值。`Settings` 实例由 `cli` 显式传给 `run()`，再由 `transport_config()` 投影成任务字典，任务侧不读环境变量、不读全局单例。

**默认值分层、各自单源**：`Settings` / `ModelSettings` / `SftpSettings` 的 dataclass 字段默认值只是平台中性兜底（不含业务线专属值），`_SETTINGS_FIELDS` 等声明表只声明 `AC_*` 键名与类型，`from_env()` 用 `dataclasses.fields()` 派生兜底值，再合并当前业务线 `SETTING_DEFAULTS`。`Settings.default()` 走 `cls.from_env({})` 即生产同一构造路径；`Settings()` 只代表中性兜底，二者不同，由 `tests/test_settings.py` / `test_config_sources.py` 分别断言。

**配置模板也是单源**：`.env.example` 是唯一部署模板，三条业务线共用，只含 `AC_PROFILES` 启用集合、6 项凭据与 `AC_SFTP_PORT`；默认（不设或留空）启用全部注册业务线，仅在维护期临时停用某条时改它。`.env.full.example` 是全部可覆盖键的参考清单，业务线专属值一律注释化，避免整体启用时遮蔽 `SETTING_DEFAULTS`。`AC_PROFILE`（单数）只用于单实例构造定位，不作为启动开关。

### 必填凭据（6 项，缺失即退出码 2）

`AC_SFTP_HOST` / `AC_SFTP_USER` / `AC_SFTP_PASSWORD`、`AC_MODEL_BASE_URL` / `AC_MODEL_NAME` / `AC_MODEL_KEY`。
6 项取值与获取渠道 / 责任人由部署环境提供（占位：`<SFTP 凭据责任人>` / `<模型 API 凭据责任人>`）；仓库只在 `.env.example` 给出同名占位键，不提供真实取值。缺失时 `Settings.validate()` 抛 `ConfigurationError`，`cli.main()` 返回退出码 2。属外部依赖。

模型侧上游契约：`AC_MODEL_BASE_URL` 需为 OpenAI 兼容 `/v1/chat/completions` 完整地址（占位形态见 `.env.example`），请求为 `POST`，头 `Authorization: Bearer ${AC_MODEL_KEY}`，体含 `model` = `AC_MODEL_NAME`、`messages`（system / user 两条）、`temperature` = `AC_MODEL_TEMPERATURE`；`AC_MODEL_TIMEOUT_SECONDS` 作为 `aiohttp.ClientTimeout(total=...)`，每个批次复用一个 `ClientSession`。响应文本取 `choices[0].message.content`；`KeyError` / `IndexError` / `TypeError` / `ValueError` 记 ERROR 后降级为空串，超时与其它异常按 `AC_MODEL_MAX_RETRIES` 退避重试（`min(2 ** (attempt - 1), 8)` 秒），耗尽记 ERROR 后降级为空串。属外部依赖；生产取值与获取渠道 / 责任人仍沿用上文占位，仓库不提供真实取值。`AC_MODEL_MAX_RETRIES` 取 0 时 `ModelClient` 仍至少发起 1 次请求（`max(1, ...)`）。

### 全部可覆盖项

下表的「默认」列以 **frontline 业务线预设**举例；三条业务线各持一份 `Settings` 实例，各自以本线 `SETTING_DEFAULTS` 为准，`AC_*` 覆盖对其余实例同样生效（注意命名类键需按业务线分别设定，避免误覆盖其它线）。

| 分组 | 键 | 默认 | 说明 |
| --- | --- | --- | --- |
| 业务线 | `AC_PROFILES` | 全部三条 | 逗号分隔的启用集合；未设置/留空 = `PROFILE_NAMES` 全集同时常驻，仅维护期临时停用某条时改 |
| 调度 | `AC_UPDATE_HOUR` / `AC_UPDATE_MINUTE` / `AC_UPDATE_SECOND` | 17 / 55 / 0 | 每日唤起时刻 |
| 调度 | `AC_UPDATE_DAY_OF_MONTH` | 空 | 空=每天；1–31=每月特定日 |
| 调度 | `AC_DELAY_SECOND` | 300 | 批次触发时间 = 调度时刻 + 本值 |
| 业务 | `AC_TYPE_IDS` | `1,2,3` | 允许处理的身份标识，逗号分隔；不在其中的行跳过并记日志 |
| 业务 | `AC_BATCH_SIZE` | 12 | 模型并发分块行数 |
| 命名 | `AC_INPUT_PREFIX` / `AC_OUTPUT_PREFIX_CSV` / `AC_FILE_MAIN_SUFFIX` | F09219 / WA0285 / csv | 下游按位置解析，勿随意改；清理规则自动跟随 |
| 命名 | `AC_INPUT_SUFFIX` / `AC_OUTPUT_SUFFIX` | 空 / 空 | 空=回落 `AC_FILE_MAIN_SUFFIX`；suixiao 预设输入 `AVL`、输出回落 `csv` |
| 目录 | `AC_LOCAL_INPUT_DIR` / `AC_LOCAL_OUTPUT_DIR` | `inbox` / `output` | 相对路径按启动工作目录解析 |
| 目录 | `AC_REMOTE_INPUT_DIR` / `AC_REMOTE_OUTPUT_DIR` | `/ftpdata2/data_reverse/wangsi/app_file` / `/bassgpfs2/data_reverse/wangsi` | 远端取数 / 回传目录 |
| 取数 | `AC_INTERVAL_SECONDS` / `AC_RETRY_TIMES` | 600 / 120 | 轮询间隔与重试次数；乘积也是常驻批次的超期兜底基准 |
| 清理 | `AC_RETENTION_DAYS` / `AC_RETENTION_DRY_RUN` | 30 / false | 本地产物保留期与演练开关 |
| 故障保护 | `AC_MAX_EMPTY_COMMENT_RATIO` | 0.2 | 空评语占比超过该比例即判批次失败、不回传；0~1，设 1 可临时关闭 |
| SFTP | `AC_SFTP_PORT` | 22 | 端口 |
| 模型 | `AC_MODEL_TEMPERATURE` / `AC_MODEL_TIMEOUT_SECONDS` / `AC_MODEL_MAX_RETRIES` | 0 / 120 / 3 | 请求参数与超时、退避重试次数 |

`--cleanup-only` 与 `--check` 以 `strict=False` 校验，不要求外部凭据；其余模式严格校验 6 项凭据与全部取值范围。`--check` 只打印配置摘要，不创建目录、不做清理、不连外部服务。

取值范围与缺失行为：`validate()` 逐项限定 `AC_UPDATE_HOUR` 0~23、`AC_UPDATE_MINUTE` / `AC_UPDATE_SECOND` 0~59、`AC_UPDATE_DAY_OF_MONTH` 空或 1~31、`AC_DELAY_SECOND` ≥ 0、`AC_BATCH_SIZE` ≥ 1、`AC_INTERVAL_SECONDS` > 0、`AC_RETRY_TIMES` ≥ 0、`AC_RETENTION_DAYS` ≥ 1、`AC_MODEL_TIMEOUT_SECONDS` > 0、`AC_MODEL_MAX_RETRIES` ≥ 0、`AC_SFTP_PORT` 1~65535、`AC_TYPE_IDS` 不能为空、`AC_MAX_EMPTY_COMMENT_RATIO` 0~1、`AC_INPUT_PREFIX` / `AC_OUTPUT_PREFIX_CSV` 与实际生效后缀不能为空（避免清理正则退化）、`AC_PROFILES` 只能含已注册业务线名；越界抛 `ConfigurationError`，`cli.main()` 返回退出码 2。除 6 项必填凭据外，环境变量为空或未设置时由 `_read_env()` 回落到「当前业务线预设 + `Settings` / `ModelSettings` / `SftpSettings` 的中性兜底」；`AC_LOCAL_INPUT_DIR` / `AC_LOCAL_OUTPUT_DIR` 相对值按 `PROJECT_ROOT` 解析，`AC_UPDATE_DAY_OF_MONTH` 空串解析为 `None`，`AC_TYPE_IDS` 按逗号切分为 `frozenset`。

SFTP 连接超时（连接 / banner / 认证 30s、信道 60s）是 `clients/sftp_client.py` 的固定常量，不占用新的环境变量。

### 业务线预设与启用集合（AC_PROFILES）

`ai_comment/profiles/` 下三条业务线目录平级，各自在 `__init__.py::SETTING_DEFAULTS` 给出全部业务差异：`frontline`、`suixiao`、`zhixiao`。名字与惰性构造器统一登记在 `profiles/__init__.py::_PROFILE_BUILDERS`，`PROFILE_NAMES` 与 `get_profile()` 由注册表派生，新增业务线只需登记一行；`cli.main()` 用 `config.resolve_profiles()` 解析 `AC_PROFILES`（默认全集），为每条业务线构造一个 `Settings.from_env(profile=...)` 实例，凭据等平台级配置共享同一份 env。`Settings` 的 dataclass 默认值只是平台中性兜底，不偏向任何一条业务线；同名 `AC_*` 环境变量仍是最高优先级。`--profile` 不参与启动选择，只用于 `--check` / `--once` 定位单条业务线。

**优先级：进程环境变量 > `.env` > 业务线预设 > dataclass 默认值。**

| 项 | frontline（默认） | suixiao | zhixiao |
| --- | --- | --- | --- |
| 唤起 | 每天 17:55:00，+300s 触发 | 每月 2 日 00:00:00，+300s 触发 | 每天 17:00:00，+300s 触发 |
| 输入 | `F09219{YYYYMMDD}000000.csv` | `F09277{YYYYMM}01000000.AVL` | `F09276{YYYYMMDD}000000.AVL` |
| 输出 | `WA0285{YYYYMMDD}000000.csv` | `WA0315{YYYYMM}01000000.csv` | `WA0314{YYYYMMDD}000000.csv` |
| 数据契约 | 20 列，三段式评语 JSON | 4 列，单段评语纯文本 | 输入 3 列 → 输出 4 列，单段评语纯文本 |
| 提示词包 | ai01 / ai02（按身份标识选） | sx01（全表固定） | zx01（全表固定） |
| 身份标识集合 | `1,2,3` | `sx01` | `zx01` |
| 远端目录 | 取数 `app_file` / 回传 `bassgpfs2...` | 取数与回传同为 `/ftpdata2/data_reverse/wangsi` | 取数与回传同为 `/ftpdata2/data_reverse/wangsi` |
| 轮询 | 600s × 120 次 | 3600s × 500 次 | 600s × 120 次 |
| 常驻超期兜底 | 24h 唤起周期 | 28 天唤起周期（最短月） | 24h 唤起周期 |

三条业务线共用一份 `.env.example`，**启动即全部运作**，不存在「切换业务线」这一步：业务差异全部由各自的 `SETTING_DEFAULTS` 单源提供，因此也不存在「frontline 模板里的显式值遮蔽其它业务线预设」的问题。`AC_PROFILES` 只表达"启用哪些"，维护期可临时停用一条；需要覆盖某项预设时按需加同名 `AC_*` 键，全量键清单见 `.env.full.example` 与本节表格。`resolve_profiles()` 拒绝未知业务线名，CLI 返回退出码 2；`--check` 默认打印全部启用业务线的摘要，带 `--profile` 时只打印指定一条。

---

## 5. 运行

### 直接运行（开发 / 补跑，Python >= 3.11）

```bash
pip install -e .                        # 或 pip install -r requirements.txt
cp .env.example .env && vi .env        # 填 6 项凭据

python -m ai_comment --check            # 配置自检，无副作用（打印全部启用业务线）
python -m ai_comment                    # 常驻，三条业务线同时按各自时刻调度
python -m ai_comment --once 2025-12-21 --profile frontline   # 补跑 frontline 完整流水线
python -m ai_comment --once 20251221 --profile frontline --spec 2  # 只跑第 2 步
python -m ai_comment --cleanup-only     # 按三条命名契约各做一次保留期清理
AC_RETENTION_DRY_RUN=true python -m ai_comment --cleanup-only
python -m ai_comment --log-level DEBUG --env-file /path/to/.env
python -m ai_comment --no-env-file     # 完全忽略 .env

# --profile 只用于 --check / --once 定位单条业务线
python -m ai_comment --check --profile suixiao
python -m ai_comment --once 2025-12-01 --profile suixiao --spec 2
python -m ai_comment --check --profile zhixiao
python -m ai_comment --once 2025-12-21 --profile zhixiao --spec 2

python -m unittest discover -s tests -v  # 全离线回归
```

`--once` 日期支持 `YYYY-MM-DD` / `YYYYMMDD` / `YYYYMMDD000000`，且**必须**用 `--profile` 指定补跑哪条业务线；`--spec` 取值 1=`sftp_get`、2=`ai_comment`、3=`sftp_put`，仅在 `--once` 下有效。常驻模式不接受 `--profile`（启动即全部启用业务线），`--check` 带 `--profile` 时只打印该条摘要。

**项目根 = 启动工作目录**：`.env` 与相对目录都按它解析。官方部署口径是容器挂载：`run.sh` 把整个项目挂到 `/app` 并以 `-w /app` 启动，源码、`.env`、`inbox/`、`output/` 都在宿主机；裸机请在项目根目录启动。安装到 site-packages 后从别处启动时，项目根即那个「别处」，不再是包目录。

### 容器

```bash
./run.sh                          # 默认 schedule，后台常驻，三条业务线同时运作
./run.sh once 2025-12-21 --profile frontline   # 立即跑一次（自动前台）
./run.sh once 2025-12-21 --profile frontline --spec 2
./run.sh once 2025-12-01 --profile suixiao --spec 2
./run.sh once 2025-12-21 --profile zhixiao --spec 2
./run.sh cleanup / test / shell / logs / stop / help
DETACH=0 ./run.sh schedule        # 前台实时日志
```

镜像含依赖层与源码层（`COPY . /app`），`CMD` 为 `python3 -m ai_comment`；`run.sh` 以 `-v <项目根>:/app` 挂卷覆盖源码层并指定命令。常驻调度用固定容器名，后台不加 `--rm`（秒退留证）、启动自检、日志归档与轮转、`--restart unless-stopped`；`once` / `cleanup` / `test` / `shell` 使用独立容器名，**常驻调度无需停服**即可补跑，二者互斥由应用内 `fcntl` 文件锁保证（锁被占用时补跑以退出码 3 明确失败，不会静默跳过）。构建与排障细节见 `how_to_run.txt`。

---

## 6. 数据契约

三条业务线各有一套契约，分别由 `profiles/<name>/` 持有；平台层共用空值归一化口径与宽松评语解析口径，不规定列数。本节先给出 frontline 的 20 列契约。

输入 / 输出均为 **Tab 分隔、无表头、UTF-8、固定 20 列** 的 TSV，后缀是 `.csv`，不要按逗号解析。列顺序唯一定义在 `profiles/frontline/columns.py::OUTPUT_FIELDS`（`INPUT_COLUMNS` / `OUTPUT_COLUMNS` 同序），`QaOutputBase.__str__` 直接遍历该常量：

| # | 字段 | 说明 |
| --- | --- | --- |
| 1 | 数据日期 | 原样透传 |
| 2–3 | 地市编码 / 名称 | 原样透传 |
| 4–5 | 区县编码 / 名称 | 原样透传 |
| 6–7 | 厅店编码 / 名称 | 原样透传 |
| 8 | 工号 | 原样透传 |
| 9–10 | 等效产能 / 同类型厅排名 | 排名形如 `230/2531` → 提示词中 `前 9.1%` |
| 11–12 | 外拓产能 / 同类型厅排名 | |
| 13–14 | 触点转化 / 同类型厅排名 | |
| 15–16 | 邀约产能 / 同类型厅排名 | |
| 17–18 | 平均受理时长 / 同类型厅排名 | |
| 19 | 评语 | 输入侧为占位（`\N`）；输出侧为三段式评语 JSON |
| 20 | 身份标识 | `1` 营业员、`2` 单厅店总、`3` 多厅店总 |

空值记号 `\N` / `NULL` / `null` 归一化为 `""`（平台公共 `contract/normalize.py::normalize_null`，三条业务线共用），由 `pipeline/generate.py` 在读取层对每一列生效；pandas 默认 NA 解析已关闭，输出不会再出现 `nan`。文件命名由 `Settings` 路径工厂统一生成：`F09219{YYYYMMDD}000000.csv` → `WA0285{YYYYMMDD}000000.csv`，`transport_config()` 把四个已解析路径下发给任务。`io_samples/frontline/` 两份样例与 `tests/test_frontline_contract.py`、`test_pipeline.py` 逐段核验列数、无表头、透传字段、渲染顺序与三段 JSON。

---

列顺序常量 `OUTPUT_FIELDS` 的 20 个属性名按位置依次为：`op_time`、`city_id`、`city_name`、`county_id`、`county_name`、`channel_id`、`channel_name`、`recopid`、`day_dx`、`day_dx_pm`、`day_wt`、`day_wt_pm`、`day_cd`、`day_cd_pm`、`day_yy`、`day_yy_pm`、`day_slsc`、`day_slsc_pm`、`comment`、`position`；`INPUT_COLUMNS` 的中文列名与之按位置一一对应（`OUTPUT_COLUMNS = INPUT_COLUMNS`）。`QaInputBase.__init__` 用 `zip(OUTPUT_FIELDS, values)` 绑定属性，`QaOutputBase.__str__` 按同一常量顺序 `join`，`get_ranking()` 读取 `day_dx_pm` / `day_wt_pm` / `day_cd_pm` / `day_yy_pm` / `day_slsc_pm` 生成排名 JSON，`get_pre_comment()` 读取同组字段生成预评级文本。

### suixiao 业务线的 4 列契约

随销月度业务线是**另一套数据契约**，与上面的 20 列不通用，由 `profiles/suixiao` 的预设提供（常驻时与另两条同时运作）：

输入 `F09277{YYYYMM}01000000.AVL`、输出 `WA0315{YYYYMM}01000000.csv`，均为 Tab 分隔、无表头、UTF-8；文件名内日期固定为当月 01 日，与批次触发日是几号无关。输入 4 列（工号 / 职级 / 星级 / 产能标签），输出 4 列（工号 / 星级 / 产能 / 评语），顺序唯一定义在 `profiles/suixiao/contract.py::SX_OUTPUT_FIELDS`，`SxQaOutput.__str__` 直接遍历它。`SX_INPUT_FIELDS` = `employee_id` / `grade` / `star` / `prod_capacity`，`SX_OUTPUT_FIELDS` = `employee_id` / `star` / `prod_capacity` / `comment`，评语键 `COMMENT_KEY` = `performance_review_comments`。

真实 AVL 的字段取值（已核对 `head -10`）：工号为短标识串；职级为 `0` / `中级` / `高级`；星级为 `无星` / `三星` / `四星` / `五星`；产能标签为「低产 / 高产」×「低销 / 高销」的四字组合，如 `低产低销`、`高产高销`。职级列只参与输入绑定，不出现在输出中；`0` 是普通取值而非空值记号，不做归一化。

`SxQaInput` 由星级与产能标签拼出 `skill_tag`（`营装维服评价星级: X; 劳效: XX型; 销售能力: XX`），其中 `XX` 由产能标签按 `[:2]` / `[2:]` 切出，例如 `低产高销` → `劳效: 低产型; 销售能力: 高销`，与 sx01 评价准则中的「劳效」「销售能力」两项一一对应；系统提示词要求模型返回 `{"performance_review_comments": "..."}`，评语列就是该字段的**纯文本**，不是三段式 JSON。`SxQaOutput.parse` 复用平台公共 `contract/comment_payload.py::extract_comment_payload`（剥 `<think>`、剥 ```json 代码块、全角分隔符归一、值内裸引号转义而非删除、最短合法对象兜底），解析失败降级为空串而不是抛异常，保证写出结构完整的行；大批次空评语由 `AC_MAX_EMPTY_COMMENT_RATIO` 判失败。空值归一化只在 `pipeline/generate.py` 读取层用 `contract/normalize.py::normalize_null` 做一次，pandas 默认 NA 解析同样关闭，输出不会出现 `nan`。

`io_samples/suixiao/` 下两份 4 列样例各 10 行：**输入字段形态取自真实 `F0927720261201000000.AVL` 的 `head -10`，输出评语为按 sx01 准则离线构造的对照文本，非生产全量取值**；文件名与 `--check --profile suixiao` 打印的当月示例一致。`tests/test_suixiao_profile.py` 逐行核验样例的取值集合、逐行透传关系、`skill_tag` 拼装，并用注入的假模型客户端把样例喂进流水线跑通「AVL 输入 → WA0315 明细」全链路。

### zhixiao 业务线的 3→4 列契约

直销日度业务线是**第三套数据契约**，与 20 列、随销 4 列都不通用，由 `profiles/zhixiao` 的预设提供（常驻时与另两条同时运作）：

输入 `F09276{YYYYMMDD}000000.AVL`、输出 `WA0314{YYYYMMDD}000000.csv`，均为 Tab 分隔、无表头、UTF-8；时间戳按**日**生成（与 frontline 共用平台层 `profiles.day_based_inner_time_str`），不像 suixiao 固定当月 01 日。**输入 3 列**：工号 / 员工产能 `cn_type` / 员工画像 `wt_type`；**输出 4 列** = 工号 / 员工产能 / 员工画像 / 评语（下游按位置解析，顺序唯一定义在 `profiles/zhixiao/contract.py::ZX_OUTPUT_FIELDS`）。`ZX_INPUT_FIELDS` = `employee_id` / `cn_type` / `wt_type`，`ZX_OUTPUT_FIELDS` = `employee_id` / `cn_type` / `wt_type` / `comment`，评语键 `COMMENT_KEY` = `performance_review_comments`。`ZxQaInput` 构造参数严格对应 3 列，上游多给一列会直接抛 `TypeError`，不再静默吞掉契约漂移。

真实 AVL 的字段取值（已核对 `head -10 F0927620261223000000.AVL`）：工号为短标识串，如 `c52xy01b`、`aa2adabQ`；员工产能为 `高产能人员` / `低产能人员`；员工画像为 `强外拓型` / `波动型` / `潜力型` / `边缘型`。注意真实值带「人员」「型」后缀，与 zx01 系统提示词准则里「员工产能分高中低三档」「强外拓型人员」等表述**不是同一字符串**；契约只做原样透传，不做映射或裁剪，用户提示词渲染出的就是 `员工产能: 高产能人员` 这类原文。

zx01 系统提示词给出两端口径：**员工产能**分高 / 中 / 低三档；**员工画像**四类——强外拓型（连续两月围栏内产能 ≥5）、潜力型（上月 <5、本月 ≥5）、波动型（上月 ≥5、本月 <5）、边缘型（连续两月为 0）。用户提示词模板把 `$cn_type` / `$wt_type` 渲染成「员工产能 / 员工画像」两行，模型返回 `{"performance_review_comments": "..."}`，评语列即该字段的**纯文本**。

与 suixiao 一样，`ZxQaOutput.parse` 复用平台公共 `contract/comment_payload.py::extract_comment_payload`，两条业务线不再有横向依赖；解析失败降级为空串；空值归一化由读取层用 `contract/normalize.py::normalize_null` 统一完成，pandas 默认 NA 解析关闭，输出不会出现 `nan`。

`io_samples/zhixiao/` 下两份样例各 10 行：**输入 3 列字段形态取自真实 `F0927620261223000000.AVL` 的 `head -10`，输出 4 列评语为按 zx01 准则离线构造的对照文本，非生产全量取值**。按日命名的 `--check --profile zhixiao` 打印的是运行当天日期，样例文件名取图中日期、不随当天浮动，两者不要求恒等。`tests/test_zhixiao_profile.py` 核验样例取值集合、逐行透传关系与流水线全链路消费。

## 7. 核心机制

- **静态提示词注册**：平台 `prompts/` 只提供 `PromptPackage` / `PromptRegistry` 抽象，不持有业务注册实例；`profiles/frontline/prompts.py` 静态构造 ai01 / ai02 并注册到本业务线私有的注册中心，无 `pkgutil` 扫描、无按文件路径 `exec_module`。`RatingRules` 驱动评级代码并填入系统提示词中的阈值数字，其余文案冻结不动；新增一类人员只需在业务线内给出新阈值并注册。
- **配置贯通**：`cli.main()` 用 `resolve_profiles()` 得到启用集合，为每条业务线构造一个 `Settings` 实例组成 `settings_map` 显式下传；`transport_config()` 按该线预设生成任务字典；`make_model_api(config)` 由运行时配置构造批次级 `ModelClient`，复用一个 `aiohttp` 会话并按 `AC_MODEL_MAX_RETRIES` 退避重试，结构异常降级为空串、重试耗尽记 ERROR 后降级。
- **原子写与行数校验**：输入用 `atomic_io.atomic_download`、输出用 `atomic_text_write`，均先写**带 PID** 的 `.part` 再 `os.replace`，并发实例不互相覆盖；输出校验「应处理行数 == 实际写出行数」后替换；异常删除 `.part` 并上抛，`sftp_put` 拒绝回传缺失或空结果。
- **失败可观测**：任务异常由调度器转 `BatchFailedError`，`schedule_at` 记录后上抛，经 `asyncio.gather` 传播，CLI 返回 3 并打印 traceback；容器 `--restart unless-stopped` 负责拉起（`gather` 中任一条业务线失败会结束整个进程，三条一起重启，见第 9 节边界）。空评语比例超标同样走这条失败通路，不再出现「全空评语 + 退出码 0」。
- **并行调度与双重互斥**：`cli.run_all_scheduled` 用 `asyncio.gather` 为每条启用业务线起一个 `schedule_at` 循环，各线按自己的 `update_hour` / `update_day_of_month` 独立唤起；进程内 `asyncio.Lock`（`cli._lock_for`）与 `runtime/lock.py` 的 `fcntl` 锁（锁文件 `output/.batch.<业务线>.lock`）**都按业务线隔离**，因此三条互不阻塞、同一线跨进程仍互斥。常驻调度与 `--once` 补跑同线共用这套锁；锁三态为「拿到 fd / `None` 被占用 / `UNSUPPORTED` 无跨进程锁」，常驻遇占用跳过本次，补跑遇占用抛 `BatchLockError` 明确失败。`asyncio.wait_for` 上限 = 等待触发 + `AC_INTERVAL_SECONDS × AC_RETRY_TIMES` + 余量，并保证不侵占下一次唤起；超时/取消时设置 `CANCEL_EVENT`，阻止 `to_thread` 里尚未启动的 SFTP IO 开工（已启动的同步调用无法中断，由 PID 级 `.part` 与保留期清理兜底）。
- **网络超时与异常分型**：`clients/sftp_client.py` 为连接、banner、认证与信道设置超时；`SftpConnectionError`（连接/认证/信道类）立即上抛并由 CLI 归为退出码 2，不空转轮询；`RemoteNotReadyError`（IOError）才按预算重试上游文件就绪。同步调用仍走 `asyncio.to_thread`。
- **保留期清理**：`runtime/retention.py` 按文件名内 8 位日期（不依赖 mtime）判断过期，正则由命名契约动态生成；`.part/.tmp` 残留默认只清理超过 1 小时的，避免误删活跃半成品；`AC_RETENTION_DRY_RUN=true` 只列清单。启动前按**每条业务线的命名契约各执行一次**（三条前缀不同，只跑一次会漏清），常驻每次批次结束后再按该线执行一次。
- **降级与容错**：frontline 的 `QaOutputBase.parse` 对空或结构不符的模型结果仍产出合法三段 JSON（内容为空串）；`get_pre_comment` 评级解析异常时降级为空串；另两条业务线的评语解析失败降级为空串。三个 `QaOutput` 都提供 `is_empty()`，`generate.py` 统计空评语占比，超过 `AC_MAX_EMPTY_COMMENT_RATIO` 时拒绝替换正式文件并上抛，避免模型服务故障被静默回传。

---

## 8. 测试

`tests/` 共 17 个文件、179 项，标准库 `unittest`，**全离线、不连任何外部服务**（`aiohttp` / `paramiko` 惰性导入）：

```bash
python -m unittest discover -s tests -v
# 或 ./run.sh test
```

覆盖：配置声明表与校验、默认值单源、`.env` 解析与优先级、20 列数据契约与渲染顺序、路径工厂、静态提示词注册与阈值表、提示词文案哈希锁定、三段式评语解析、顺序调度器、CLI 参数互斥与退出码契约、`--check` 无副作用、保留期 dry-run / 真实清理 / 活跃残留保护 / 自定义命名契约、统一日志格式、跨进程锁、SFTP 超时参数、原子下载与原子写、常驻每日清理。其中 `test_pipeline.py` 注入假模型客户端，跑通「输入 → 评语 → WA0285 明细」全链路并核验 20 列、三段 JSON、空值归一化与输入缺失上抛。哈希锁定对象为两份系统提示词与用户提示词模板；`sys_prompt` 中「营业员」出现 3 次且不含「店总」，角色名词为「营业员」。`test_comment_payload.py`（9 项）核验公共宽松解析的边界：值内裸引号转义而非删除、值内花括号不被截断、中文引号原样保留、全角分隔符归一、代码块 / `<think>` / 尾随说明；`test_model_degradation.py`（7 项）核验空评语超阈值时不落正式产物、阈值内可写、补跑遇锁明确失败且失败后释放锁、连接类故障不轮询、取消后不启动 SFTP IO、连接类错误映射退出码 2；`test_config_sources.py` 另断言业务线注册表单源、业务线之间无私有契约引用、**配置模板业务线无关**（部署模板只含开关与凭据、不存在 `.env.<业务线>.example`）、`.env.full.example` 覆盖 `settings.py` 实际读取的全部 `AC_*` 键且业务专属值均注释化。`test_multi_profile.py`（20 项）核验：默认启用集合为三条、子集去重保序与未知名拒绝、每条实例各用自己的 `SETTING_DEFAULTS`、锁路径与进程内锁按业务线隔离、`run_all_scheduled` 为每条各起一个独立 `schedule_at` 且参数取自各线预设、启动前清理覆盖三条命名契约、`--check` 默认打印全部三条、`--once` 未启用业务线报配置错、常驻传 `--profile` 报参数错、未知名启用集合返回退出码 2。

`test_suixiao_profile.py`（33 项）另覆盖：业务线选择与未知名拒绝、预设与 `AC_*` 覆盖优先级、月度文件名与调度周期、输入 / 输出后缀、sx01 静态提示词包隔离、`skill_tag` 渲染、4 列契约与宽松评语解析降级、真实形态样例的取值集合 / 逐行透传 / 全链路消费、AVL → WA0315 全链路、`.AVL` 产物的保留期清理、CLI `--profile` 与退出码。

`test_zhixiao_profile.py`（30 项）另覆盖：三业务线注册表与既有预设不变、zhixiao 预设与 `AC_*` 覆盖、按日文件名与 AVL → csv 后缀、zx01 静态提示词包隔离与产能 / 画像渲染、输入 3 列 → 输出 4 列契约（构造层拒绝多余列）、宽松评语解析降级、真实形态样例取值集合 / 逐行透传 / 全链路消费、`.AVL` 产物清理、CLI `--profile` 与退出码。

可判定的成功信号：`python -m ai_comment --check` 为**三条启用业务线各打印一行**「配置自检通过：业务线 …，调度 …，示例 … → …」后返回 0，不创建目录、不做清理、不连外部服务；`python -m ai_comment` 常驻启动打印「同时运行 3 条业务线」并逐行列出各自唤起时刻；`python -m unittest discover -s tests -v` 17 个 `test_*.py`、179 项全离线通过；批次执行时调度器按 `sftp_get` → `ai_comment` → `sftp_put` 顺序打印「任务完成」并以「批次 {YYYY-MM-DD} 执行完成：成功 3」结束，`sftp_put` 打印「传输 … 完成」，CLI 最终返回退出码 0；退出码 2 为配置 / 连接类错误、3 为运行失败（带 traceback）。

---

## 9. 审阅提示与工程边界

- **时区敏感**：文件名日期、触发时间、等待秒数都基于 `datetime.now()`；容器固定 `TZ=Asia/Shanghai`，裸机运行务必保持一致。
- **平台与并发基线**：跨进程互斥依赖 `fcntl`（`runtime/lock.py`）；非 Linux/glibc 平台 `fcntl` 导入失败时 `acquire()` 返回 `UNSUPPORTED` 哨兵，跨进程锁真正退化为无锁，调度照常执行（进程内 `asyncio.Lock` 仍防同进程重叠），不会被误判成「锁被占用」而永久跳过；容器镜像固定 `python:3.12-slim`，包要求 `requires-python >= 3.11`（`string.Template.get_identifiers`）。
- **版本基线**：当前版本 `0.7.0`（`pyproject.toml` 的 `version` 与 `ai_comment/__init__.py` 的 `__version__`）；版本变更与整改历史不另设文件，以本 README 与 `tests/` 断言为准。
- **输出无表头**：下游按 20 列定长位置解析，字段顺序不可调整；frontline 契约常量的顺序由 `test_frontline_contract.py` 严格断言。
- **异常策略**：批次失败会以退出码 3 与 traceback 暴露；三条业务线由 `asyncio.gather` 并行，任一条失败会结束整个进程并由 `--restart unless-stopped` 把三条一起拉起（重启后各自重新等待下一次唤起，不会补跑失败批次）。需在某条业务线频繁失败时隔离影响，可临时用 `AC_PROFILES` 停用该线；如需告警，可在 `run.sh` 或容器编排层监听非零退出与 `RestartCount`。
- **并发基线**：三条业务线共享同一份凭据、`inbox/` 与 `output/`，但文件名前缀各不同，产物不冲突；锁按业务线隔离，A 线在跑不挡 B 线补跑。命名类 `AC_*` 覆盖会对三条实例同时生效，跨业务线定制目录/命名时应分别设定或使用预设。
- **依赖上界**：`requirements.txt` 固定主版本上界，避免构建时拉到跨大版本依赖；升级需先跑离线回归。
- **镜像责任人**：仓库提供 `Dockerfile` 但不含可直接 `docker load` 的镜像包，须按 `how_to_run.txt` 第 5 节自行构建或由部署环境提供，责任人为部署方。

---

## 10. 参考材料

- 平台提示词抽象：`ai_comment/prompts/base.py`、`registry.py`；公共空值口径：`ai_comment/contract/normalize.py`。
- frontline 业务线契约与预设：`ai_comment/profiles/frontline/`、`io_samples/frontline/`。
- 随销业务线契约与预设：`ai_comment/profiles/suixiao/`、`io_samples/suixiao/`。
- 直销业务线契约与预设：`ai_comment/profiles/zhixiao/`、`io_samples/zhixiao/`。

## 11. 随销业务线验收口径

**验收口径**：`python -m unittest discover -s tests -v` 179 项全离线通过；`python -m ai_comment --check` 打印三条业务线摘要、`--check --profile suixiao` 只打印 suixiao 的调度、批次、目录与示例文件名；`tests/test_suixiao_profile.py` 用假模型客户端跑通「`F09277....AVL` → `WA0315....csv`」4 列全链路；常驻启动时 suixiao 与另两条同时被调度。

## 12. 直销业务线验收口径

**验收口径**：`python -m unittest discover -s tests -v` 179 项全离线通过；`--check --profile zhixiao` 打印每日 17:00 调度、F09276.AVL → WA0314.csv 示例文件名；`tests/test_zhixiao_profile.py`（30 项）用假模型客户端跑通「`F09276...AVL`（3 列） → `WA0314...csv`（4 列）」全链路，并核验样例取值集合、逐行透传与 `.AVL` 产物清理。
