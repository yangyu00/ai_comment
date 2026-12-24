# ai_comment 标准 Dockerfile（路径 A：联网 + docker daemon 直接 build）
# 事实源：yangyu00/ai_comment master 的 codeload 包体（pyproject.toml / requirements.txt / cli.py / Dockerfile）
# 与仓库自带 Dockerfile 的差异：依赖层单独成层、源码层在后（挂卷 -v <项目根>:/app 会覆盖该层）。
FROM python:3.12-slim

# 调度与文件名内日期按本地时间计算，需要 Asia/Shanghai
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /app

WORKDIR /app

# ---- 依赖层（单独成层）----
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

# ---- 源码层（在后；运行时由 -v <项目根>:/app 覆盖，改代码无需重建镜像）----
# .dockerignore 已排除 .env / .env.*（凭据不进镜像）、IDE / VCS / 缓存 / 本地产物，
# 仅例外保留 .env.example 模板。
COPY . /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUTF8=1 \
    TZ=Asia/Shanghai \
    HOME=/app

# 第 3 节结论：仓库内无 HTTP server / 无监听端口 / 无路由，唯一端口是远端 SFTP 的
# AC_SFTP_PORT 与 AC_MODEL_BASE_URL 中的端口，均为出站连接，故不写 EXPOSE。
# 健康检查选 --check：只校验配置与路径，不连任何外部服务、不做清理、不创建目录，
# 不会因 SFTP / 模型服务不可达而误判存活；也不存在「聚合型健康端点」。
HEALTHCHECK --interval=60s --timeout=20s --start-period=10s --retries=3 \
    CMD python3 -m ai_comment --check || exit 1

# 归档 config.User 为 0:0，运行时由 run.sh 的 --user "${HOST_UID}:${HOST_GID}" 覆盖；
# 非 root 是运行时参数，不写进镜像 config。
USER 0:0

# 常驻启动同时调度全部启用业务线（AC_PROFILES 默认 frontline,suixiao,zhixiao）
CMD ["python3", "-m", "ai_comment"]
