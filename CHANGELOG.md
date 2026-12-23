# CHANGELOG

## 0.3.0

按结构与长期运行审视整改，业务逻辑与 20 列数据契约保持不变。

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
- 重写 README 与 how_to_run.txt，使目录结构、配置源、部署口径、退出码、异常策略与实际代码一致；移除对仓库内不存在的 `avl_origin/` 的引用。
