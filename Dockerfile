# ai_comment 标准 Dockerfile
FROM python:3.12-slim

# 调度时刻与文件名内 14 位时间戳按进程本地时间计算，需要 Asia/Shanghai
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /app

WORKDIR /app

# ---- 依赖层（单独成层）----
# requirements.txt: aiohttp==3.13.5 / paramiko==3.5.1（精确锁定；TSV 读取用标准库 csv）
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

# ---- 源码与运行期目录 ----
# 运行时以 -v <项目根>:/app 挂卷提供源码、.env、inbox/、output/；镜像只提供
# Python 运行时与依赖。没有挂卷时 CMD 会明确失败。
# （.dockerignore 供本地按需 build 其它派生镜像时裁剪上下文。）

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUTF8=1 \
    TZ=Asia/Shanghai \
    HOME=/app

# 仓库内无 HTTP server / 无监听端口 / 无路由：AC_SFTP_PORT 与
# AC_MODEL_BASE_URL 中的端口都是出站对端端口，故不写 EXPOSE，也不做 -p 映射。
# 健康检查 = PID 1 仍为 ai_comment + 每条业务线 .batch.<线>.status 心跳未陈旧；
# 状态目录与各线 Settings.local_output_dir 同源（随 AC_LOCAL_OUTPUT_DIR 走），
# 等待唤起期间由 schedule_at 的空闲心跳回调持续刷新；
# 批次失败与连续失败次数写在同一状态文件里，由编排层按业务线告警（默认不因
# 单线失败让整体 unhealthy，避免重启打断其它正常业务线）。
# 状态模块与 healthcheck 模块本身都来自挂卷。exec 形式，不依赖镜像内 shell。
HEALTHCHECK --interval=60s --timeout=20s --start-period=10s --retries=3 \
    CMD ["python3", "-m", "ai_comment.runtime.healthcheck"]

# 镜像 USER 0:0；运行时由 run.sh 的 --user "${HOST_UID}:${HOST_GID}" 覆盖，
# 非 root 属运行时参数，不写进镜像 config。
USER 0:0

# 常驻启动同时调度全部启用业务线（AC_PROFILES 默认 frontline,suixiao,zhixiao）
CMD ["python3", "-m", "ai_comment"]
