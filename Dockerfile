# ai_comment 标准 Dockerfile（路径 A：联网 + docker daemon 直接 build）
# 事实源：本次 codeload 包体 pyproject.toml / requirements.txt / ai_comment/cli.py / Dockerfile，
# 以及本机实测（无 HTTP server、无监听端口、无路由；入口 python3 -m ai_comment）。
FROM python:3.12-slim

# 调度时刻与文件名内 14 位时间戳按进程本地时间计算，需要 Asia/Shanghai
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /app

WORKDIR /app

# ---- 依赖层（单独成层）----
# requirements.txt: pandas>=1.5,<3 / aiohttp>=3.8,<4 / paramiko>=2.12,<4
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
# 健康检查选 --check：只校验配置与路径，不连任何外部服务、不做清理、不创建目录，
# 不会因 SFTP / 模型服务不可达而误判存活；也不存在「聚合型健康端点」。
# exec 形式与自包含归档的 config.Healthcheck 完全一致，且不依赖镜像内 shell。
HEALTHCHECK --interval=60s --timeout=20s --start-period=10s --retries=3 \
    CMD ["python3", "-m", "ai_comment", "--check"]

# 镜像 USER 0:0；运行时由 run.sh 的 --user "${HOST_UID}:${HOST_GID}" 覆盖，
# 非 root 属运行时参数，不写进镜像 config。
USER 0:0

# 常驻启动同时调度全部启用业务线（AC_PROFILES 默认 frontline,suixiao,zhixiao）
CMD ["python3", "-m", "ai_comment"]
