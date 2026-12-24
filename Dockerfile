# ai_comment 运行时镜像
#
# 镜像只装依赖，不含项目源码：docker run 时由 run.sh 把整个项目挂到 /app。
# 容器以非 root 运行，用户 uid/gid 由 ARG 提供（默认 1000/1000，box）。
# 换机器或换用户时按需传 build-arg，例如：
#   docker build --build-arg HOST_UID=$(id -u) --build-arg HOST_GID=$(id -g) \
#                --build-arg HOST_USER=$(id -un) -t ai_comment:runtime .

FROM python:3.12-slim

ARG HOST_UID=1000
ARG HOST_GID=1000
ARG HOST_USER=box

# tzdata 供 Asia/Shanghai 本地时间（文件名日期与调度均按本地时间计算）
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g "${HOST_GID}" "${HOST_USER}" \
    && useradd -u "${HOST_UID}" -g "${HOST_GID}" -m -s /bin/sh "${HOST_USER}" \
    && mkdir -p /app \
    && chown "${HOST_UID}:${HOST_GID}" /app

WORKDIR /app

COPY requirements.txt /tmp/
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUTF8=1 \
    TZ=Asia/Shanghai \
    HOME=/home/${HOST_USER} \
    USER=${HOST_USER}

# 非 root：与宿主机当前用户同 uid/gid，挂载卷写 output/ 不会有权限问题
USER ${HOST_UID}:${HOST_GID}

# 镜像不含源码：必须由 run.sh 挂载整个项目并覆盖 CMD；直接 docker run 会给出可读提示
CMD ["python3", "-c", "raise SystemExit('ai_comment:runtime 只装依赖、不含源码；请用 ./run.sh 挂载项目并指定命令')"]
