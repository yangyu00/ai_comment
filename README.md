# ai_comment

营业厅人员 **AI 绩效评语生成** 的批处理平台，承载三条**平级**业务线：`frontline`（原 ai_comment_frontline）、`suixiao`、`zhixiao`。包名 `ai_comment` 只是平台/工程名，不代表某条业务线高一级；三条业务的契约、提示词与预设都在 `ai_comment/profiles/<name>/` 下。

默认业务线 frontline 的一句话链路：SFTP 当天唯一 `F09219` 文件 → 逐条大模型生成三段式评语 → `WA0285` 明细并立即回传。触发时间由 `AC_UPDATE_HOUR:AC_UPDATE_MINUTE` + `AC_DELAY_SECOND` 决定（默认 17:55 唤起、18:00 触发）。

---

## 1. 工程化现状总览

| 项 | 现状 |
| --- | --- |
| 分层 | 平台层 `config / contract / pipeline / prompts / runtime / clients` 六层 + `profiles/` 三条业务线；依赖单向，无 `sys.path` hack |
| 业务线 | `profiles/frontline`、`profiles/suixiao`、`profiles/zhixiao` 目录平级，各自持有提示词、契约与预设，共用全部平台能力 |
| 配置 | `Settings` 字段只是平台中性兜底；业务默认值由各业务线 `SETTING_DEFAULTS` 单源给出；声明表只写键名与类型；无全局单例，实例由 `cli` 显式下传 |
| 项目根 | 启动工作目录（`Path.cwd()`）；容器 `-w /app`，裸机在项目根运行 |
| 依赖 | `requirements.txt` 为唯一事实源，带主版本上界；`pyproject.toml` 动态依赖读取它；容器镜像只装依赖 |
| 数据契约 | 平台 `contract/normalize.py` 只管空值口径；列数、渲染与解析分别由各业务线 `profiles/<name>/` 持有 |
| 提示词 | 平台 `prompts/` 只留 `PromptPackage` / `PromptRegistry` 抽象；frontline 的 ai01/ai02 等具体文案与阈值下沉到业务线目录，无按路径动态导入 |
| 原子性 | 输入 `.part` 原子下载、输出 `.part` 原子写，异常均清理半成品 |
| 客户端 | `clients/` 集中外部 IO；paramiko 连接/信道带超时，aiohttp 整批次复用会话 |
| 调度 | `runtime/scheduler.py` 顺序调度；进程内 `asyncio.Lock` + 跨进程 `fcntl` 文件锁双重互斥 |
| 磁盘有界 | `retention.cleanup()` 启动前、常驻每日批次结束后各执行一次；活跃 `.part/.tmp` 有 1 小时保护 |
| 日志与退出码 | `runtime/logging_conf.py` 唯一格式定义处；0 成功、2 配置错、3 运行失败（带 traceback） |
| 测试 | `tests/` 14 个文件 136 项全离线 unittest，含注入假模型客户端的全链路回归 |

---

## 2. frontline 业务线做什么

输入是一行一个人员/厅店的产能与同类型厅排名数据，输出同样是一行一条记录，仅把「评语」列换成如下 JSON 字符串：

```json
{"title1": "能力定位", "content1": "...", "title2": "关键数据", "content2": "...", "title3": "训练建议", "content3": "..."}
```

评级口径由 `profiles/frontline/prompts.py` 的 `RatingRules` 阈值表给出：以**同类型厅**（旗舰厅 / 标准厅 / 社区厅 / 乡镇厅）内排名百分比为基准，分别评定销售能力（等效产能）、转型能力（外拓、触点转化、邀约）和服务能力（平均受理时长），再由模型基于「优势—短板」矛盾生成定位与改进建议。两套口径差异只在阈值：ai01 销售 30/50/90、转型 30/70；ai02 销售 30/50/80、转型 30/80。系统提示词与用户提示词模板冻结在 `profiles/frontline/text.py`，由 `RatingRules` 填入 `SYS_PROMPT_TEMPLATE` 的 `${sales_top}` / `${sales_good}` / `${tc_top}` 三个数字与 `${sales_rules}` / `${tc_rules}` 两行等级规则，其余文案冻结不动。

### 处理流水线

`cli.run_pipeline()` 用 `SequentialTaskScheduler` 把三个异步任务串成一个批次，任一任务失败即中止该批次并上抛：

| 顺序 | 任务 | 职责 |
| --- | --- | --- |
| 1 | `pipeline/fetch.py::sftp_get` | 等待触发时间后，按 `AC_INTERVAL_SECONDS` 间隔、`AC_RETRY_TIMES` 次重试原子拉取远端输入文件；耗尽即抛 `SftpFetchError` |
| 2 | `pipeline/generate.py::ai_comment` | 分块读取输入、构造提示词、批次级复用模型会话并发调用、解析并原子写出结果 CSV |
| 3 | `pipeline/upload.py::sftp_put` | 校验结果文件存在且非空后回传；失败即抛 `SftpUploadError` |

常驻模式下 `schedule_at` 每天在调度时刻唤起批次创建，批次 `trigger_time` = 当天调度时刻 + `AC_DELAY_SECOND`；到达触发时间前的等待由 `sftp_get` 内部完成。所有同步 IO（paramiko、保留期清理）都走 `asyncio.to_thread`，不阻塞事件循环。
远端输入文件 `F09219{YYYYMMDD}000000.csv` 由上游生成并放到 `AC_REMOTE_INPUT_DIR`，其获取渠道 / 责任人占位为 `<上游数据提供方>`；仓库只提供 `io_samples/` 对照样例，不提供生产取值。`sftp_get` 在 `AC_RETRY_TIMES` 次轮询耗尽后抛 `SftpFetchError`，批次转 `BatchFailedError` 并以退出码 3 结束。属外部依赖。

---

## 3. 目录结构

```
.
├── pyproject.toml / requirements.txt   # 后者为依赖唯一事实源（带上界）；pandas / aiohttp / paramiko
├── .env.example                        # frontline 口径的全部可覆盖项占位模板
├── .env.suixiao.example / .env.zhixiao.example   # 另两条业务线最小模板（只含开关与 6 项凭据）
├── .gitignore / .dockerignore           # .gitignore 忽略 .env、inbox/、output/、日志与 .part/.tmp 等
├── README.md / how_to_run.txt          # 架构与数据契约 / 容器运行说明
├── Dockerfile / run.sh                 # 运行时镜像 / 一键启动脚本
├── io_samples/                         # 三条业务线各自的输入 / 输出对照样例
│   ├── frontline/                      # 20 列 TSV（F09219 → WA0285）
│   ├── suixiao/                        # 4 列 TSV，字段形态取自真实 AVL 的 head -10
│   └── zhixiao/                        # 输入 3 列 / 输出 4 列 TSV，取自真实 AVL 的 head -10
├── inbox/                              # SFTP 拉回的当天输入（运行期生成，已忽略）
├── output/                             # 唯一输出目录（运行期生成，已忽略；含 .batch.lock）
├── tests/                              # 14 个文件、136 项全离线 unittest
├── ai_comment/                         # 可安装 Python 包（平台名，不是业务线名）
│   ├── __main__.py / cli.py             # 统一入口、参数解析、常驻生命周期与退出码
│   ├── config/                          # settings.py（中性兜底 + 路径工厂）、env.py
│   ├── contract/                        # normalize.py（三条业务线共用的空值口径）
│   ├── prompts/                         # base.py（PromptPackage）、registry.py（PromptRegistry）
│   ├── profiles/                        # 三条平级业务线，平台层不含任何业务契约/文案
│   │   ├── frontline/                   # columns / base / render / text / prompts + SETTING_DEFAULTS
│   │   ├── suixiao/                     # contract / text + SETTING_DEFAULTS
│   │   └── zhixiao/                     # contract / text + SETTING_DEFAULTS
│   ├── pipeline/                        # fetch.py / generate.py / upload.py / atomic_io.py
│   ├── runtime/                         # scheduler.py / retention.py / logging_conf.py / lock.py
│   └── clients/                         # model_client.py / sftp_client.py
```

依赖方向：`cli` → `profiles` / `pipeline` / `runtime` → `clients` / `contract` / `config`。业务线目录只被 `profiles` 加载，平台各层不反向引用业务契约；外部 IO 只集中在 `clients/`，便于测试注入假客户端。

---

## 4. 配置

启动顺序固定为 `configure_logging → apply_env_file → Settings.from_env → validate`。进程环境变量优先于 `.env`；`.env` 只在启动时读一次；日志只打印键名不打印值。`Settings` 实例由 `cli` 显式传给 `run()`，再由 `transport_config()` 投影成任务字典，任务侧不读环境变量、不读全局单例。

**默认值分层、各自单源**：`Settings` / `ModelSettings` / `SftpSettings` 的 dataclass 字段默认值只是平台中性兜底（不含业务线专属值），`_SETTINGS_FIELDS` 等声明表只声明 `AC_*` 键名与类型，`from_env()` 用 `dataclasses.fields()` 派生兜底值，再合并当前业务线 `SETTING_DEFAULTS`。`Settings.default()` 走 `cls.from_env({})` 即生产同一构造路径；`Settings()` 只代表中性兜底，二者不再等价，由 `tests/test_settings.py` / `test_config_sources.py` 分别断言。

### 必填凭据（6 项，缺失即退出码 2）

`AC_SFTP_HOST` / `AC_SFTP_USER` / `AC_SFTP_PASSWORD`、`AC_MODEL_BASE_URL` / `AC_MODEL_NAME` / `AC_MODEL_KEY`。
6 项取值与获取渠道 / 责任人由部署环境提供（占位：`<SFTP 凭据责任人>` / `<模型 API 凭据责任人>`）；仓库只在 `.env.example` 给出同名占位键，不提供真实取值。缺失时 `Settings.validate()` 抛 `ConfigurationError`，`cli.main()` 返回退出码 2。属外部依赖。

模型侧上游契约：`AC_MODEL_BASE_URL` 需为 OpenAI 兼容 `/v1/chat/completions` 完整地址（占位形态见 `.env.example`），请求为 `POST`，头 `Authorization: Bearer ${AC_MODEL_KEY}`，体含 `model` = `AC_MODEL_NAME`、`messages`（system / user 两条）、`temperature` = `AC_MODEL_TEMPERATURE`；`AC_MODEL_TIMEOUT_SECONDS` 作为 `aiohttp.ClientTimeout(total=...)`，每个批次复用一个 `ClientSession`。响应文本取 `choices[0].message.content`；`KeyError` / `IndexError` / `TypeError` / `ValueError` 记 ERROR 后降级为空串，超时与其它异常按 `AC_MODEL_MAX_RETRIES` 退避重试（`min(2 ** (attempt - 1), 8)` 秒），耗尽记 ERROR 后降级为空串。属外部依赖；生产取值与获取渠道 / 责任人仍沿用上文占位，仓库不提供真实取值。

### 全部可覆盖项

下表的「默认」列是 **frontline 业务线预设**取值；切到其它业务线时以各自 `SETTING_DEFAULTS` 为准。

| 分组 | 键 | 默认 | 说明 |
| --- | --- | --- | --- |
| 业务线 | `AC_PROFILE` | `frontline` | `frontline` / `suixiao` / `zhixiao`；切换后未显式设置的项采用该业务线预设 |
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
| SFTP | `AC_SFTP_PORT` | 22 | 端口 |
| 模型 | `AC_MODEL_TEMPERATURE` / `AC_MODEL_TIMEOUT_SECONDS` / `AC_MODEL_MAX_RETRIES` | 0 / 120 / 3 | 请求参数与超时、退避重试次数 |

`--cleanup-only` 与 `--check` 以 `strict=False` 校验，不要求外部凭据；其余模式严格校验 6 项凭据与全部取值范围。`--check` 只打印配置摘要，不创建目录、不做清理、不连外部服务。

取值范围与缺失行为：`validate()` 逐项限定 `AC_UPDATE_HOUR` 0~23、`AC_UPDATE_MINUTE` / `AC_UPDATE_SECOND` 0~59、`AC_UPDATE_DAY_OF_MONTH` 空或 1~31、`AC_DELAY_SECOND` ≥ 0、`AC_BATCH_SIZE` ≥ 1、`AC_INTERVAL_SECONDS` > 0、`AC_RETRY_TIMES` ≥ 0、`AC_RETENTION_DAYS` ≥ 1、`AC_MODEL_TIMEOUT_SECONDS` > 0、`AC_MODEL_MAX_RETRIES` ≥ 0、`AC_SFTP_PORT` 1~65535、`AC_TYPE_IDS` 不能为空；越界抛 `ConfigurationError`，`cli.main()` 返回退出码 2。除 6 项必填凭据外，环境变量为空或未设置时由 `_read_env()` 回落到「当前业务线预设 + `Settings` / `ModelSettings` / `SftpSettings` 的中性兜底」；`AC_LOCAL_INPUT_DIR` / `AC_LOCAL_OUTPUT_DIR` 相对值按 `PROJECT_ROOT` 解析，`AC_UPDATE_DAY_OF_MONTH` 空串解析为 `None`，`AC_TYPE_IDS` 按逗号切分为 `frozenset`。

SFTP 连接超时（连接 / banner / 认证 30s、信道 60s）是 `clients/sftp_client.py` 的固定常量，不占用新的环境变量。

### 业务线预设（AC_PROFILE）

`ai_comment/profiles/` 下三条业务线目录平级，各自在 `__init__.py::SETTING_DEFAULTS` 给出全部业务差异：`frontline`（原 ai_comment_frontline）、`suixiao`、`zhixiao`。`Settings` 的 dataclass 默认值只是平台中性兜底，不偏向任何一条业务线；同名 `AC_*` 环境变量仍是最高优先级。`--profile` 等价于设置 `AC_PROFILE` 且优先级最高。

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

切到 suixiao / zhixiao 请分别用 `.env.suixiao.example` / `.env.zhixiao.example`（只含开关与 6 项凭据）：`.env.example` 里显式写出的 frontline 值会遮蔽其它业务线预设。`Settings.validate()` 拒绝未知业务线名，CLI 返回退出码 2；`--check` 会打印当前业务线与示例输入 / 输出文件名。

---

## 5. 运行

### 直接运行（开发 / 补跑，Python >= 3.11）

```bash
pip install -e .                        # 或 pip install -r requirements.txt
cp .env.example .env && vi .env        # 填 6 项凭据

python -m ai_comment --check            # 配置自检，无副作用
python -m ai_comment                    # 常驻，每日调度时刻触发
python -m ai_comment --once 2025-12-21          # 立即跑一次完整流水线
python -m ai_comment --once 20251221 --spec 2   # 只跑第 2 步（评语生成）
python -m ai_comment --cleanup-only     # 只做保留期清理
AC_RETENTION_DRY_RUN=true python -m ai_comment --cleanup-only
python -m ai_comment --log-level DEBUG --env-file /path/to/.env
python -m ai_comment --no-env-file     # 完全忽略 .env

# 随销月度业务线（也可改用 cp .env.suixiao.example .env）
cp .env.suixiao.example .env && vi .env
python -m ai_comment --check --profile suixiao
python -m ai_comment --profile suixiao                  # 常驻，每月 2 日 00:00 唤起
python -m ai_comment --once 2025-12-01 --profile suixiao --spec 2

# 直销日度业务线
cp .env.zhixiao.example .env && vi .env
python -m ai_comment --check --profile zhixiao
python -m ai_comment --profile zhixiao                  # 常驻，每天 17:00 唤起
python -m ai_comment --once 2025-12-21 --profile zhixiao --spec 2

python -m unittest discover -s tests -v  # 全离线回归
```

`--once` 日期支持 `YYYY-MM-DD` / `YYYYMMDD` / `YYYYMMDD000000`；`--spec` 取值 1=`sftp_get`、2=`ai_comment`、3=`sftp_put`，仅在 `--once` 下有效。

**项目根 = 启动工作目录**：`.env` 与相对目录都按它解析。官方部署口径是容器挂载：`run.sh` 把整个项目挂到 `/app` 并以 `-w /app` 启动，源码、`.env`、`inbox/`、`output/` 都在宿主机；裸机请在项目根目录启动。安装到 site-packages 后从别处启动时，项目根即那个「别处」，不再是包目录。

### 容器

```bash
./run.sh                          # 默认 schedule，后台常驻每日调度
./run.sh schedule --profile suixiao   # 常驻随销月度调度（也可把 AC_PROFILE 写进 .env）
./run.sh schedule --profile zhixiao   # 常驻直销日度调度
./run.sh once 2025-12-21          # 立即跑一次（自动前台）
./run.sh once 2025-12-21 --spec 2
./run.sh once 2025-12-01 --profile suixiao --spec 2
./run.sh once 2025-12-21 --profile zhixiao --spec 2
./run.sh cleanup / test / shell / logs / stop / help
DETACH=0 ./run.sh schedule        # 前台实时日志
```

镜像只装依赖不含源码，固定容器名、后台不加 `--rm`（秒退留证）、启动自检、日志归档与轮转、`--restart unless-stopped`。构建与排障细节见 `how_to_run.txt`。

---

## 6. 数据契约

三条业务线各有一套契约，分别由 `profiles/<name>/` 持有；平台层只共用空值归一化口径，不规定列数。本节先给出 frontline 的 20 列契约。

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

随销月度业务线是**另一套数据契约**，与上面的 20 列不通用，由 `AC_PROFILE=suixiao` 切换：

输入 `F09277{YYYYMM}01000000.AVL`、输出 `WA0315{YYYYMM}01000000.csv`，均为 Tab 分隔、无表头、UTF-8；文件名内日期固定为当月 01 日，与批次触发日是几号无关。输入 4 列（工号 / 职级 / 星级 / 产能标签），输出 4 列（工号 / 星级 / 产能 / 评语），顺序唯一定义在 `profiles/suixiao/contract.py::SX_OUTPUT_FIELDS`，`SxQaOutput.__str__` 直接遍历它。

真实 AVL 的字段取值（已核对 `head -10`）：工号为短标识串；职级为 `0` / `中级` / `高级`；星级为 `无星` / `三星` / `四星` / `五星`；产能标签为「低产 / 高产」×「低销 / 高销」的四字组合，如 `低产低销`、`高产高销`。职级列只参与输入绑定，不出现在输出中；`0` 是普通取值而非空值记号，不做归一化。

`SxQaInput` 由星级与产能标签拼出 `skill_tag`（`营装维服评价星级: X; 劳效: XX型; 销售能力: XX`），其中 `XX` 由产能标签按 `[:2]` / `[2:]` 切出，例如 `低产高销` → `劳效: 低产型; 销售能力: 高销`，与 sx01 评价准则中的「劳效」「销售能力」两项一一对应；系统提示词要求模型返回 `{"performance_review_comments": "..."}`，评语列就是该字段的**纯文本**，不是三段式 JSON。`SxQaOutput.parse` 沿用原项目的宽松 JSON 解析口径（剥 `<think>`、剥 ```json 代码块、中文引号归一、值内多余引号清洗），解析失败降级为空串而不是抛异常，保证写出结构完整的行。空值归一化仍复用平台公共 `contract/normalize.py::normalize_null`，pandas 默认 NA 解析同样关闭，输出不会出现 `nan`。

`io_samples/suixiao/` 下两份 4 列样例共 10 行：**输入字段形态取自真实 `F0927720261201000000.AVL` 的 `head -10`，输出评语为按 sx01 准则离线构造的对照文本，非生产全量取值**；文件名与 `--check --profile suixiao` 打印的当月示例一致。`tests/test_suixiao_profile.py` 逐行核验样例的取值集合、逐行透传关系、`skill_tag` 拼装，并用注入的假模型客户端把样例喂进流水线跑通「AVL 输入 → WA0315 明细」全链路。

### zhixiao 业务线的 3→4 列契约

直销日度业务线是**第三套数据契约**，与 20 列、随销 4 列都不通用，由 `AC_PROFILE=zhixiao` 切换：

输入 `F09276{YYYYMMDD}000000.AVL`、输出 `WA0314{YYYYMMDD}000000.csv`，均为 Tab 分隔、无表头、UTF-8；时间戳按**日**生成（与 frontline 共用平台层 `profiles.day_based_inner_time_str`），不像 suixiao 固定当月 01 日。**输入 3 列**：工号 / 员工产能 `cn_type` / 员工画像 `wt_type`；**输出 4 列** = 工号 / 员工产能 / 员工画像 / 评语（下游按位置解析，顺序唯一定义在 `profiles/zhixiao/contract.py::ZX_OUTPUT_FIELDS`）。`ZxQaInput` 保留 `*extra` 只为兼容原项目 `QaInput(*row[1:])` 写法，真实文件没有第 4 列。

真实 AVL 的字段取值（已核对 `head -10 F0927620261223000000.AVL`）：工号为短标识串，如 `c52xy01b`、`aa2adabQ`；员工产能为 `高产能人员` / `低产能人员`；员工画像为 `强外拓型` / `波动型` / `潜力型` / `边缘型`。注意真实值带「人员」「型」后缀，与 zx01 系统提示词准则里「员工产能分高中低三档」「强外拓型人员」等表述**不是同一字符串**；契约只做原样透传，不做映射或裁剪，用户提示词渲染出的就是 `员工产能: 高产能人员` 这类原文。

zx01 系统提示词给出两端口径：**员工产能**分高 / 中 / 低三档；**员工画像**四类——强外拓型（连续两月围栏内产能 ≥5）、潜力型（上月 <5、本月 ≥5）、波动型（上月 ≥5、本月 <5）、边缘型（连续两月为 0）。用户提示词模板把 `$cn_type` / `$wt_type` 渲染成「员工产能 / 员工画像」两行，模型返回 `{"performance_review_comments": "..."}`，评语列即该字段的**纯文本**。

与 suixiao 一样，`ZxQaOutput.parse` 复用 `profiles/suixiao/contract.py::extract_comment_payload`（两个原仓库的 `tools/utils.py` 完全相同，宽松解析口径一致），解析失败降级为空串；空值归一化复用平台公共 `contract/normalize.py::normalize_null`，pandas 默认 NA 解析关闭，输出不会出现 `nan`。

`io_samples/zhixiao/` 下两份样例共 10 行：**输入 3 列字段形态取自真实 `F0927620261223000000.AVL` 的 `head -10`，输出 4 列评语为按 zx01 准则离线构造的对照文本，非生产全量取值**。按日命名的 `--check --profile zhixiao` 打印的是运行当天日期，样例文件名取图中日期、不随当天浮动，两者不要求恒等。`tests/test_zhixiao_profile.py` 核验样例取值集合、逐行透传关系与流水线全链路消费。

## 7. 核心机制

- **静态提示词注册**：平台 `prompts/` 只提供 `PromptPackage` / `PromptRegistry` 抽象，不持有业务注册实例；`profiles/frontline/prompts.py` 静态构造 ai01 / ai02 并注册到本业务线私有的注册中心，无 `pkgutil` 扫描、无按文件路径 `exec_module`。`RatingRules` 驱动评级代码并填入系统提示词中的阈值数字，其余文案冻结不动；新增一类人员只需在业务线内给出新阈值并注册。
- **配置贯通**：`cli.main()` 校验后显式下传 `Settings`；`transport_config()` 生成任务字典；`make_model_api(config)` 由运行时配置构造批次级 `ModelClient`，复用一个 `aiohttp` 会话并按 `AC_MODEL_MAX_RETRIES` 退避重试，结构异常降级为空串、重试耗尽记 ERROR 后降级。
- **原子写与行数校验**：输入用 `atomic_io.atomic_download` 先写 `.part` 再 `os.replace`；输出用 `atomic_text_write` 先写 `WA0285....csv.part`，校验「应处理行数 == 实际写出行数」后替换；异常删除 `.part` 并上抛，`sftp_put` 拒绝回传缺失或空结果。
- **失败可观测**：任务异常由调度器转 `BatchFailedError`，`schedule_at` 记录后上抛，CLI 返回 3 并打印 traceback；容器 `--restart unless-stopped` 负责拉起。
- **双重互斥与超期兜底**：进程内 `asyncio.Lock` 防同进程重叠；`runtime/lock.py` 的 `fcntl` 锁防跨进程/跨容器并发（锁文件 `output/.batch.lock`）。`asyncio.wait_for` 上限 = 等待触发 + `AC_INTERVAL_SECONDS × AC_RETRY_TIMES` + 余量，并保证不侵占下一次唤起。
- **网络超时**：`clients/sftp_client.py` 为连接、banner、认证与信道设置超时，避免同步调用挂起吃满整段超期预算；同步调用仍走 `asyncio.to_thread`。
- **保留期清理**：`runtime/retention.py` 按文件名内 8 位日期（不依赖 mtime）判断过期，正则由命名契约动态生成；`.part/.tmp` 残留默认只清理超过 1 小时的，避免误删活跃半成品；`AC_RETENTION_DRY_RUN=true` 只列清单。启动前、常驻每次批次结束后各自动执行一次。
- **降级与容错**：frontline 的 `QaOutputBase.parse` 对空或结构不符的模型结果仍产出合法三段 JSON（内容为空串）；`get_pre_comment` 评级解析异常时降级为空串；另两条业务线的评语解析失败降级为空串。

---

## 8. 测试

`tests/` 共 14 个文件、136 项，标准库 `unittest`，**全离线、不连任何外部服务**（`aiohttp` / `paramiko` 惰性导入）：

```bash
python -m unittest discover -s tests -v
# 或 ./run.sh test
```

覆盖：配置声明表与校验、默认值单源、`.env` 解析与优先级、20 列数据契约与渲染顺序、路径工厂、静态提示词注册与阈值表、提示词文案哈希锁定、三段式评语解析、顺序调度器、CLI 参数互斥与退出码契约、`--check` 无副作用、保留期 dry-run / 真实清理 / 活跃残留保护 / 自定义命名契约、统一日志格式、跨进程锁、SFTP 超时参数、原子下载与原子写、常驻每日清理。其中 `test_pipeline.py` 注入假模型客户端，跑通「输入 → 评语 → WA0285 明细」全链路并核验 20 列、三段 JSON、空值归一化与输入缺失上抛。哈希锁定对象为两份系统提示词与用户提示词模板；`sys_prompt` 中「营业员」出现 3 次且不含「店总」，角色名词为「营业员」。

`test_suixiao_profile.py`（33 项）另覆盖：业务线选择与未知名拒绝、预设与 `AC_*` 覆盖优先级、月度文件名与调度周期、输入 / 输出后缀、sx01 静态提示词包隔离、`skill_tag` 渲染、4 列契约与宽松评语解析降级、真实形态样例的取值集合 / 逐行透传 / 全链路消费、AVL → WA0315 全链路、`.AVL` 产物的保留期清理、CLI `--profile` 与退出码。

`test_zhixiao_profile.py`（30 项）另覆盖：三业务线注册表与既有预设不变、zhixiao 预设与 `AC_*` 覆盖、按日文件名与 AVL → csv 后缀、zx01 静态提示词包隔离与产能 / 画像渲染、输入 3 列 → 输出 4 列契约（构造层多余参数兼容）、宽松评语解析降级、真实形态样例取值集合 / 逐行透传 / 全链路消费、`.AVL` 产物清理、CLI `--profile` 与退出码。

可判定的成功信号：`python -m ai_comment --check` 打印「配置自检通过：调度 …，批次 …，输入 …，输出 …，示例时间戳 …」后返回 0，不创建目录、不做清理、不连外部服务；`python -m unittest discover -s tests -v` 14 个 `test_*.py`、136 项全离线通过；批次执行时调度器按 `sftp_get` → `ai_comment` → `sftp_put` 顺序打印「任务完成」并以「批次 {YYYY-MM-DD} 执行完成：成功 3」结束，`sftp_put` 打印「传输 … 完成」，CLI 最终返回退出码 0；退出码 2 为配置错、3 为运行失败（带 traceback）。

---

## 9. 审阅提示与工程边界

- **时区敏感**：文件名日期、触发时间、等待秒数都基于 `datetime.now()`；容器固定 `TZ=Asia/Shanghai`，裸机运行务必保持一致。
- **平台与并发基线**：跨进程互斥依赖 `fcntl`（`runtime/lock.py`）；非 Linux/glibc 平台 `fcntl` 导入失败时 `acquire()` 返回 `None`，跨进程锁退化为无锁，进程内 `asyncio.Lock` 仍防同进程重叠；容器镜像固定 `python:3.12-slim`，包要求 `requires-python >= 3.11`（`string.Template.get_identifiers`）。
- **版本基线**：当前版本 `0.7.0`（`pyproject.toml` 的 `version` 与 `ai_comment/__init__.py` 的 `__version__`）；版本变更与整改历史不另设文件，以本 README 与 `tests/` 断言为准。
- **输出无表头**：下游按 20 列定长位置解析，字段顺序不可调整；frontline 契约常量的顺序由 `test_frontline_contract.py` 严格断言。
- **异常策略**：批次失败会以退出码 3 与 traceback 暴露；如需告警，可在 `run.sh` 或容器编排层监听非零退出与 `RestartCount`。
- **依赖上界**：`requirements.txt` 固定主版本上界，避免构建时拉到跨大版本依赖；升级需先跑离线回归。
- **镜像责任人**：仓库提供 `Dockerfile` 但不含可直接 `docker load` 的镜像包，须按 `how_to_run.txt` 第 5 节自行构建或由部署环境提供，责任人为部署方。

---

## 10. 参考材料

- 平台提示词抽象：`ai_comment/prompts/base.py`、`registry.py`；公共空值口径：`ai_comment/contract/normalize.py`。
- frontline 业务线契约与预设：`ai_comment/profiles/frontline/`、`io_samples/frontline/`。
- 随销业务线契约与预设：`ai_comment/profiles/suixiao/`、`io_samples/suixiao/`。
- 直销业务线契约与预设：`ai_comment/profiles/zhixiao/`、`io_samples/zhixiao/`。

## 11. 随销业务线融合说明（0.5.0）

`ai_comment_suixiao` 的业务逻辑完整但未工程化：硬编码配置与凭据、`sys.path` hack、按路径动态导入提示词、逐条新建模型会话、任务异常被装饰器吞掉、调度器 `create_task` 不等待、无锁无清理、输出先写表头再删。两侧业务差异集中在**命名契约、数据契约、提示词、调度与默认配置**五处，因此没有把它的目录结构搬进来，而是以并列业务线 `suixiao` 接入：差异放进 `ai_comment/profiles/suixiao/`，与当时的 `daily`（现 `frontline`）共用 `config / clients / pipeline / runtime / cli` 全部工程化能力。

**原 daily（现 frontline）业务线的代码路径、默认行为与 73 项既有断言保持零改动**；0.5.0 新增 29 项、按真实 AVL 修订样例后增至 33 项，当时共 106 项（0.6.0 融入 zhixiao 后共 136 项）。

| 原 `ai_comment_suixiao` | 融合后 |
| --- | --- |
| `config.py` 的非敏感情项 | `profiles/suixiao/__init__.py::SETTING_DEFAULTS`（业务线预设）+ `Settings` / `AC_*` 覆盖 |
| `config.py` 的 SFTP / 模型 / MySQL 明文凭据 | 不迁入；统一走 `.env` 的 6 项必填凭据与 `Settings.validate()` |
| `main.py` / `spec_run_once.py` | `python -m ai_comment`、`--once DATE --spec N`、`--profile`；`run.sh` 各模式 |
| `tasks/sftp_service.py` | `pipeline/fetch.py` + `upload.py` + `clients/sftp_client.py`（连接/信道超时、`.part` 原子下载、回传前非空校验） |
| `tools/scheduler.py` | `runtime/scheduler.py`（顺序调度、`schedule_at` 支持月内指定日）+ `runtime/lock.py`（双重互斥） |
| `tools/model_conn.py` | `clients/model_client.py`（批次级会话复用、退避重试、超时与结构异常降级） |
| `tools/utils.py::json_output_format` | `profiles/suixiao/contract.py::extract_comment_payload`（宽松 JSON 解析口径不变） |
| `prompts/__init__.py` 的 pkgutil 扫描 + `abs_import` | `profiles/suixiao/__init__.py` 静态构造 `PromptPackage` 并注册到独立 `PromptRegistry` |
| `prompts/sx01/prompt.py` | 文案迁入 `profiles/suixiao/text.py`，`QaInput` / `QaOutput` 迁入 `contract.py`（一字不改） |
| `tools/_template.py` | 标准库 `string.Template`（项目要求 Python >= 3.11） |
| `tasks/suixiao.py` 的写出流程 | `pipeline/generate.py`（无表头直写 `atomic_text_write`、行数校验、空值归一化） |

**未迁移**：`mysql_config`（业务链路从未使用，DB 导入在 `tools/__init__.py` 中已注释）、`tools/xlsx2csv.py`（一次性 Excel 转 CSV 脚本）、`tools/de_phone.py`（号码脱敏，sx01 链路未调用）、`test.py`（打印 `prompt_args` 的临时脚本）、`.idea/` IDE 配置。`AC_*` 键仍可覆盖任一预设项，故这些脚本日后需要时可在工程化框架内补回。

**凭据风险提醒**：原 `ai_comment_suixiao/config.py` 以明文提交了 SFTP 密码、模型 API Key 与 MySQL 口令。融合产物不包含任何真实取值（模板只有占位符），但旧仓库的历史提交仍可读取，建议尽快轮换上述凭据并清理旧仓库历史。

**验收口径**：`python -m unittest discover -s tests -v` 136 项全离线通过；`python -m ai_comment --check` 与 `--check --profile suixiao` 分别打印 frontline / suixiao 的调度、批次、目录与示例文件名；`tests/test_suixiao_profile.py` 用假模型客户端跑通「`F09277....AVL` → `WA0315....csv`」4 列全链路。

## 12. 直销业务线融合说明（0.6.0）

`ai_comment_zhixiao` 与 `ai_comment_suixiao` 是同族项目：目录结构、调度器、模型连接、SFTP 服务、宽松 JSON 解析、工具类逐文件相同，差异只在 `config.py` 的预设、`tasks/zhixiao.py` 的时间戳规则、`prompts/zx01/prompt.py` 的提示词与 `prompts/base_template/base_qa_io.py` 的字段。因此沿用第 11 节已经验证过的**并列业务线**方案接入，没有新增分层、没有改动 `cli / runtime / pipeline / clients / config` 的既有行为，只在 `profiles/` 注册第三个 Profile。

| 与原项目的对应 | 融合后 |
| --- | --- |
| `config.py` 非敏感情项（每天 17:00、F09276 → WA0314、600×120、目录） | `profiles/zhixiao/__init__.py::SETTING_DEFAULTS`，同名 `AC_*` 可覆盖 |
| `config.py` 的 SFTP / 模型 / MySQL 明文凭据 | 不迁入；统一走 `.env` 的 6 项必填凭据；`.env.zhixiao.example` 只含占位符 |
| `prompts/zx01/prompt.py` | 文案原样迁入 `profiles/zhixiao/text.py`；`PromptPackage` 静态注册到独立 `PromptRegistry`，不再 pkgutil 扫描 / `abs_import` |
| `prompts/base_template/base_qa_io.py` | `profiles/zhixiao/contract.py`（`ZxQaInput` / `ZxQaOutput`、输入 3 列 / 输出 4 列顺序常量） |
| `tools/utils.py::json_output_format` | 两个原仓库此文件完全相同，故复用 `profiles/suixiao/contract.py::extract_comment_payload` |
| `tasks/zhixiao.py` 的按日时间戳与写出流程 | `profiles.day_based_inner_time_str`（与 frontline 共用）+ `pipeline/generate.py`（原子写、行数校验、空值归一化） |
| `main.py` / `spec_run_once.py` / `tasks/sftp_service.py` / `tools/scheduler.py` / `tools/model_conn.py` | 分别由 `cli`、`pipeline/fetch.py` + `upload.py`、`runtime/scheduler.py` + `lock.py`、`clients/model_client.py` 承接 |

**未迁移**（与 suixiao 同口径）：`mysql_config`、`tools/xlsx2csv.py`、`tools/de_phone.py`、`test.py`、`.idea/`，以及 `tools/_template.py`（改用标准库 `string.Template`）。

**凭据风险提醒**：原 `ai_comment_zhixiao/config.py` 同样以明文提交了 SFTP 密码、模型 API Key 与 MySQL 口令，且 `MODEL_KEY` 与 suixiao 仓库中的不同。融合产物不含任何真实取值，但旧仓库历史仍可读取，建议与 suixiao 一并轮换凭据、清理历史。

**验收口径**：`python -m unittest discover -s tests -v` 136 项全离线通过；`--check --profile zhixiao` 打印每日 17:00 调度、F09276.AVL → WA0314.csv 示例文件名；`tests/test_zhixiao_profile.py`（30 项）用假模型客户端跑通「`F09276...AVL`（3 列） → `WA0314...csv`（4 列）」全链路，并核验样例取值集合、逐行透传与 `.AVL` 产物清理。既有 frontline / suixiao 断言仅同步了一处注册表数量断言（两条 → 三条），业务行为零改动。

## 13. 结构重构说明（0.7.0）

原结构里 `daily` 的 20 列契约、ai01/ai02 提示词、三段式渲染和默认配置散落在平台层
（`contract/`、`prompts/`、`Settings` 字段默认值），而 `suixiao` / `zhixiao` 全在
`profiles/<name>/` 下，看起来像「一条主线 + 两条附属业务线」。本轮把三者拉平：

| 重构前 | 重构后 |
| --- | --- |
| 业务线名 `daily` | `frontline`（对应原仓库 ai_comment / ai_comment_frontline） |
| `contract/columns.py`（20 列）、`contract/render.py`（三段式） | `profiles/frontline/columns.py`、`render.py` |
| `prompts/text.py`、`prompts/ai01/`、`prompts/ai02/` | `profiles/frontline/text.py`、`prompts.py` |
| `prompts/base.py` 同时放公共抽象与 frontline 评级逻辑 | 平台 `prompts/base.py` 只留 `PromptPackage`；`RatingRules` / `QaInputBase` 迁到 `profiles/frontline/base.py` |
| 全局 `prompts.prompt_registry` 单例 | 平台 `prompts/registry.py` 只留 `PromptRegistry` 类；每条业务线各自构造并注册 |
| `Settings` 字段默认值 = daily 业务全套默认 | 字段改为平台中性兜底；三条业务线各自用 `SETTING_DEFAULTS` 给全业务差异 |
| `Settings.file_inner_time_str` 静态方法 | `profiles.day_based_inner_time_str` 公共工具，frontline / zhixiao 共用 |
| `io_samples/` 根目录放 daily 样例 | 下沉到 `io_samples/frontline/`，与另两条业务线平级 |
| `tests/test_contracts.py` / `test_render.py` / `test_prompts.py` | `test_frontline_contract.py` / `test_frontline_render.py` / `test_frontline_prompts.py` |
| `cli.run_daily` / `_DAILY_LOCK` / `DAILY_CYCLE_SECONDS` | `cli.run_scheduled` / `_SCHEDULE_LOCK` / `SCHEDULE_CYCLE_SECONDS`（常驻调度不限于按日业务） |

`get_profile()` 现在对三条业务线走完全相同的 `build_profile()` 分发路径，平台各层
不含任何业务线专属契约、提示词文案或注册实例；顶层包名 `ai_comment` 保留为平台/工程名，
`python -m ai_comment`、`run.sh`、镜像与依赖入口均不变。

行为不变项：frontline 的调度 17:55、F09219 → WA0285 命名、20 列契约、ai01/ai02 阈值、
系统提示词与用户模板哈希、三段式 JSON、空值归一化与退出码；suixiao / zhixiao 的既有预设与
样例也零改动。**136 项离线回归全绿**（仅同步了构造路径与命名断言），依赖与镜像不变。
