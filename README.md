# ai_comment

营业厅人员 **AI 绩效评语生成** 的每日批处理服务。

一句话链路：SFTP 当天唯一 `F09219` 文件 → 逐条大模型生成三段式评语 → `WA0285` 明细并立即回传。触发时间由 `AC_UPDATE_HOUR:AC_UPDATE_MINUTE` + `AC_DELAY_SECOND` 决定（默认 17:55 唤起、18:00 触发）。

> **工程化说明**：本版参照同组织项目 [86_reject_reason](https://github.com/yangyu00/86_reject_reason) 的工程实践重构骨架（配置外置、包化导入、统一日志、统一 CLI、依赖声明、容器化、离线测试、样例契约、保留期清理、凭据不入库）。业务逻辑与数据契约保持不变；参考项目里的 checkpoint / 抢占 / 查询 API / TPM 限流等机制**未照搬**，理由见第 9 节。

---

## 1. 工程化现状总览

| 项 | 现状 |
| --- | --- |
| 配置 | `settings.py` 声明表统一读 `AC_*`；`cli.main()` 校验后 `use_settings()` 注入唯一实例；`transport_config()` 只含任务侧实际读取的键（含已解析好的四个路径） |
| 依赖 | `requirements.txt` 为唯一事实源，`pyproject.toml` 用动态依赖读取它；容器镜像只装依赖 |
| 包结构 | 全部 `ai_comment.*` 绝对包导入，无 `sys.path` hack；`__init__.py` / `__main__.py` 齐全 |
| 兼容层 | `config.py` 改为惰性投影，仅在旧脚本显式访问字典时由当前 `Settings` 生成，导入不触发配置加载 |
| 日志 | `logging_conf.py` 全项目唯一格式定义处，异常路径输出完整 traceback |
| 入口 | `python -m ai_comment` 统一 CLI（`--once` / `--spec` / `--cleanup-only` / `--check` / `--log-level` / `--env-file` / `--no-env-file`）；退出码 0 成功、2 配置错、3 运行失败 |
| .env 加载 | `dotenv.py`（标准库，支持注释 / export / 引号，进程环境变量优先，不打印值） |
| 容器 | `Dockerfile`（python:3.12-slim + tzdata + 非 root + `TZ=Asia/Shanghai`）、`run.sh`、`how_to_run.txt`；**官方部署口径为挂载整个项目到 `/app`** |
| 一键脚本 | `run.sh`：`schedule/once/cleanup/test/shell/logs/stop/help`，DETACH、启动自检、日志归档与轮转、restart policy |
| 测试 | `tests/` 10 个文件 43 项全离线 unittest，含注入假模型客户端的全链路回归 |
| 样例契约 | `io_samples/` 输入输出对照样例；`models.py` 固定 20 列契约常量 |
| 磁盘有界 | `retention.py` 按文件名日期清理过期产物与 `.part/.tmp` 残留（规则随命名契约参数化）；启动前自动执行，容器日志另有轮转 |
| 失败可观测 | 任务异常上抛 → `BatchFailedError` → CLI 非零退出码 + traceback；结果行数校验、原子写、批次互斥与超期兜底 |
| 凭据安全 | 源码零明文；必填缺失以退出码 2 显式报错，不静默启动 |

---

## 2. 它做什么

输入是一行一个人员/厅店的产能与同类型厅排名数据，输出同样是一行一条记录，仅把「评语」列换成如下 JSON 字符串：

```json
{"title1": "能力定位", "content1": "...", "title2": "关键数据", "content2": "...", "title3": "训练建议", "content3": "..."}
```

评级口径内置在 `ai_comment/prompts/ai01/prompt.py`（营业员）与 `ai02/prompt.py`（单厅/多厅店总）的 `QaInput` 中：以**同类型厅**（旗舰厅 / 标准厅 / 社区厅 / 乡镇厅）内排名百分比为基准，分别评定销售能力（等效产能）、转型能力（外拓、触点转化、邀约）和服务能力（平均受理时长），再由模型基于「优势—短板」矛盾生成定位与改进建议。两套口径差异在阈值：ai01 销售 30/50/90、转型 30/70；ai02 销售 30/50/80、转型 30/80。

### 处理流水线

`cli.run_pipeline()` 用 `SequentialTaskScheduler` 把三个异步任务串成一个批次，任一任务失败即中止该批次并上抛：

| 顺序 | 任务 | 职责 |
| --- | --- | --- |
| 1 | `tasks/sftp_service.py::sftp_get` | 等待到触发时间后，按 `AC_INTERVAL_SECONDS` 间隔、`AC_RETRY_TIMES` 次重试拉取远端输入文件；耗尽即抛 `SftpFetchError` |
| 2 | `tasks/ai_comment.py::ai_comment` | 分块读取输入、构造提示词、批次级复用模型会话并发调用、解析并原子写出结果 CSV |
| 3 | `tasks/sftp_service.py::sftp_put` | 校验结果文件存在且非空后回传；失败即抛 `SftpUploadError` |

常驻模式下 `@schedule_at` 每天在调度时刻唤起批次创建，批次 `trigger_time` = 当天调度时刻 + `AC_DELAY_SECOND`；到达触发时间前的等待由 `sftp_get` 内部完成。所有同步 IO（paramiko、保留期清理）都走 `asyncio.to_thread`，不阻塞事件循环。

---

## 3. 目录结构

```
.
├── pyproject.toml / requirements.txt   # 后者为依赖唯一事实源；pandas / aiohttp / paramiko
├── .env.example                        # 全部可覆盖项占位模板
├── .gitignore / .dockerignore           # 忽略 .env、inbox/、output/、日志与 .part/.tmp 等
├── README.md / how_to_run.txt          # 架构与数据契约 / 容器运行说明
├── CHANGELOG.md                        # 版本变更与整改记录
├── Dockerfile / run.sh                 # 运行时镜像 / 一键启动脚本
├── io_samples/                         # 输入 / 输出对照样例（20 列 TSV）
│   ├── F0921920251221000000.csv
│   └── WA028520251221000000.csv
├── inbox/                              # SFTP 拉回的当天输入（运行期生成，已忽略）
├── output/                             # 唯一输出目录（运行期生成，已忽略）
├── tests/                              # 10 个文件、43 项全离线 unittest
├── ai_comment/                         # 可安装 Python 包
│   ├── __main__.py / cli.py             # 统一入口、参数解析、配置注入与退出码
│   ├── settings.py / dotenv.py          # 集中配置 + 标准库 .env 加载
│   ├── models.py / logging_conf.py      # 数据契约 / 统一日志格式
│   ├── config.py                        # 遗留字典惰性兼容层
│   ├── retention.py                    # 保留期清理（规则参数化）
│   ├── prompts/                         # 注册中心、base_template、ai01（营业员）、ai02（店总）
│   ├── tasks/                           # ai_comment.py / sftp_service.py
│   └── tools/                           # scheduler / model_conn / utils
```

原有两层 `.idea/` IDE 配置已从仓库移除，`.gitignore` 仍保留忽略规则以防再次提交。

依赖方向：`cli` → `tasks` → `tools` / `prompts` → `settings` / `models`。`prompts` 反向依赖 `tools` 中的文本模板与动态导入工具（`string.Template` 已由标准库提供，`utils.abs_import` 用于加载 `prompt.py`）；外部 IO 只集中在 `tools/model_conn.py` 与 `tasks/sftp_service.py`，便于测试注入假客户端。

---

## 4. 配置（唯一事实源 `Settings`）

启动顺序固定为 `configure_logging → apply_env_file → Settings.from_env → validate → use_settings`。进程环境变量优先于 `.env`；`.env` 只在启动时读一次；日志只打印键名不打印值。校验通过后注入的实例是全链路唯一配置来源，任务侧不再自行读取环境变量或全局单例。

### 必填凭据（6 项，缺失即退出码 2）

`AC_SFTP_HOST` / `AC_SFTP_USER` / `AC_SFTP_PASSWORD`、`AC_MODEL_BASE_URL` / `AC_MODEL_NAME` / `AC_MODEL_KEY`。

### 全部可覆盖项

| 分组 | 键 | 默认 | 说明 |
| --- | --- | --- | --- |
| 调度 | `AC_UPDATE_HOUR` / `AC_UPDATE_MINUTE` / `AC_UPDATE_SECOND` | 17 / 55 / 0 | 每日唤起时刻 |
| 调度 | `AC_UPDATE_DAY_OF_MONTH` | 空 | 空=每天；1–31=每月特定日 |
| 调度 | `AC_DELAY_SECOND` | 300 | 批次触发时间 = 调度时刻 + 本值 |
| 业务 | `AC_TYPE_IDS` | `1,2,3` | 允许处理的身份标识，逗号分隔；不在其中的行跳过并记日志 |
| 业务 | `AC_BATCH_SIZE` | 12 | 模型并发分块行数 |
| 命名 | `AC_INPUT_PREFIX` / `AC_OUTPUT_PREFIX_CSV` / `AC_FILE_MAIN_SUFFIX` | F09219 / WA0285 / csv | 下游按位置解析，勿随意改；清理规则自动跟随 |
| 目录 | `AC_LOCAL_INPUT_DIR` / `AC_LOCAL_OUTPUT_DIR` | `inbox` / `output` | 相对路径按项目根解析 |
| 目录 | `AC_REMOTE_INPUT_DIR` / `AC_REMOTE_OUTPUT_DIR` | `/ftpdata2/data_reverse/wangsi/app_file` / `/bassgpfs2/data_reverse/wangsi` | 远端取数 / 回传目录 |
| 取数 | `AC_INTERVAL_SECONDS` / `AC_RETRY_TIMES` | 600 / 120 | 轮询间隔与重试次数；乘积也是常驻批次的超期兜底 |
| 清理 | `AC_RETENTION_DAYS` / `AC_RETENTION_DRY_RUN` | 30 / false | 本地产物保留期与演练开关 |
| SFTP | `AC_SFTP_PORT` | 22 | 端口 |
| 模型 | `AC_MODEL_TEMPERATURE` / `AC_MODEL_TIMEOUT_SECONDS` / `AC_MODEL_MAX_RETRIES` | 0 / 120 / 3 | 请求参数与超时、退避重试次数 |

`--cleanup-only` 与 `--check` 以 `strict=False` 校验，不要求外部凭据；其余模式严格校验 6 项凭据与全部取值范围。`--check` 只打印配置摘要，不创建目录、不做清理、不连外部服务。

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
python -m unittest discover -s tests -v  # 全离线回归
```

`--once` 日期支持 `YYYY-MM-DD` / `YYYYMMDD` / `YYYYMMDD000000`；`--spec` 取值 1=`sftp_get`、2=`ai_comment`、3=`sftp_put`，仅在 `--once` 下有效。

**官方部署口径是容器挂载**：`run.sh` 把整个项目挂到 `/app`，`python -m ai_comment` 通过工作目录导入本地包；`PROJECT_ROOT` 由 `settings.py` 相对自身定位。普通 `pip install .`（非 editable）安装到 site-packages 后，`.env` 与相对目录会错位，不建议用于生产部署。

### 容器

```bash
./run.sh                          # 默认 schedule，后台常驻每日调度
./run.sh once 2025-12-21          # 立即跑一次（自动前台）
./run.sh once 2025-12-21 --spec 2
./run.sh cleanup / test / shell / logs / stop / help
DETACH=0 ./run.sh schedule        # 前台实时日志
```

镜像只装依赖不含源码，固定容器名、后台不加 `--rm`（秒退留证）、启动自检、`--restart unless-stopped`、容器 json-file 日志轮转、`output/run.log` 归档与裁剪。构建与排障细节见 `how_to_run.txt`。

---

## 6. 数据契约

输入 / 输出均为 **Tab 分隔、无表头、UTF-8、固定 20 列** 的 TSV，后缀是 `.csv`，不要按逗号解析。列顺序唯一定义在 `models.py::OUTPUT_FIELDS`（`INPUT_COLUMNS` / `OUTPUT_COLUMNS` 同序），`QaOutputBase.__str__` 直接遍历该常量：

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

空值记号 `\N` / `NULL` / `null` 归一化为 `""`（`models.normalize_null`）。文件命名由 `Settings` 路径工厂统一生成：`F09219{YYYYMMDD}000000.csv` → `WA0285{YYYYMMDD}000000.csv`，`transport_config()` 把四个已解析路径下发给任务，任务侧不再拼接文件名。`io_samples/` 两份样例与 `tests/test_contracts.py`、`test_pipeline.py` 逐段核验列数、无表头、透传字段、渲染顺序与三段 JSON。

---

## 7. 核心机制

- **包化与提示词注册**：`prompts/__init__.py` 扫描并导入所有 `ai*` 子包，子包通过 `PromptObjectGen(__file__)` 动态加载同目录 `prompt.py` 并注册 `type_ids`。新增一类人员只需复制 `ai01/`，设置新 `type_ids`、评级阈值与提示词，并把标识加入 `AC_TYPE_IDS`。三段式解析与 20 列渲染统一在 `QaOutputBase`，子类只保留 `QaInput` 的评级差异。
- **统一日志**：`logging_conf.configure_logging()` 是全项目唯一格式定义处，`%(asctime)s %(levelname)s [%(name)s] %(message)s`；`--log-level` 控制级别，运行失败输出完整 traceback。
- **配置贯通**：`cli.main()` 校验后 `use_settings(settings)` 注入；`make_model_api(config)` 由运行时配置构造批次级 `ModelClient`，复用一个 `aiohttp` 会话并按 `AC_MODEL_MAX_RETRIES` 退避重试，结构异常降级为空串、重试耗尽记 ERROR 后降级。
- **原子写与行数校验**：先写 `output/WA0285....csv.part`，校验「应处理行数 == 实际写出行数」后 `os.replace` 成正式文件；异常删除 `.part` 并上抛，`sftp_put` 拒绝回传缺失或空结果。
- **失败可观测**：任务异常由 `async_error_handler(reraise=True)` 上抛，调度器转 `BatchFailedError`，`schedule_at` 记录后上抛，CLI 返回 3 并打印 traceback；容器 `--restart unless-stopped` 负责拉起。
- **批次互斥与超期兜底**：常驻模式用进程内锁避免跨日重叠；`asyncio.wait_for` 以 `AC_INTERVAL_SECONDS × AC_RETRY_TIMES` 为上限，超时同样转为非零退出码。
- **保留期清理**：`retention.cleanup()` 按文件名内 8 位日期（不依赖 mtime）判断过期，正则由当前命名契约动态生成；清理 `inbox/` / `output/` 中命中契约的产物与 `.part/.tmp` 残留；`AC_RETENTION_DRY_RUN=true` 只列清单。常驻与单次启动前由 `cli.run` 自动执行一次。
- **降级与容错**：`utils.py` 从非规范文本容错提取 JSON、去除 `<think>` 段；`QaOutputBase.parse` 对空模型结果仍产出合法三段 JSON（内容为空串）。

---

## 8. 测试

`tests/` 共 10 个文件、43 项，标准库 `unittest`，**全离线、不连任何外部服务**（`aiohttp` / `paramiko` 惰性导入，缺包也能跑）：

```bash
python -m unittest discover -s tests -v
# 或 ./run.sh test
```

覆盖：配置声明表与校验、`.env` 解析与优先级、20 列数据契约与渲染顺序、路径工厂、提示词注册与评级纯函数、三段式评语解析、JSON 容错、顺序调度器（顺序执行 / 失败上抛 / 可等待启动）、CLI 参数互斥与退出码契约、`--check` 无副作用、保留期 dry-run / 真实清理 / 自定义命名契约、统一日志格式。其中 `test_pipeline.py` 注入假模型客户端，跑通「输入 → 评语 → WA0285 明细」全链路并核验 20 列、三段 JSON、原子写与输入缺失上抛。

---

## 9. 审阅提示与工程边界

- **凭据轮换**：改造前 `config.py` 的明文 SFTP 密码、MySQL 密码、模型 Key 与内网地址已被移除，但历史提交仍含明文；部署前请轮换凭据。
- **时区敏感**：文件名日期、触发时间、等待秒数都基于 `datetime.now()`；容器固定 `TZ=Asia/Shanghai`，裸机运行务必保持一致。
- **输出无表头**：下游按 20 列定长位置解析，字段顺序不可调整；契约常量的顺序由 `test_contracts.py` 严格断言。
- **异常策略**：异常不再吞没，批次失败会以退出码 3 与 traceback 暴露；如需告警，可在 `run.sh` 或容器编排层监听非零退出与 `RestartCount`，无需再靠人工翻日志判断"是否真的跑成功"。
- **部署口径**：生产用容器挂载整个项目，开发可用 `pip install -e .`；普通 `pip install .` 不支持相对目录与 `.env` 解析。
- **调度注释口径**：旧 `config.py` 注释写「每天 18 点触发」，实际是 17:55 唤起 + 300 秒延时到 18:00 执行；改 `AC_DELAY_SECOND` 时需同步理解 `sftp_get` 的等待逻辑。
- **目录迁移**：旧运行期输入目录 `avl_origin/` 已不再存在于仓库；实际输入统一落 `inbox/`，由 `.gitignore` 忽略。评级口径改由 `prompts/ai01/ai02/prompt.py` 与 `io_samples/` 承载。
- **未照搬参考项目的机制**：86_reject_reason 的 SQLite checkpoint / 每日硬触发抢占 / `AbortSignal` / 缓冲时间倒推截止 / 动态 token 装桶 / TPM 限流 / 查询 API（两个 Echo 接口）/ 阶段二占比汇总与 WA0235，是为「10 万条明细 + 读侧闭环」设计的。本项目是**单阶段、单文件、逐条评语**链路，规模与交付物不同，因此只对齐其工程骨架与交付规范；若后续数据量或 SLA 上升到同等规模，可按其分层（`infra/` / `services/` / `api/`）继续演进。
- **镜像责任人**：仓库提供 `Dockerfile` 但不含可直接 `docker load` 的镜像包，须按 `how_to_run.txt` 第 5 节自行构建或由部署环境提供，责任人为部署方。

---

## 10. 参考材料

- 评级口径与提示词当前实现：`ai_comment/prompts/ai01/prompt.py`、`ai_comment/prompts/ai02/prompt.py`、`ai_comment/prompts/base_template/base_qa_io.py`。
- 输入输出对照样例：`io_samples/F0921920251221000000.csv`、`io_samples/WA028520251221000000.csv`。
- 工程化范式：[yangyu00/86_reject_reason](https://github.com/yangyu00/86_reject_reason)（`Settings` 声明表、轻量 dotenv、统一日志、Dockerfile + run.sh、全离线测试、io_samples 契约、保留期清理）。
