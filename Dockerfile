# ai_comment 标准 Dockerfile
FROM python:3.12-slim

# 调度时刻与文件名内 14 位时间戳按进程本地时间计算，需要 Asia/Shanghai
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /app

WORKDIR /app

# ---- 依赖层（单独成层）----
# requirements.txt: aiohttp>=3.8,<4 / paramiko>=2.12,<4（TSV 读取改用标准库 csv）
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

# ---- 源码层（在后；运行时 -v <项目根>:/app 覆盖本层，改代码无需重建镜像）----
# .dockerignore 排除 .env / .env.*（凭据不进镜像）、IDE/VCS/缓存/本地产物，
# 仅例外保留 .env.example 模板。
COPY . /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUTF8=1 \
    TZ=Asia/Shanghai \
    HOME=/app

# 仓库内无 HTTP server / 无监听端口 / 无路由：AC_SFTP_PORT 与
# AC_MODEL_BASE_URL 中的端口都是出站对端端口，故不写 EXPOSE，也不做 -p 映射。
# 健康检查只探 PID 1 是否仍为 ai_comment 常驻进程：另起 --check 进程只能证明
# 「能导入包」，探不到调度循环卡死。外部 SFTP / 模型可达性与批次进度不由这里判定，
# 批次失败按退出码、日志与编排层告警暴露。exec 形式，不依赖镜像内 shell。
HEALTHCHECK --interval=60s --timeout=20s --start-period=10s --retries=3 \
    CMD ["python3", "-c", "import sys; from pathlib import Path; sys.exit(0 if b'ai_comment' in Path('/proc/1/cmdline').read_bytes() else 1)"]

# 镜像 USER 0:0；运行时由 run.sh 的 --user "${HOST_UID}:${HOST_GID}" 覆盖，
# 非 root 属运行时参数，不写进镜像 config。
USER 0:0

# 常驻启动同时调度全部启用业务线（AC_PROFILES 默认 frontline,suixiao,zhixiao）
CMD ["python3", "-m", "ai_comment"]
