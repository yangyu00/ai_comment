# CHANGELOG

## 0.4.0

输入输出契约未变：20 列无表头 TSV、`F09219`/`WA0285` 文件名契约、三段式评语 JSON、
CLI 参数与退出码 0/2/3、`AC_*` 键名、`run.sh` 子命令全部保持。以下均为结构 / 运行保障整改。

### P0 长期运行与契约兑现

- 读取层关闭 pandas 默认 NA 解析并对每一列调用 `normalize_null`，`\N`/`NULL`/`null`/空串统一为 `""`，
  消除透传字段输出 `'nan'` 的版本依赖；新增全链路回归逐列核验与仓库样例一致（仅评语列不同）。
- 输入下载改为 `.part` + `os.replace` 原子替换，与输出侧对称；中断不再留下会被误判为完整的残缺输入。
- paramiko 连接 / banner / 认证 / 信道全部加超时，避免同步调用挂起吃满常驻批次预算。
- `retention.cleanup()` 挂到常驻每日批次结束后（启动前与 `--cleanup-only` 仍各一次），"磁盘有界"对长期常驻真正生效；
  `.part/.tmp` 残留默认只清理超过 1 小时的，避免误删另一实例的活跃半成品。
- 常驻互斥从进程内 `asyncio.Lock` 扩到 `fcntl` 文件锁（`output/.batch.lock`），防跨进程/跨容器重复回传。
- `wait_for` 上限改为「等待触发 + 轮询总时长 + 余量」，并保证不侵占下一次唤起（24h 周期）。

### P1 单源化与去重

- 配置默认值收敛到 `Settings` / `ModelSettings` / `SftpSettings` 的 dataclass 字段；声明表只留键名与类型，
  由 `dataclasses.fields()` 派生默认值，消除 14 个字段写两遍；`Settings()` 与 `Settings.default()` 同路径。
- 删除 `config.py` 惰性字典兼容层、全局单例 `get_settings`/`use_settings`/`reset_settings`；
  配置实例由 `cli` 显式下传，`transport_config()` 仍是任务唯一配置来源。
- `PROJECT_ROOT` 改由启动工作目录推导，不再由包文件位置推导；源码挂载与安装到 site-packages 口径统一。
- 提示词改静态注册：`registry.py` + `PromptPackage`，删除 `pkgutil` 扫描、`abs_import` 按路径 `exec_module`
  与「静态类 / 动态类」双份加载；`importlib.reload` 分支一并移除。
- 评级逻辑由 `RatingRules` 阈值表驱动，`prompts/text.py` 单一模板**只填入阈值数字、其余文案冻结**；
  ai01/ai02 从各 180 行复制收敛为约 20 行阈值声明；两份系统提示词、用户提示词模板与 0.3.0
  **逐字节一致**，提示词逻辑与文案未作任何改动（由测试哈希锁定，角色名词仍为"营业员"）。
- 删除 `models.CommentRow`、`TYPE_ID_PACKAGES`、未接入生产的 JSON 容错链（`load_json`/`de_think`/
  `extract_useful_info`/`json_output_format`）、`async_error_handler` 装饰器、`get_spec_info`、
  调度器整套未接线的状态机（`TaskStatus`/`get_batch_status`/`_find_batch`/`_running_batches`/
  `current_task_index`/`priority`）、无效导入与残留 `.idea/`。
- 调度器 `start_async`（并发 gather）与 `start_sync` 合并为单一 `run()` 顺序执行，名实相符。

### P2 分层与命名

- 按域重建六层：`config / contract / pipeline / prompts / runtime / clients`，删除 `tools/` 杂物抽屉
  与 `tasks/`、`prompts/base_template/` 名实不符目录；模块名去掉 `ai_comment.tasks.ai_comment` 式三重同名。
- `atomic_io.py` 统一输入输出原子语义；`clients/` 集中全部外部 IO；`runtime/` 集中调度、清理、锁与日志。
- `requirements.txt` 加主版本上界；文档按新结构重写，删除三份清单重叠造成的漂移温床。

### 测试与文档

- 测试由 10 文件 43 项扩到 12 文件 73 项：新增默认值单源、静态注册无双份、跨进程锁、SFTP 超时参数、
  原子下载/原子写、常驻每日清理、活跃残留保护、空值归一化全链路、提示词文案哈希锁定（与 0.3.0
  逐字节一致）等断言；全部离线通过。

## 0.3.0


### P0 运行可信度

- `cli.main()` 校验通过后 `use_settings(settings)` 注入唯一配置实例，消除「CLI 一份、模型客户端另一份」双源；`transport_config()` 只保留任务侧实际读取的键。
- 模型客户端改为 `make_model_api(config)` 构造的批次级 `ModelClient`，配置显式注入，不再读全局单例。
- 任务异常由 `async_error_handler(reraise=True)` 上抛，调度器转 `BatchFailedError`，`schedule_at` 记录 traceback 后上抛，CLI 返回非零退出码；`start_async()` 改为等待全部批次完成。
- `--once` 非法日期归回退出码 2；运行失败统一 3 并打印完整异常日志。
- SFTP 同步调用（paramiko）移入 `asyncio.to_thread`；轮询耗尽抛 `SftpFetchError`、回传失败或结果缺失抛 `SftpUploadError`。
- 输出改 `.part` 原子写 + 行数校验（应处理行数 == 实际写出行数），异常删除半成品并上抛。

### P1 长期与高效运行

- `cli.run()` 在常驻 / 单次启动前自动执行一次 `retention.cleanup()`；`--check` 无副作用，`--cleanup-only` 复用同一次。
- 清理正则由 `Settings` 的命名契约动态生成，去掉硬编码前缀与 SQLite 残留后缀。
- `aiohttp` 会话整批次复用（连接池），`AC_MODEL_MAX_RETRIES` 改为真实退避重试；结构异常仍降级空串。
- 常驻调度加进程内互斥锁避免批次重叠，并以 `AC_INTERVAL_SECONDS × AC_RETRY_TIMES` 作超期兜底。

### P2 结构收敛

- 删除标准库 `string.Template` 的整份拷贝 `tools/_template.py`，改用标准库；`requires-python` 提升到 `>=3.11`（与 `python:3.12-slim` 一致）。
- `pyproject.toml` 用动态依赖读取 `requirements.txt`，删除未使用的 dev/pytest 可选组；`requirements.txt` 成为依赖唯一事实源。
- 20 列输出顺序统一到 `models.OUTPUT_FIELDS`，`QaOutputBase.__str__` 直接遍历；三段式解析上提到基类，ai01/ai02 只保留 `QaInput` 的评级差异。
- `config.py` 改为惰性兼容层；删除 `.idea/` 两层、旧入口 shim、`ai_comment/test.py`、未接入的 `de_phone.py` / `xlsx2csv.py` 与 `AC_MYSQL_*` 配置组。
- 路径由 `transport_config()` 统一下发（`INPUT_PATH` / `OUTPUT_PATH` / `REMOTE_INPUT_PATH` / `REMOTE_OUTPUT_PATH`），任务侧不再各自拼接文件名。
- 清理未用导入、无效语句与过时注释；`aiohttp` / `paramiko` 惰性导入，离线回归不再依赖第三方网络/SSH 栈。

### 测试与文档

- 测试由 9 文件 37 项扩到 10 文件 43 项：新增退出码契约、`--check` 无副作用、渲染顺序、路径工厂、自定义命名契约、调度失败上抛、可等待启动、原子写与输入缺失上抛。
