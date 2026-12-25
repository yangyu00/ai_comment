# ai_comment

营业厅人员 **AI 绩效评语生成** 的批处理平台，承载三条**平级**业务线：`frontline`、`suixiao`、`zhixiao`。包名 `ai_comment` 只是平台/工程名，不代表某条业务线高一级；三条业务的契约、提示词与预设都在 `ai_comment/profiles/<name>/` 下。

**一次启动即同时运行三条业务线**：`frontline` / `suixiao` / `zhixiao` 各自按自己的调度时刻独立唤起，不是指定一条启动。以 frontline 为例，一句话链路是 SFTP 当天唯一 `F09219` 文件 → 逐条大模型生成三段式评语 → `WA0285` 明细并立即回传；其触发时间由该业务线预设的 `AC_UPDATE_HOUR:AC_UPDATE_MINUTE` + `AC_DELAY_SECOND` 决定（19:55 唤起、20:00 触发），另两条分别是每月 2 日 00:00 与每日 19:00。

> 架构与数据契约看本文；部署、容器运行与排障看 `how_to_run.txt`。

---

## 1. 工程化现状总览

| 项 | 现状 |
| --- | --- |
| 分层 | 平台层 `common / config / contract / pipeline / prompts / runtime / clients` 七层 + `profiles/` 三条业务线；`common` 提供共用原子 IO，保证 `pipeline` 与 `runtime` 只向下依赖 |
| 业务线 | `profiles/frontline`、`profiles/suixiao`、`profiles/zhixiao` 目录平级，各自持有提示词、契约与差异补丁，共用全部平台能力；常驻启动后三条并行调度并各自异常隔离 |
| 配置 | dataclass 字段默认值直接引用 `config/defaults.py` 的 `PLATFORM_SETTING_DEFAULTS` 单源；业务差异由各业务线 `SETTING_DEFAULTS` 补丁给出；**命名/调度等契约键不可被同名环境变量覆盖**（三条线共用一份 env，覆盖会串线），只有平台级键接受覆盖；声明表只写键名与类型；无全局单例，实例由 `cli` 显式下传 |
| 项目根 | `AC_PROJECT_ROOT` 显式指定优先，否则为模块导入时工作目录（`Path.cwd()`）；容器 `-w /app`，裸机在项目根运行 |
| 依赖 | `requirements.txt` 为唯一事实源，精确锁定版本（aiohttp / paramiko），避免异常类型随依赖升级漂移；TSV 读取用标准库 csv；`pyproject.toml` 动态读取依赖与版本；镜像只装依赖，源码由 `-v <项目根>:/app` 挂卷提供 |
| 数据契约 | 平台 `contract/` 只管空值口径、宽松评语解析与单段纯文本评语输出基类；列数、渲染与输出行分别由各业务线 `profiles/<name>/` 持有 |
| 提示词 | 平台 `prompts/` 只留 `PromptPackage` / `PromptRegistry` 抽象；frontline 的 ai01/ai02 等具体文案与阈值下沉到业务线目录 |
| 评级口径 | `RatingRules` 的**三张**阈值表同时驱动评级代码、系统提示词的服务/销售/转型规则与示例措辞 |
| 原子性 | 输入 / 输出均用带 PID 的 `.part` 原子写，远端回传也用 `.part` + rename；并发实例不互覆盖，异常均清理半成品 |
| 客户端 | `clients/` 集中外部 IO；paramiko 连接/信道带超时且异常分型（认证/参数/信道类快速失败，DNS 抖动、超时、拒连、文件未就绪可重试），aiohttp 整批次复用会话，块内按 `AC_MODEL_CONCURRENCY` 限流、分块级取一次 `output/` 下 token 文件的跨进程配额（常驻与补跑容器共享，避免每条请求一次 flock） |
| 调度 | `runtime/scheduler.py` 顺序调度；`cli.run_all_scheduled` 用 `asyncio.gather` 并行常驻全部启用业务线，每线由 `_supervise_profile` 单独监督，异常只重启该线；锁按业务线隔离 |
| 磁盘有界 | 启动前 / `--cleanup-only` 由 `retention.cleanup_many()` **一次扫描覆盖全部业务线命名契约**，常驻每次批次结束后由 `cleanup()` 按线隔离执行；活跃 `.part/.tmp` 有 1 小时保护 |
| 日志与退出码 | `runtime/logging_conf.py` 唯一格式定义处；0 成功、2 配置/连接错（含 .env 读取失败，沿 `BatchFailedError.cause` / `__cause__` 链判定）、3 运行失败（带 traceback）；常驻批次失败不退出进程，另由 `.batch.<线>.status` 暴露 |
| 回传重试 | `pipeline/upload.py` 与取数侧对称：认证/信道类快速失败，连接暂不可用与传输中断按 `AC_UPLOAD_RETRY_TIMES` / `AC_UPLOAD_INTERVAL_SECONDS` 重试；`put` 失败清理远端 `.part` |
| 月度补跑 | 按月调度的业务线启动时检测「本窗口刚过触发时刻且本月产物缺失」，立即补跑一次（`AC_CATCH_UP_ON_START` 可关），不引入 last_run 状态机 |
| 测试 | `tests/` 全离线 unittest 回归套件，含注入假模型客户端的全链路回归、契约守卫/空闲心跳回归与文档/实现口径一致性自检 |

---

## 2. frontline 业务线做什么

输入是一行一个人员/厅店的产能与同类型厅排名数据，输出同样是一行一条记录，仅把「评语」列换成如下 JSON 字符串：

```json
{"title1": "能力定位", "content1": "...", "title2": "关键数据", "content2": "...", "title3": "训练建议", "content3": "..."}
```

三段式评语的结构与标题由 `profiles/frontline/render.py` 固定：`_SECTIONS` 按「能力定位 / 关键数据参照 / 针对性训练建议」三个标签从模型自由文本切出 `content1` / `content2` / `content3`，`_TITLES` 给出 `title1` / `title2` / `title3`，未匹配到的段内容为空串。`parse()` 先把结果文本中的半角 `:` 统一替换为全角 `：`，再对每个标签用 `re.search(rf"{label}：(.*?)(?=\n|$)", text, re.DOTALL)` 取段内容并 `strip()`，最后 `json.dumps(payload, ensure_ascii=False)` 写入评语列。

评级口径由 `profiles/frontline/prompts.py` 的 `RatingRules` 三张阈值表给出：以**同类型厅**（旗舰厅 / 标准厅 / 社区厅 / 乡镇厅）内排名百分比为基准，分别评定销售能力（等效产能）、转型能力（外拓、触点转化、邀约）和服务能力（平均受理时长），再由模型基于「优势—短板」矛盾生成定位与改进建议。两套口径差异在阈值与等级后缀词：ai01 销售 30/50/90、转型 30/70、销售第三档「一般且有待提升」、服务中档「稳定但效率有待提升」；ai02 销售 30/50/80、转型 30/80、销售第三档「一般」、服务中档「稳定」。系统提示词与用户提示词模板冻结在 `profiles/frontline/text.py`，由 `render_sys_prompt(rules)` 把销售/转型/服务的阈值数字、等级规则与示例措辞一并填入模板；评级代码 `QaInputBase.get_pre_comment()` 读同一组阈值表，三方不会静默漂移。

### 处理流水线

`cli.run_pipeline()` 用 `SequentialTaskScheduler` 把三个异步任务串成一个批次，任一任务失败即中止该批次并上抛：

| 顺序 | 任务 | 职责 |
| --- | --- | --- |
| 1 | `pipeline/fetch.py::sftp_get` | 等待触发时间后，按 `AC_INTERVAL_SECONDS` 间隔、`AC_RETRY_TIMES` 次重试原子拉取远端输入文件；耗尽即抛 `SftpFetchError` |
| 2 | `pipeline/generate.py::ai_comment` | 分块读取输入、构造提示词、批次级复用模型会话并发调用、解析并原子写出结果 CSV |
| 3 | `pipeline/upload.py::sftp_put` | 校验结果文件存在且非空后原子回传；失败即抛 `SftpUploadError` |

常驻模式下 `schedule_at` 每天在调度时刻唤起批次创建，批次 `trigger_time` = 当天调度时刻 + `AC_DELAY_SECOND`；到达触发时间前的等待由 `sftp_get` 内部完成。所有同步 IO（paramiko、保留期清理）都走 `asyncio.to_thread`，不阻塞事件循环。
远端输入文件 `F09219{YYYYMMDD}000000.csv` 由上游生成并放到 `AC_REMOTE_INPUT_DIR`，其获取渠道 / 责任人占位为 `<上游数据提供方>`；仓库只提供 `io_samples/` 对照样例，不提供生产取值。`sftp_get` 在 `AC_RETRY_TIMES` 次轮询耗尽后抛 `SftpFetchError`，批次转 `BatchFailedError`；常驻模式由 `_supervise_profile` 记录失败并只重启该业务线、不退出进程，`--once` 补跑以退出码 3 结束。属外部依赖。
`suixiao` / `zhixiao` 的输入 `F09277{YYYYMM}01000000.AVL` / `F09276{YYYYMMDD}000000.AVL` 由上游放到各自 `AC_REMOTE_INPUT_DIR`，获取渠道 / 责任人占位为 `<上游数据提供方>`；仓库只提供 `io_samples/` 对照样例，不提供生产取值；轮询耗尽同样抛 `SftpFetchError`，批次转 `BatchFailedError`；常驻模式由 `_supervise_profile` 记录失败并只重启该业务线、不退出进程，`--once` 补跑以退出码 3 结束。属外部依赖。

---

## 3. 目录结构

```
.
├── pyproject.toml / requirements.txt   # 依赖唯一事实源（带上界）；版本读 __version__
├── .env.example                        # 唯一部署模板，三条业务线共用（AC_PROFILES 启用集合）
├── .env.full.example                   # 全量可覆盖项参考清单（业务专属值均注释化）
├── .gitignore / .dockerignore           # 忽略 .idea/、inbox/、output/、日志与 .part/.tmp
├── README.md / how_to_run.txt          # 架构与数据契约 / 容器运行与排障
├── Dockerfile / run.sh                 # 运行时镜像 / 一键启动脚本
├── io_samples/                         # 三条业务线各自的输入 / 输出对照样例
│   ├── frontline/                      # 20 列 TSV（F09219 → WA0285）
│   ├── suixiao/                        # 4 列 TSV，字段形态取自真实 AVL 的 head -10
│   └── zhixiao/                        # 输入 3 列 / 输出 4 列 TSV，取自真实 AVL 的 head -10
├── inbox/                              # SFTP 拉回的当天输入（运行期生成，已忽略）
├── output/                             # 唯一输出目录（运行期生成，已忽略；含 .batch.<业务线>.lock / .status 与配额 token）
├── tests/                              # 全离线 unittest 回归套件
├── ai_comment/                         # 可安装 Python 包（平台名，不是业务线名）
│   ├── __main__.py / cli.py             # 统一入口、参数解析、多业务线并行常驻与退出码
│   ├── config/                          # defaults.py（平台公共默认唯一事实源）、settings.py（路径工厂）、env.py
│   ├── contract/                        # normalize.py、comment_payload.py、text_comment_output.py
│   ├── prompts/                         # base.py（PromptPackage）、registry.py（PromptRegistry）
│   ├── profiles/                        # 注册表 + 三条平级业务线
│   │   ├── frontline/                   # columns / base / render / text / prompts + 差异补丁
│   │   ├── suixiao/                     # contract / text + 差异补丁
│   │   └── zhixiao/                     # contract / text + 差异补丁
│   ├── common/                          # atomic_io.py（共用原子写/下载/取消判定）
│   ├── pipeline/                        # fetch.py / generate.py / upload.py
│   ├── runtime/                         # scheduler / retention / logging_conf / lock / status / healthcheck / model_quota
│   └── clients/                         # model_client.py / sftp_client.py
```

依赖方向：`cli` → `profiles` / `pipeline` / `runtime` → `common` / `clients` / `contract` / `config`；`common` 不反向引用任何上层，由 `tests/test_config_sources.py` 断言；`config/settings.py` 仍从 `profiles` 取业务线注册表与差异补丁，但平台公共默认在 `config/defaults.py`，`profiles` 不持有也不反向依赖 `config`。业务线目录只被 `profiles` 注册表加载，业务线之间不互相引用私有契约（共用的宽松解析与单段评语输出基类在 `contract/`）；外部 IO 只集中在 `clients/`，便于测试注入假客户端。

---

## 4. 配置

启动顺序固定为 `configure_logging → apply_env_file → resolve_profiles → 逐业务线 Settings.from_env(profile=...) → validate`。进程环境变量优先于 `.env`；`.env` 只在启动时读一次，读取异常归退出码 2；日志只打印键名不打印值。`Settings` 实例由 `cli` 显式传给 `run()`，再由 `transport_config()` 投影成任务字典，任务侧不读环境变量、不读全局单例。

**.env 路径单源**：`config/env.py::env_file_path()` 是唯一解析点（`AI_COMMENT_ENV_FILE` 优先，否则 `PROJECT_ROOT/.env`）。容器常驻部署用 `AI_COMMENT_ENV_FILE` 指定自定义路径，`run.sh` 会把它注入 `-e`，使 `HEALTHCHECK` 短命进程与 CLI 读到同一份状态目录口径；`--env-file` 只影响当前 CLI 进程，适合一次性自检 / 补跑。两者不再各自猜一份路径。

`Settings.from_env()` 先调 `reject_contract_overrides()`：env 中一旦出现业务线契约键（如 `AC_INPUT_PREFIX` / `AC_UPDATE_HOUR`），立即抛 `ConfigurationError` 归退出码 2，并指明应改 `profiles/<业务线>/__init__.py` 的 `SETTING_DEFAULTS`。这样「三条线共用一份 env」不会把某条线的命名/调度值强加给另外两条；契约键出现空串不算显式覆盖。

**默认值分层、各自单源**：`config/defaults.py::PLATFORM_SETTING_DEFAULTS` 是平台公共默认的唯一事实源（更新时刻秒、延时、批次大小、主后缀、轮询间隔/次数、回传重试、模型并发、保留期、子配置参数等三线一致的项）；三个配置 dataclass 的字段默认值直接引用该表，`_SETTINGS_DEFAULTS` 等仍由 `dataclasses.fields()` 派生。业务差异由各业务线 `SETTING_DEFAULTS` **差异补丁**给出（只写与平台公共默认不同的项，不整表复制）。`from_env()` 按「平台公共默认 → 业务差异补丁 → 平台级同名环境变量覆盖」合并，`_SETTINGS_FIELDS` 等声明表只声明键名与类型。

**业务线契约键**：`contract_fields()` 给出全集 = `settings.py::_PROFILE_RESERVED_FIELDS`（调度、命名、身份标识、远端目录、轮询等显式保留键）∪ 各业务线差异补丁声明的键。契约键只认合并后的差异补丁值，不接受同名覆盖；`_KEY_BY_ATTR` 把字段/补丁名映射回环境变量键名供 `reject_contract_overrides()` 使用，子配置在平台表里带 `model_` / `sftp_` 前缀的键（如 `model_temperature`）也走同一套合并与拒绝口径，差异补丁不再被 `_MODEL_DEFAULTS` 绕过。`Settings.default()` 走 `cls.from_env({})` 即生产同一构造路径；`Settings()` 只代表未经业务线差异补丁的裸实例（如 `input_prefix` 为空），二者不同，由 `tests/test_settings.py` / `test_config_sources.py` 分别断言。

**配置模板也是单源**：`.env.example` 是唯一部署模板，三条业务线共用，只含 `AC_PROFILES` 启用集合、6 项凭据与 `AC_SFTP_PORT`；默认（不设或留空）启用全部注册业务线，仅在维护期临时停用某条时改它。`.env.full.example` 是键口径参考清单：平台级键可按需复制进 `.env` 覆盖，业务线契约键统一标注 `[契约]` 且一律注释化，只用于查阅差异补丁取值与实际默认值，不能整体启用。`AC_PROFILE`（单数）只用于单实例构造定位，不作为启动开关。

### 必填凭据（6 项，缺失即退出码 2）

`AC_SFTP_HOST` / `AC_SFTP_USER` / `AC_SFTP_PASSWORD`、`AC_MODEL_BASE_URL` / `AC_MODEL_NAME` / `AC_MODEL_KEY`。
6 项取值与获取渠道 / 责任人由部署环境提供（占位：`<SFTP 凭据责任人>` / `<模型 API 凭据责任人>`）；`.env.example` 只给出同名占位键，tarball 另附 `.env` 实配（含 6 项凭据真实值），该文件由 `.dockerignore` 排除、不进镜像。缺失时 `Settings.validate()` 抛 `ConfigurationError`，`cli.main()` 返回退出码 2。属外部依赖。

模型侧上游契约：`AC_MODEL_BASE_URL` 需为 OpenAI 兼容 `/v1/chat/completions` 完整地址（占位形态见 `.env.example`），请求为 `POST`，头 `Authorization: Bearer ${AC_MODEL_KEY}`，体含 `model` = `AC_MODEL_NAME`、`messages`（system / user 两条）、`temperature` = `AC_MODEL_TEMPERATURE`；`AC_MODEL_TIMEOUT_SECONDS` 作为 `aiohttp.ClientTimeout(total=...)`，每个批次复用一个 `ClientSession`。响应文本取 `choices[0].message.content`；`KeyError` / `IndexError` / `TypeError` / `ValueError` 记 ERROR 后降级为空串，超时与其它异常按 `AC_MODEL_MAX_RETRIES` 退避重试（`min(2 ** (attempt - 1), 8)` 秒），耗尽记 ERROR 后降级为空串。属外部依赖。`AC_MODEL_MAX_RETRIES` 取 0 时 `ModelClient` 仍至少发起 1 次请求（`max(1, ...)`）。

### 配置键口径：平台级可覆盖 / 业务线契约

下表的「默认」列以 **frontline 业务线预设**举例；三条业务线各持一份 `Settings` 实例，各自以本线差异补丁为准。

- **平台级键**（无 `[契约]` 标注）：凭据、并发、保留期、故障保护、可观测性、两个本地目录等三条线一致的项，可按需写进 `.env` 覆盖，覆盖对三个实例同时生效。
- **业务线契约键**（标 `[契约]`）：命名、调度、身份标识、远端目录、轮询等差异项由 `profiles/<name>/__init__.py::SETTING_DEFAULTS` 或 `config/defaults.py` 定死，**不允许通过同名环境变量覆盖**；env 中出现即抛 `ConfigurationError` 归退出码 2。表中取值仅用于查阅本线预设，需要调整请改对应源码。

| 分组 | 键 | 默认（frontline） | 说明 |
| --- | --- | --- | --- |
| 业务线 | `AC_PROFILES` | 全部三条 | 逗号分隔的启用集合；未设置/留空 = `PROFILE_NAMES` 全集同时常驻 |
| 调度 | `AC_UPDATE_HOUR` / `AC_UPDATE_MINUTE` / `AC_UPDATE_SECOND` | 19 / 55 / 0 | 每日唤起时刻 **[契约]** |
| 调度 | `AC_UPDATE_DAY_OF_MONTH` | 空 | 空=每天；1–31=每月特定日 **[契约]** |
| 调度 | `AC_DELAY_SECOND` | 300 | 批次触发时间 = 调度时刻 + 本值 **[契约]** |
| 业务 | `AC_TYPE_IDS` | `1,2,3`（frontline） | 允许处理的身份标识集合，由本线差异补丁给出；不在其中的行跳过并记日志 **[契约]**，不接受同名覆盖 |
| 业务 | `AC_BATCH_SIZE` | 12 | 模型并发分块行数 |
| 命名 | `AC_INPUT_PREFIX` / `AC_OUTPUT_PREFIX_CSV` / `AC_FILE_MAIN_SUFFIX` | F09219 / WA0285 / csv | 下游按位置解析，勿随意改；清理规则自动跟随 **[契约]** |
| 命名 | `AC_INPUT_SUFFIX` / `AC_OUTPUT_SUFFIX` | 空 / 空 | 空=回落 `AC_FILE_MAIN_SUFFIX`；suixiao/zhixiao 预设输入 `AVL` **[契约]** |
| 目录 | `AC_LOCAL_INPUT_DIR` / `AC_LOCAL_OUTPUT_DIR` | `inbox` / `output` | 相对路径按项目根解析；状态/锁/配额目录跟随 `AC_LOCAL_OUTPUT_DIR` |
| 目录 | `AC_REMOTE_INPUT_DIR` / `AC_REMOTE_OUTPUT_DIR` | `/ftpdata2/data_reverse/wangsi/app_file` / `/bassgpfs2/data_reverse/wangsi` | 远端取数 / 回传目录 **[契约]** |
| 取数 | `AC_INTERVAL_SECONDS` / `AC_RETRY_TIMES` | 600 / 120 | 轮询间隔与重试次数；与单次 IO 上界一起构成常驻批次的超期兜底基准 **[契约]** |
| 回传 | `AC_UPLOAD_RETRY_TIMES` / `AC_UPLOAD_INTERVAL_SECONDS` | 3 / 60 | 回传侧重试次数与间隔；与取数预算解耦，认证/信道类故障不重试 |
| 并发 | `AC_MODEL_CONCURRENCY` | 12 | 每线配额，跨进程总闸取各线最大值（常驻+补跑共享 token），与 `AC_BATCH_SIZE` 分块行数解耦 |
| 可观测 | `AC_STATUS_HEARTBEAT_SECONDS` / `AC_STATUS_STALE_SECONDS` | 60 / 300 | 批次/空闲心跳间隔 / 健康检查判定陈旧阈值；stale 必须大于心跳 |
| 取消收尾 | `AC_CANCEL_GRACE_SECONDS` | 5 | 批次取消后、释放跨进程锁前给残留 IO 的收尾窗口；0 关闭 |
| 项目根 | `AC_PROJECT_ROOT` | 启动时 cwd | 从别处启动或安装到 site-packages 后在**进程环境变量**中显式指定；模块导入时求值，写在 `.env` 里不生效 |
| 补跑 | `AC_CATCH_UP_ON_START` | true | 月度业务线窗口刚过触发时刻且本月产物缺失时，启动时补跑一次 |
| 清理 | `AC_RETENTION_DAYS` / `AC_RETENTION_DRY_RUN` | 30 / false | 本地产物保留期与演练开关 |
| 故障保护 | `AC_MAX_EMPTY_COMMENT_RATIO` | 0.2 | 空评语占比超过该比例即判批次失败、不回传；0~1，设 1 可临时关闭 |
| SFTP | `AC_SFTP_PORT` | 22 | 端口（出站对端端口，非监听端口） |
| 模型 | `AC_MODEL_TEMPERATURE` / `AC_MODEL_TIMEOUT_SECONDS` / `AC_MODEL_MAX_RETRIES` | 0 / 120 / 3 | 请求参数与超时、退避重试次数 |

`--cleanup-only` 与 `--check` 以 `strict=False` 校验，不要求外部凭据；其余模式严格校验 6 项凭据与全部取值范围。`--check` 只打印配置摘要，不创建目录、不做清理、不连外部服务。

取值范围与缺失行为：`validate()` 逐项限定 `AC_UPDATE_HOUR` 0~23、`AC_UPDATE_MINUTE` / `AC_UPDATE_SECOND` 0~59、`AC_UPDATE_DAY_OF_MONTH` 空或 1~31、`AC_DELAY_SECOND` ≥ 0、`AC_BATCH_SIZE` ≥ 1、`AC_INTERVAL_SECONDS` > 0、`AC_RETRY_TIMES` ≥ 0、`AC_UPLOAD_RETRY_TIMES` ≥ 1、`AC_UPLOAD_INTERVAL_SECONDS` > 0、`AC_MODEL_CONCURRENCY` ≥ 1、`AC_RETENTION_DAYS` ≥ 1、`AC_MODEL_TIMEOUT_SECONDS` > 0、`AC_MODEL_MAX_RETRIES` ≥ 0、`AC_SFTP_PORT` 1~65535、`AC_TYPE_IDS` 不能为空、`AC_MAX_EMPTY_COMMENT_RATIO` 0~1、`AC_INPUT_PREFIX` / `AC_OUTPUT_PREFIX_CSV` 与实际生效后缀不能为空（避免清理正则退化）、`AC_STATUS_HEARTBEAT_SECONDS` > 0、`AC_STATUS_STALE_SECONDS` 大于心跳间隔、`AC_CANCEL_GRACE_SECONDS` ≥ 0、`AC_PROFILES` 只能含已注册业务线名；越界抛 `ConfigurationError`，`cli.main()` 返回退出码 2。除 6 项必填凭据外，平台级键为空或未设置时由 `_read_env()` 回落到上述合并后的默认值；契约键不受 env 影响，直接取「平台公共默认 → 本线差异补丁」合并值（空串契约键不算显式覆盖）。`AC_LOCAL_INPUT_DIR` / `AC_LOCAL_OUTPUT_DIR` 相对值按 `PROJECT_ROOT` 解析；`validate()` 仍对所有键（含契约键）做取值范围校验，防止差异补丁写错。

SFTP 连接超时（连接 / banner / 认证 30s、信道 60s）是 `clients/sftp_client.py` 的固定常量，不占用新的环境变量。

### 业务线预设与启用集合（AC_PROFILES）

`ai_comment/profiles/` 下三条业务线目录平级，各自在 `__init__.py::SETTING_DEFAULTS` 给出与平台公共默认的**差异**：`frontline`、`suixiao`、`zhixiao`。名字与惰性构造器统一登记在 `profiles/__init__.py::_PROFILE_BUILDERS`，`PROFILE_NAMES` 与 `get_profile()` 由注册表派生，新增业务线只需登记一行；`cli.main()` 用 `config.resolve_profiles()` 解析 `AC_PROFILES`（默认全集），为每条业务线构造一个 `Settings.from_env(profile=...)` 实例，凭据等平台级配置共享同一份 env；平台级同名覆盖仍是最高优先级，业务线契约键不参与覆盖（出现即报配置错）。`--profile` 不参与启动选择，只用于 `--check` / `--once` 定位单条业务线。

**优先级**：平台级键 = 进程环境变量 > `.env` > `config/defaults.py` 平台公共默认；业务线契约键 = `profiles/<name>/__init__.py` 差异补丁 > 平台公共默认，且**不参与环境变量覆盖**。

| 项 | frontline（默认） | suixiao | zhixiao |
| --- | --- | --- | --- |
| 唤起 | 每天 19:55:00，+300s 触发 | 每月 2 日 00:00:00，+300s 触发 | 每天 19:00:00，+300s 触发 |
| 输入 | `F09219{YYYYMMDD}000000.csv` | `F09277{YYYYMM}01000000.AVL` | `F09276{YYYYMMDD}000000.AVL` |
| 输出 | `WA0285{YYYYMMDD}000000.csv` | `WA0315{YYYYMM}01000000.csv` | `WA0314{YYYYMMDD}000000.csv` |
| 数据契约 | 20 列，三段式评语 JSON | 4 列，单段评语纯文本 | 输入 3 列 → 输出 4 列，单段评语纯文本 |
| 提示词包 | ai01 / ai02（按身份标识选） | sx01（全表固定） | zx01（全表固定） |
| 身份标识集合 | `1,2,3` | `sx01` | `zx01` |
| 远端目录 | 取数 `app_file` / 回传 `bassgpfs2...` | 取数与回传同为 `/ftpdata2/data_reverse/wangsi` | 取数与回传同为 `/ftpdata2/data_reverse/wangsi` |
| 轮询 | 600s × 120 次 | 3600s × 500 次 | 600s × 120 次 |
| 常驻超期兜底 | 24h 唤起周期 | 28 天唤起周期（最短月） | 24h 唤起周期 |

各业务线还在 `profiles/<name>/__init__.py::build_profile()` 声明 `input_column_count`（20 / 4 / 3，由本线列常量派生），由 `pipeline/generate.py` 读取层统一校验，三条线对上游列数漂移的口径一致；zx01 提示词准则使用真实 AVL 取值（高产能人员 / 低产能人员 / 强外拓型等）。

三条业务线共用一份 `.env.example`，**启动即全部运作**，不存在「切换业务线」这一步：业务差异全部由各自的差异补丁单源提供。`AC_PROFILES` 只表达"启用哪些"，维护期可临时停用一条；命名/调度类预设若要调整，改对应业务线的 `SETTING_DEFAULTS`（平台级键仍可用同名覆盖），键口径见 `.env.full.example` 与本节表格。`resolve_profiles()` 拒绝未知业务线名，CLI 返回退出码 2；`--check` 默认打印全部启用业务线的摘要，带 `--profile` 时只打印指定一条。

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
python -m ai_comment --cleanup-only     # 一次扫描按三条命名契约做保留期清理
AC_RETENTION_DRY_RUN=true python -m ai_comment --cleanup-only
python -m ai_comment --log-level DEBUG --env-file /path/to/.env
python -m ai_comment --no-env-file     # 完全忽略 .env

python -m unittest discover -s tests -v  # 全离线回归
```

`--once` 日期支持 `YYYY-MM-DD` / `YYYYMMDD` / `YYYYMMDD000000`，且**必须**用 `--profile` 指定补跑哪条业务线；`--spec` 取值 1=`sftp_get`、2=`ai_comment`、3=`sftp_put`，仅在 `--once` 下有效。常驻模式不接受 `--profile`（启动即全部启用业务线），`--check` 带 `--profile` 时只打印该条摘要。

**项目根由 `AC_PROJECT_ROOT` 显式指定，否则 = 模块导入时的工作目录**：`.env` 与相对目录都按它解析，进程内改变 cwd 不会重新求值。该常量在模块导入时求值，早于 `apply_env_file()`，因此**只能来自进程环境变量，写在 `.env` 里不生效**（口径由 `tests/test_contract_guards.py` 锁定）。官方部署口径是容器挂载：`run.sh` 把整个项目挂到 `/app` 并以 `-w /app` 启动，源码、`.env`、`inbox/`、`output/` 都在宿主机，无需设置该键；裸机请在项目根目录启动。安装到 site-packages 后从别处启动时，**必须**在进程环境显式设置 `AC_PROJECT_ROOT` 指向项目根，否则产物会静默落到那个「别处」。两种模式互斥：容器挂卷运行不安装包。

### 容器

```bash
./run.sh                          # 默认 schedule，后台常驻，三条业务线同时运作
./run.sh once 2025-12-21 --profile frontline   # 立即跑一次（自动前台）
./run.sh once 2025-12-01 --profile=suixiao --spec 2
./run.sh cleanup / test / shell / logs / stop / help
DETACH=0 ./run.sh schedule        # 前台实时日志
```

镜像只含 Python 运行时与依赖层，`CMD` 为 `python3 -m ai_comment`；`run.sh` 以 `-v <项目根>:/app` 挂卷提供全部源码、`.env` 与运行期目录并指定命令，改代码无需重建镜像，无挂卷时启动会明确失败。常驻调度用固定容器名，后台不加 `--rm`（秒退留证）、启动自检、日志归档与轮转、`--restart unless-stopped`；`once` / `cleanup` / `test` / `shell` 使用独立容器名，**常驻调度无需停服**即可补跑，二者互斥由应用内 `fcntl` 文件锁保证（锁被占用时补跑以退出码 3 明确失败，不会静默跳过）。构建与排障细节见 `how_to_run.txt`。

---

## 6. 数据契约

三条业务线各有一套契约，分别由 `profiles/<name>/` 持有；平台层共用空值归一化口径、宽松评语解析口径与单段纯文本评语输出基类，不规定列数。本节先给出 frontline 的 20 列契约。

输入 / 输出均为 **Tab 分隔、无表头、UTF-8、固定 20 列** 的 TSV，后缀是 `.csv`，不要按逗号解析。列顺序唯一定义在 `profiles/frontline/columns.py::OUTPUT_FIELDS`（`INPUT_COLUMNS` 中文列名与之同序），`QaOutputBase.__str__` 直接遍历该常量：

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

空值记号 `\N` / `NULL` / `null` 归一化为 `""`（平台公共 `contract/normalize.py::normalize_null`，三条业务线共用），由 `pipeline/generate.py` 在读取层对每一列生效；读取层用标准库 `csv` 按 Tab 解析、不做 NA 推断，输出不会出现 `nan`。文件命名由 `Settings` 路径工厂统一生成：`F09219{YYYYMMDD}000000.csv` → `WA0285{YYYYMMDD}000000.csv`，`transport_config()` 把四个已解析路径下发给任务。

列顺序常量 `OUTPUT_FIELDS` 的 20 个属性名按位置依次为：`op_time`、`city_id`、`city_name`、`county_id`、`county_name`、`channel_id`、`channel_name`、`recopid`、`day_dx`、`day_dx_pm`、`day_wt`、`day_wt_pm`、`day_cd`、`day_cd_pm`、`day_yy`、`day_yy_pm`、`day_slsc`、`day_slsc_pm`、`comment`、`position`；`INPUT_COLUMNS` 的中文列名与之按位置一一对应，列数一致性由 `tests/test_frontline_contract.py` 断言。`QaInputBase.__init__` 用 `zip(OUTPUT_FIELDS, values)` 绑定属性，`QaOutputBase.__str__` 按同一常量顺序 `join`，`get_ranking()` 读取 `day_dx_pm` / `day_wt_pm` / `day_cd_pm` / `day_yy_pm` / `day_slsc_pm` 生成排名 JSON，`get_pre_comment()` 读取同组字段生成预评级文本。

### suixiao 业务线的 4 列契约

随销月度业务线是**另一套数据契约**，与上面的 20 列不通用，由 `profiles/suixiao` 的预设提供（常驻时与另两条同时运作）：

输入 `F09277{YYYYMM}01000000.AVL`、输出 `WA0315{YYYYMM}01000000.csv`，均为 Tab 分隔、无表头、UTF-8；文件名内日期固定为当月 01 日，与批次触发日是几号无关。输入 4 列（工号 / 职级 / 星级 / 产能标签），输出 4 列（工号 / 星级 / 产能 / 评语），顺序唯一定义在 `profiles/suixiao/contract.py::SX_OUTPUT_FIELDS`，`SxQaOutput.output_fields` / `__str__` 直接遍历它。`SX_INPUT_FIELDS` = `employee_id` / `grade` / `star` / `prod_capacity`，评语键 `COMMENT_KEY` = `performance_review_comments`（平台 `contract/text_comment_output.py` 单源）。

真实 AVL 的字段取值（已核对 `head -10`）：工号为短标识串；职级为 `0` / `中级` / `高级`；星级为 `无星` / `三星` / `四星` / `五星`；产能标签为「低产 / 高产」×「低销 / 高销」的四字组合，如 `低产低销`、`高产高销`。职级列只参与输入绑定，不出现在输出中；`0` 是普通取值而非空值记号，不做归一化。

`SxQaInput` 由星级与产能标签拼出 `skill_tag`（`营装维服评价星级: X; 劳效: XX型; 销售能力: XX`），其中 `XX` 由产能标签按 `[:2]` / `[2:]` 切出，例如 `低产高销` → `劳效: 低产型; 销售能力: 高销`，与 sx01 评价准则中的「劳效」「销售能力」两项一一对应；系统提示词要求模型返回 `{"performance_review_comments": "..."}`，评语列就是该字段的**纯文本**，不是三段式 JSON。`SxQaOutput.parse` 复用平台公共 `contract/comment_payload.py::extract_comment_payload`（剥 `<think>`、剥 ```json 代码块、全角分隔符归一、值内裸引号转义而非删除、最短合法对象兜底），解析失败降级为空串而不是抛异常，保证写出结构完整的行；大批次空评语由 `AC_MAX_EMPTY_COMMENT_RATIO` 判失败。空值归一化只在 `pipeline/generate.py` 读取层用 `contract/normalize.py::normalize_null` 做一次，读取层不做 NA 推断，输出不会出现 `nan`。

`io_samples/suixiao/` 下两份 4 列样例各 10 行：**输入字段形态取自真实 `F0927720261201000000.AVL` 的 `head -10`，输出评语为按 sx01 准则离线构造的对照文本，非生产全量取值**；文件名与 `--check --profile suixiao` 打印的当月示例一致。`tests/test_suixiao_profile.py` 逐行核验样例的取值集合、逐行透传关系、`skill_tag` 拼装，并用注入的假模型客户端把样例喂进流水线跑通「AVL 输入 → WA0315 明细」全链路。

### zhixiao 业务线的 3→4 列契约

直销日度业务线是**第三套数据契约**，与 20 列、随销 4 列都不通用，由 `profiles/zhixiao` 的预设提供（常驻时与另两条同时运作）：

输入 `F09276{YYYYMMDD}000000.AVL`、输出 `WA0314{YYYYMMDD}000000.csv`，均为 Tab 分隔、无表头、UTF-8；时间戳按**日**生成（与 frontline 共用平台层 `profiles.day_based_inner_time_str`），不像 suixiao 固定当月 01 日。**输入 3 列**：工号 / 员工产能 `cn_type` / 员工画像 `wt_type`；**输出 4 列** = 工号 / 员工产能 / 员工画像 / 评语（下游按位置解析，顺序唯一定义在 `profiles/zhixiao/contract.py::ZX_OUTPUT_FIELDS`）。`ZX_INPUT_FIELDS` = `employee_id` / `cn_type` / `wt_type`，评语键同样来自 `contract/text_comment_output.py`。`ZxQaInput` 构造参数严格对应 3 列，上游多给一列会直接抛 `TypeError`，不再静默吞掉契约漂移。

真实 AVL 的字段取值（已核对 `head -10 F0927620261223000000.AVL`）：工号为短标识串，如 `c52xy01b`、`aa2adabQ`；员工产能为 `高产能人员` / `低产能人员`；员工画像为 `强外拓型` / `波动型` / `潜力型` / `边缘型`。契约只做原样透传，不做映射或裁剪，用户提示词渲染出的就是 `员工产能: 高产能人员` 这类原文；**zx01 系统提示词的评价准则使用同一套取值**（两档产能、四种画像，且不带多余的「人员」后缀），由 `tests/test_zhixiao_profile.py` 断言锁定。

与 suixiao 一样，`ZxQaOutput.parse` / `is_empty` / `__str__` 复用平台 `contract/text_comment_output.py`，两条业务线不再有横向依赖；解析失败降级为空串；空值归一化由读取层用 `contract/normalize.py::normalize_null` 统一完成，读取层不做 NA 推断，输出不会出现 `nan`。

`io_samples/zhixiao/` 下两份样例各 10 行：**输入 3 列字段形态取自真实 `F0927620261223000000.AVL` 的 `head -10`，输出 4 列评语为按 zx01 准则离线构造的对照文本，非生产全量取值**。按日命名的 `--check --profile zhixiao` 打印的是运行当天日期，样例文件名取图中日期、不随当天浮动，两者不要求恒等。`tests/test_zhixiao_profile.py` 核验样例取值集合、逐行透传关系与流水线全链路消费。

---

## 7. 核心机制

- **静态提示词注册**：平台 `prompts/` 只提供 `PromptPackage` / `PromptRegistry` 抽象，不持有业务注册实例；`profiles/frontline/prompts.py` 静态构造 ai01 / ai02 并注册到本业务线私有的注册中心，无 `pkgutil` 扫描、无按文件路径 `exec_module`。三张 `RatingRules` 阈值表同时驱动评级代码与系统提示词（含服务能力三档与示例措辞），其余文案冻结不动；新增一类人员只需在业务线内给出新阈值并注册。三张表按 `(上限比例, 后缀词)` 升序：ai01 的 `sales_breaks` 为 (0.3, 卓越) / (0.5, 良好) / (0.9, 一般且有待提升) / (1.0, 有待提升)，`tc_breaks` 为 (0.3, 突出) / (0.7, 一般) / (1.0, 较弱)，`service_breaks` 为 (0.3, 高效) / (0.7, 稳定但效率有待提升) / (1.0, 效率有待提升)；ai02 依次为 (0.3, 卓越) / (0.5, 良好) / (0.8, 一般) / (1.0, 有待提升)、(0.3, 突出) / (0.8, 一般) / (1.0, 较弱)、(0.3, 高效) / (0.7, 稳定) / (1.0, 效率有待提升)。`tc_high` / `tc_low` 取 `tc_breaks` 前两项的上限比例，`render_sys_prompt(rules)` 以 `int(round(value * 100))` 把比例换成百分数填入模板。
- **配置贯通与契约守卫**：`cli.main()` 用 `resolve_profiles()` 得到启用集合，为每条业务线构造一个 `Settings` 实例组成 `settings_map` 显式下传；三份实例共享同一份 env，但 `reject_contract_overrides()` 拒绝命名/调度类契约键的覆盖，差异补丁不会被串线；`transport_config()` 按该线预设生成任务字典（含 `MAX_EMPTY_COMMENT_RATIO`，无第二处默认值）；`make_model_api(config)` 由运行时配置构造批次级 `ModelClient`，复用一个 `aiohttp` 会话、按 `AC_MODEL_CONCURRENCY` 做进程内限流，跨进程配额（`runtime/model_quota.py`，上限取各线最大值，常驻与补跑容器共享 token）由 `generate._batch_query` 在**每个分块获取一次**，不再逐条请求抢锁；并按 `AC_MODEL_MAX_RETRIES` 退避重试，结构异常降级为空串、重试耗尽记 ERROR 后降级。
- **原子写、行数校验与远端原子回传**：输入用 `common.atomic_io.atomic_download`、输出用 `atomic_text_write`，均先写**带 PID** 的 `.part` 再 `os.replace`；`sftp_client.upload` 同样先 put 到远端 `.part`，取消检查通过后才 rename 成正式远端名，超时取消的残留线程不会留下半截文件。输出校验「应处理行数 == 实际写出行数」后替换；**无可处理行直接判失败**，不落 0 字节正式产物；异常删除 `.part` 并上抛，`sftp_put` 拒绝回传缺失或空结果。
- **失败可观测与异常隔离**：任务异常由调度器转 `BatchFailedError`，`schedule_at` 记录后上抛，经 `_supervise_profile` 捕获：只按退避重启该业务线，其它线照常运行，CLI 不再因单线失败结束整个进程；重启后从下一次唤起开始，**不自动补跑失败批次**，补跑请用 `--once`。`_run_batch_cycle` 在开始 / 进行中 / 收尾写 `output/.batch.<线>.status`（`phase`、`heartbeat_at`、`last_result`、`last_failure_at`、`last_error`、`consecutive_failures`），`HEALTHCHECK` 据此判定卡死，编排层按业务线读状态文件告警；状态写入 best-effort，不影响批次结果。监督退避在稳定运行 `SUPERVISOR_RESET_SECONDS` 后复位，启动补跑由进程内 `_CATCH_UP_ATTEMPTED` 保证同一窗口只尝试一次。容器 `--restart unless-stopped` 仍是整个进程崩溃时的最后兜底。空评语比例超标同样走失败通路，不再出现「全空评语 + 退出码 0」。
- **并行调度与双重互斥**：`cli.run_all_scheduled` 用 `asyncio.gather` 为每条启用业务线起一个监督循环，各线按自己的 `update_hour` / `update_day_of_month` 独立唤起；`cli.run_scheduled` 把 `batch_status.record_heartbeat` 作为 `schedule_at` 的空闲心跳回调下发，等待期按 `AC_STATUS_HEARTBEAT_SECONDS` 分片唤醒（批次期仍由 `_heartbeat_loop`），`record_heartbeat` 落盘按 `stale_seconds / 3` 降频，避免三线常驻每 60s 各做一次原子替换写；HEALTHCHECK 不会在两次唤起之间因心跳陈旧误判不健康；进程内 `asyncio.Lock`（`cli._lock_for`）与 `runtime/lock.py` 的 `fcntl` 锁（锁文件 `output/.batch.<业务线>.lock`）**都按业务线隔离**，因此三条互不阻塞、同一线跨进程仍互斥。常驻调度与 `--once` 补跑同线共用这套锁；锁三态为「拿到 fd / `None` 被占用 / `UNSUPPORTED` 无跨进程锁」，常驻遇占用跳过本次，补跑遇占用抛 `BatchLockError` 明确失败。取数 / 回传与 `schedule_at` 唤醒后复核墙上钟（应对休眠恢复、NTP 跳变、VM 挂起）；`asyncio.wait_for` 上限由 `compute_batch_budget()` 给出 = 等待触发 + 取数（轮询 + `SFTP_ATTEMPT_IO_OVERHEAD` 单次 IO 上界）+ 回传重试预留 + 余量，并保证不侵占下一次唤起；取数另收 `FETCH_DEADLINE`（= 上限扣除回传预留与余量），在截止前主动收尾，不会在最后一次重试前被外层掐断。超时/取消时设置 `CANCEL_EVENT`，由 `atomic_io.is_cancelled` 统一判定，阻止 `to_thread` 里尚未启动的 SFTP IO 开工、阻止残留线程把远端 `.part` 落为正式名（已启动的同步调用无法中断，由 PID 级 `.part` 与保留期清理兜底）。
- **网络超时与异常分型**：`clients/sftp_client.py` 为连接、banner、认证与信道设置超时；`connect()` 的 `_classify_connect_error()` 按异常类型（而非类名字符串）把认证 / 参数 / 信道类异常归为 `SftpConnectionError`（立即上抛、CLI 归退出码 2、不空转轮询），把 DNS 抖动、连接被拒、超时、EOF 等可自愈故障归为 `RemoteNotReadyError`（IOError），由取数与回传侧按各自预算平稳重试。`cli._classify_failure()` 沿 `BatchFailedError.cause` / `__cause__` 链识别被包装的连接类根因，保证「承诺的退出码 2」在真实调用链上成立。取数侧只对 `IOError` 类未就绪故障轮询，编程类异常直接上抛，不再伪装成「文件未就绪」空转；同步调用仍走 `asyncio.to_thread`。
- **回传重试与预算对称**：`pipeline/upload.py` 按 `UPLOAD_RETRY_TIMES` / `UPLOAD_INTERVAL_SECONDS` 重试连接暂不可用与传输中断（`IOError`），认证/信道类 `SftpConnectionError` 不重试并沿 `__cause__` 链保持退出码 2；批次已取消不重试、不落正式远端名。`sftp_client.upload` 在 `put` 失败时先清理远端 `.part`，避免残留占用重试名。
- **月度窗口启动补跑**：`cli._catch_up_if_missed()` 仅对按月调度的业务线生效，且同进程同一业务线只尝试一次（`_CATCH_UP_ATTEMPTED` 内存集合，进程重建后重新生效），判据为「当前时刻已过本月 `update_day_of_month` 对应的触发时刻（含 `AC_DELAY_SECOND`）、迟到不超过 3 天、且本线命名契约对应的本地产物不存在」，命中则调用 `_run_batch_cycle()` 立即补跑一次。不引入 last_run 文件 / 状态机，产物由保留期清理按文件内日期回收、下月自动失效；`AC_CATCH_UP_ON_START=false` 可关闭。日线由 `schedule_at` 次日自然唤起，不做补跑。
- **列数契约收口**：三条业务线在 `build_profile()` 声明 `input_column_count`（20 / 4 / 3，由各自列常量派生），`transport_config()` 下发 `EXPECTED_INPUT_COLUMNS`，`pipeline/generate.py` 读取层统一校验并抛 `PipelineResultError`；frontline 不再靠 `zip` 静默截断多出的列。读取层的输入句柄用 `with` 管理，异常路径也关闭（常驻不逐批次泄漏文件描述符）。
- **保留期清理**：`runtime/retention.py` 按文件名内 8 位日期（不依赖 mtime）判断过期，正则由命名契约动态生成；`.part/.tmp` 残留默认只清理超过 1 小时的，常驻批次收尾的保护窗口与本线预算挂钩（上限 24h）；`tmp_scope="profile"` 让常驻收尾只回收本线命名前缀的残留，`cleanup()` 仍保留单线接口给该路径与 `--once`，避免并行常驻时删掉别的线正在写的半成品；`AC_RETENTION_DRY_RUN=true` 只列清单。**启动前与 `--cleanup-only` 改用 `cleanup_many()`**：按目录分组、每个目录只 `iterdir()` 一次，一次判定全部业务线命名契约（三条前缀不同，单套正则会漏清），候选集合、cutoff、`dry_run` 语义与逐线 `cleanup()` 完全等价，结果日志 1 行；各线 `AC_RETENTION_DRY_RUN` 不一致时直接报错而非静默择一。`tests/test_cleanup_many.py` 锁定判定等价、真实删除等价与单次扫描计数。
- **降级与容错**：frontline 的 `QaOutputBase.parse` 对空或结构不符的模型结果仍产出合法三段 JSON（内容为空串）；`get_pre_comment` 评级解析异常时降级为空串；另两条业务线的评语解析失败降级为空串。三个 `QaOutput` 都提供 `is_empty()`，`generate.py` 统计空评语占比，超过 `AC_MAX_EMPTY_COMMENT_RATIO` 时拒绝替换正式文件并上抛，避免模型服务故障被静默回传。

---

## 8. 测试

`tests/` 为标准库 `unittest` 的全离线回归套件，**全离线、不连任何外部服务**（`aiohttp` / `paramiko` 惰性导入）：

```bash
python -m unittest discover -s tests -v
# 或 ./run.sh test
```

覆盖：配置声明表与校验、默认值单源、`.env` 解析与优先级、20 列数据契约与渲染顺序、路径工厂、静态提示词注册与阈值表、提示词文案哈希锁定与「服务评级由 RatingRules 渲染」、三段式评语解析、顺序调度器、CLI 参数互斥与退出码契约、`--check` 无副作用、保留期 dry-run / 真实清理 / 活跃残留保护 / 自定义命名契约、统一日志格式、跨进程锁、SFTP 超时参数、原子下载与原子写、常驻每日清理。其中 `test_pipeline.py` 注入假模型客户端，跑通「输入 → 评语 → WA0285 明细」全链路并核验 20 列、三段 JSON、空值归一化与输入缺失上抛。

`test_config_sources.py` 另断言业务线注册表单源、业务线之间无私有契约引用、配置模板业务线无关、`.env.full.example` 覆盖 `settings.py` 实际读取的全部 `AC_*` 键且业务专属值均注释化，以及 IDE 目录仅断言「已被版本控制忽略」。`test_multi_profile.py` 核验默认启用集合为三条、子集去重保序与未知名拒绝、每条实例各用自己的差异补丁、锁路径与进程内锁按业务线隔离、`run_all_scheduled` 为每条各起一个独立调度、启动前清理覆盖三条命名契约、`--check` 默认打印全部三条。按模块归并到 `test_cli.py` / `test_runtime.py` / `test_pipeline.py` / `test_config_sources.py` 的回归项覆盖：调度器包装后的连接类故障仍归退出码 2、认证/参数类快速失败与临时网络故障可重试的分型、回传重试/预算耗尽/取消、`put` 失败清理 `.part`、超期预算含 IO 上界与回传预留、取数软截止、月度窗口补跑的六种边界、frontline 多列不再静默截断、模型并发限流与四项新校验规则；离线测试用假 paramiko 模块替身注入异常，不依赖 SSH 栈。

同批模块测试另覆盖：取消判定单源、无重复默认阈值、差异补丁不重复平台公共值、单段评语输出共基类、版本单源、远端原子回传与取消后不 rename、全跳过不落空产物、单线异常隔离、`.env` 读取异常映射退出码 2；新增项锁定按线残留作用域、取消后不落正式输入、进程级并发总闸与提示词参数缓存。`test_runtime_fixes.py` 锁定状态心跳 / 健康检查 / 跨进程配额 / 补跑只尝试一次 / 退避复位 / 时钟复核 / `--once` 清理范围，`test_doc_consistency.py` 校验文档声明的测试项数、`AC_*` 键全集、镜像与部署口径。`test_contract_guards.py` 锁定契约键全集由差异补丁派生、共享 env 不串线、契约键空串不算覆盖、子配置差异补丁生效、空闲等待期心跳刷新 / `cli` 注入 / 刷新后 HEALTHCHECK 不误判、状态目录随 `AC_LOCAL_OUTPUT_DIR` 同源、`AC_PROJECT_ROOT` 只在模块导入时求值。`test_cleanup_many.py` 锁定合并清理与逐线清理的候选 / 真实删除集合等价、每目录只扫一次、`dry_run` 不一致报错、`--cleanup-only` 走单次合并调用、`--once` 与常驻收尾仍走单线 `profile` 作用域。

可判定的成功信号：`python -m ai_comment --check` 为**三条启用业务线各打印一行**「配置自检通过：业务线 …」后返回 0，不创建目录、不做清理、不连外部服务；`python -m ai_comment` 常驻启动打印「同时运行 3 条业务线」并逐行列出各自唤起时刻；`python -m unittest discover -s tests -v` 全离线通过；批次执行时调度器按 `sftp_get` → `ai_comment` → `sftp_put` 顺序打印「任务完成」并以「批次 {YYYY-MM-DD} 执行完成：成功 3」结束，`sftp_put` 打印「传输 … 完成」，CLI 最终返回退出码 0；退出码 2 为配置 / 连接类错误、3 为运行失败（带 traceback）。

**自动化与告警闭环**：`.github/workflows/ci.yml` 在 push / PR 上跑依赖安装、字节码编译、离线回归与 `--check` 自检；编排层按业务线告警用 `python3 scripts/alert_status.py`（退出码 1 表示存在告警），与 `HEALTHCHECK` 共用同一套状态目录解析口径。

---

## 9. 审阅提示与工程边界

- **时区敏感**：文件名日期、触发时间、等待秒数都基于 `datetime.now()`；容器固定 `TZ=Asia/Shanghai`，裸机运行务必保持一致。
- **平台与并发基线**：跨进程互斥依赖 `fcntl`（`runtime/lock.py`）；非 Linux/glibc 平台 `fcntl` 导入失败时 `acquire()` 返回 `UNSUPPORTED` 哨兵，跨进程锁真正退化为无锁，调度照常执行（进程内 `asyncio.Lock` 仍防同进程重叠）；容器镜像固定 `python:3.12-slim`，包要求 `requires-python >= 3.11`（`string.Template.get_identifiers`）。
- **版本基线**：当前版本 `0.8.0`，唯一事实源为 `ai_comment/__init__.py` 的 `__version__`，`pyproject.toml` 通过 `tool.setuptools.dynamic` 读取；版本变更与整改历史不另设文件，以本 README 与 `tests/` 断言为准。
- **输出无表头**：下游按 20 列定长位置解析，字段顺序不可调整；frontline 契约常量的顺序由 `test_frontline_contract.py` 严格断言。
- **异常策略与月度窗口**：`--once` 批次失败以退出码 3 与 traceback 暴露；**常驻模式批次失败不退出进程**，由状态文件与编排层告警（默认不整体 unhealthy，避免重启打断其它业务线）；三条业务线并行且异常隔离，监督循环**重启后仍不补跑失败批次**。月度 suixiao 的轮询间隔部分约 20.83 天、含 IO 上界与回传预留的批次总预算约 21.72 天、唤起周期按最短月 28 天，`schedule_at` 本身没有「错过即补跑」语义；现由 `AC_CATCH_UP_ON_START` 在**进程启动时**按「窗口刚过触发时刻 + 迟到 ≤3 天 + 本月产物缺失」补跑一次（同进程只尝试一次），覆盖窗口内崩溃/重启的常见情形。超过 3 天的旧窗口、或窗口内失败但进程始终未重启，仍需自行 `--once` 补跑（或编排层按非零退出 / RestartCount 告警），可用 `AC_PROFILES` 临时停用其它线。
- **并发基线**：三条业务线共享同一份凭据、`inbox/` 与 `output/`，但文件名前缀各不同，产物不冲突；锁按业务线隔离，A 线在跑不挡 B 线补跑。命名/调度类键属业务线契约，不可通过同名覆盖跨线定制；平台级键的覆盖对三条实例同时生效。模型并发由 `AC_MODEL_CONCURRENCY` 给出每线配额，另由 `cli` 下发的 `runtime/model_quota.py` 跨进程配额在分块级限流（上限取各线配额最大值，token 文件在共享 `output/` 下，常驻与补跑容器共用 12 个名额），**批次取消后已启动的同步 IO 仍无法中断**；现在 `finally` 在释放 fcntl 锁前额外等待 `AC_CANCEL_GRACE_SECONDS`，靠 PID 级 `.part`、取消判定（`atomic_download` 在 `os.replace` 前复查）与按业务线归属的残留保护兜底；远端 `.part` 残留不由本地清理回收，需远端侧保留策略处理；若部署要求零重叠窗口，需在编排层追加批次级栅栏。
- **取数连接不做长连接复用**：`pipeline/fetch.py::_fetch_once` 每次轮询新建 paramiko 连接（connect → open_sftp → stat/get → close），月度线 `AC_RETRY_TIMES=500` 理论最多 500 次握手。刻意不复用：轮询间隔 600s / 3600s，长空闲连接易被服务端或中间设备静默断开，复用需叠加探活与重连状态，且会让异常绕过 `_classify_connect_error()` 的分型契约（认证类快速失败 / 临时故障可重试）；收益集中在「上游持续不产出文件」的病态场景，而那正是最需要每次重新探活的场景。成功路径只握手一次，握手成本已由 `SFTP_ATTEMPT_IO_OVERHEAD` 计入批次预算。
- **依赖上界**：`requirements.txt` 固定主版本上界，避免构建时拉到跨大版本依赖；升级需先跑离线回归。尚未引入 lock / 哈希文件，构建结果仍依赖 PyPI 解析，如部署要求逐字节可复现，需在部署流程补 `pip-compile` 产物。
- **无监听端口**：本项目无 HTTP server，`AC_SFTP_PORT` 与 `AC_MODEL_BASE_URL` 中的端口均为出站对端端口；不写 `EXPOSE`、默认不做 `-p` 映射、`HEALTHCHECK` 探 PID 1 存活 + 每条业务线状态心跳是否陈旧（`python3 -m ai_comment.runtime.healthcheck`，另起 `--check` 进程探不到调度卡死）；状态目录与写入侧同源（`resolve_profiles` + 各线 `Settings.local_output_dir`，只解析 `config.env.env_file_path()` 指向的 `.env` 与进程环境里的路径类键，不载入凭据；自定义路径由 `AI_COMMENT_ENV_FILE` 指定，CLI 与 HEALTHCHECK 同源），显式传 `root` 时按 `<root>/output` 判定供排障；仓库也不附带可直接 `docker load` 的镜像包，须按 `how_to_run.txt` 第 5 节自行构建或由部署环境提供。

---

## 10. 参考材料

- 平台提示词抽象：`ai_comment/prompts/base.py`、`registry.py`；公共空值口径：`ai_comment/contract/normalize.py`；公共评语解析与单段评语输出基类：`ai_comment/contract/comment_payload.py`、`text_comment_output.py`。
- frontline 业务线契约与预设：`ai_comment/profiles/frontline/`、`io_samples/frontline/`。
- 随销业务线契约与预设：`ai_comment/profiles/suixiao/`、`io_samples/suixiao/`。
- 直销业务线契约与预设：`ai_comment/profiles/zhixiao/`、`io_samples/zhixiao/`。
