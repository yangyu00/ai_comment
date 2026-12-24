#!/usr/bin/env bash
# 用挂载整个项目的方式运行 ai_comment 容器。
# 默认后台（DETACH=1）拉起常驻调度，同时运行全部启用业务线，不占用当前终端；
# 显式 DETACH=0 可回到前台；详细用法见 how_to_run.txt。
#
# 容器命名：常驻调度用固定名，一次性任务用独立名（可在常驻运行时补跑）。
# 针对「启动秒退后日志随容器被删」的处理：
#   * 常驻容器固定 --name ai_comment
#   * 后台模式不加 --rm：秒退时保留容器，docker logs 可随时查
#   * 启动后自检一次；若已退出，自动打印日志、归档到 output/run.log、失败则保留现场
#   * 新增 logs / stop 子命令；stop 会先归档日志再删除常驻容器
#   * 再次启动常驻调度时，若发现上次退出的容器，先归档其日志再清理，不挡重启
set -euo pipefail

IMAGE="${IMAGE:-ai_comment:runtime}"
CONTAINER_NAME="${CONTAINER_NAME:-ai_comment}"
# 常驻容器用固定名；一次性任务用独立名，可在常驻调度运行时并行补跑
ACTIVE_CONTAINER_NAME="$CONTAINER_NAME"
PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
HOST_UID="$(id -u)"
HOST_GID="$(id -g)"
# 日志落在挂载卷里，容器删掉也还在；output/ 已被 .gitignore 忽略，清理只命中命名契约产物与 .part/.tmp 残留
LOG_FILE="${AC_RUN_LOG:-${PROJECT_ROOT}/output/run.log}"
RUN_LOG_MAX_BYTES="${RUN_LOG_MAX_BYTES:-20971520}"   # 20 MiB
DOCKER_LOG_LIMIT="${DOCKER_LOG_LIMIT:-1}"
DOCKER_LOG_MAX_SIZE="${DOCKER_LOG_MAX_SIZE:-10m}"
DOCKER_LOG_MAX_FILE="${DOCKER_LOG_MAX_FILE:-3}"
# 长驻进程意外退出后自动拉起；一次性任务不用
RESTART_POLICY="${RESTART_POLICY:-unless-stopped}"
# 后台启动后等待几秒做「秒退检测」，0 表示关闭自检
STARTUP_CHECK_SECONDS="${STARTUP_CHECK_SECONDS:-3}"

if ! [[ "$STARTUP_CHECK_SECONDS" =~ ^[0-9]+$ ]]; then
    echo "错误: STARTUP_CHECK_SECONDS 只能是非负整数，当前值 '$STARTUP_CHECK_SECONDS'" >&2
    exit 2
fi

if [[ -n "${DETACH:-}" ]]; then
    DETACH_EXPLICIT=1
else
    DETACH_EXPLICIT=0
fi
DETACH="${DETACH:-1}"
if [[ "$DETACH" != "0" && "$DETACH" != "1" ]]; then
    echo "错误: DETACH 只能是 0（前台）或 1（后台），当前值 '$DETACH'" >&2
    exit 2
fi

# 把容器 stdout/stderr 追加到挂载卷里的持久文件（带时间戳）
archive_logs() {
    mkdir -p "$(dirname -- "$LOG_FILE")" 2>/dev/null || {
        echo "警告: 无法创建日志目录 $(dirname -- "$LOG_FILE")" >&2
        return 0
    }
    {
        printf '\n===== %s  container=%s =====\n' "$(date '+%Y-%m-%d %H:%M:%S %z')" "$ACTIVE_CONTAINER_NAME"
        docker logs --timestamps "$ACTIVE_CONTAINER_NAME" 2>&1 || true
    } >> "$LOG_FILE" || echo "警告: 日志归档写入失败: $LOG_FILE" >&2
    trim_run_log
}

trim_run_log() {
    [[ -f "$LOG_FILE" ]] || return 0
    local size keep
    size="$(stat -c %s "$LOG_FILE" 2>/dev/null || printf '0')"
    if ! [[ "$size" =~ ^[0-9]+$ ]] || (( size <= RUN_LOG_MAX_BYTES )); then
        return 0
    fi
    keep=$(( RUN_LOG_MAX_BYTES / 2 ))
    if tail -c "$keep" "$LOG_FILE" > "${LOG_FILE}.trim" 2>/dev/null \
        && mv -f "${LOG_FILE}.trim" "$LOG_FILE" 2>/dev/null; then
        echo "归档日志超过 ${RUN_LOG_MAX_BYTES} 字节，已保留最近 ${keep} 字节: $LOG_FILE" >&2
    else
        rm -f "${LOG_FILE}.trim" 2>/dev/null || true
    fi
}

# 处理同名残留容器：running 直接拒绝；exited 先归档日志再清理
prepare_name() {
    docker inspect "$ACTIVE_CONTAINER_NAME" >/dev/null 2>&1 || return 0
    local state code
    state="$(docker inspect -f '{{.State.Status}}' "$ACTIVE_CONTAINER_NAME" 2>/dev/null || echo unknown)"
    if [[ "$state" == "running" ]]; then
        echo "错误: 容器 $ACTIVE_CONTAINER_NAME 正在运行；用 ./run.sh logs 看日志，或 ./run.sh stop 停止后重试" >&2
        exit 1
    fi
    code="$(docker inspect -f '{{.State.ExitCode}}' "$ACTIVE_CONTAINER_NAME" 2>/dev/null || echo '?')"
    archive_logs
    echo "发现上次退出的容器（status=$state, exit=$code），日志已归档到 $LOG_FILE，清理后继续启动"
    docker rm -f "$ACTIVE_CONTAINER_NAME" >/dev/null || true
}

usage() {
    cat <<'EOF'
用法: ./run.sh [模式] [参数]              （详见 how_to_run.txt）

  schedule/all        默认：后台启动常驻调度，同时运行全部启用业务线（AC_PROFILES）
                      各线按自己的调度时刻独立唤起；不接受 --profile 指定单条启动
  once YYYY-MM-DD     立即跑一次分析（独立容器，常驻调度无需停服；必带 --profile）
  cleanup             只执行一次保留期清理（独立容器）
  test                运行项目离线回归测试（独立容器）
  shell               进入容器 /bin/sh（调试用，独立容器）
  logs                跟踪常驻容器日志（docker logs -f，不停止容器）
  stop                归档日志后停止并删除常驻容器（释放容器名）
  help                显示本帮助

  一次性任务使用 <容器名>-task-<时间戳>-<pid> 的独立容器名，不与常驻容器抢名；
  与常驻批次的互斥由应用内 fcntl 文件锁负责，锁被占用时补跑明确失败（退出码 3）。

环境变量:
  IMAGE=...                     镜像名，默认 ai_comment:runtime
  CONTAINER_NAME=...            容器名，默认 ai_comment
  DETACH=1                      后台运行（默认，docker run -d）
  DETACH=0                      前台运行（占用终端，实时日志；退出即自动清理容器）
  STARTUP_CHECK_SECONDS=3       后台启动后的秒退检测等待秒数，0 = 关闭
  AC_RUN_LOG=...                日志归档路径，默认 <项目根>/output/run.log
  RUN_LOG_MAX_BYTES=20971520    归档日志上限，超过后只保留最近一半
  RESTART_POLICY=unless-stopped 长驻容器退出后的重启策略（no = 关闭）
  DOCKER_LOG_LIMIT=1            1=限制容器 json-file 日志；非 json-file 驱动设 0
  DOCKER_LOG_MAX_SIZE=10m       容器单份日志上限
  DOCKER_LOG_MAX_FILE=3         容器日志保留份数

后台模式不使用 --rm：启动失败时容器与日志都会保留，可直接
  docker logs ai_comment / ./run.sh logs / less output/run.log
排查完用 ./run.sh stop 清理；下次直接 ./run.sh 会自动归档旧容器日志并重启。

示例:
  ./run.sh                              # 默认 schedule，三条业务线同时常驻调度
  DETACH=0 ./run.sh schedule            # 前台复现启动错误，日志直接打终端
  ./run.sh once 2025-12-21 --profile frontline          # 立即跑一次（自动前台）
  ./run.sh once 2025-12-01 --profile suixiao --spec 2   # 只跑随销评语生成
  ./run.sh once 2025-12-21 --profile zhixiao --spec 2   # 只跑直销评语生成
  ./run.sh logs                         # 看启动失败原因
  ./run.sh stop                         # 归档日志并清理，然后改 .env 重新 ./run.sh
EOF
}

MODE="${1:-schedule}"
if [[ $# -gt 0 ]]; then shift; fi

case "$MODE" in
    schedule|all)
        CMD=(python3 -m ai_comment)
        # 允许透传 CLI 参数；常驻不接受 --profile（启动即全部业务线）
        if [[ $# -gt 0 ]]; then CMD+=("$@"); fi
        ;;
    once)
        if [[ $# -lt 1 ]]; then
            echo "错误: once 模式需要日期参数，例如 ./run.sh once 2025-12-21" >&2
            usage >&2
            exit 2
        fi
        CMD=(python3 -m ai_comment --once "$1")
        shift
        if [[ $# -gt 0 ]]; then CMD+=("$@"); fi
        if [[ " $* " != *" --profile "* ]]; then
            echo "错误: once 模式必须用 --profile 指定业务线（frontline / suixiao / zhixiao）" >&2
            exit 2
        fi
        ;;
    cleanup)
        CMD=(python3 -m ai_comment --cleanup-only)
        ;;
    test)
        CMD=(python3 -m unittest discover -s tests -v)
        ;;
    shell)
        CMD=(/bin/sh)
        ;;
    logs)
        if ! docker inspect "$CONTAINER_NAME" >/dev/null 2>&1; then
            echo "容器 $CONTAINER_NAME 不存在（可能已被 --rm 清理）；持久日志见 $LOG_FILE" >&2
            exit 1
        fi
        echo "跟踪 $CONTAINER_NAME 日志（Ctrl+C 只退出跟踪，不会停容器）"
        exec docker logs -f "$CONTAINER_NAME"
        ;;
    stop|rm)
        if docker inspect "$CONTAINER_NAME" >/dev/null 2>&1; then
            archive_logs
            docker rm -f "$CONTAINER_NAME"
            echo "已停止并删除容器 $CONTAINER_NAME；日志归档: $LOG_FILE"
        else
            echo "容器 $CONTAINER_NAME 不存在（可能已被 --rm 清理）；持久日志见 $LOG_FILE"
        fi
        exit 0
        ;;
    help|-h|--help)
        usage
        exit 0
        ;;
    *)
        echo "错误: 未知模式 '$MODE'" >&2
        usage >&2
        exit 2
        ;;
esac

# 未显式指定 DETACH 时，一次性任务与交互调试保持前台
if [[ "$DETACH_EXPLICIT" == "0" ]]; then
    case "$MODE" in
        once|cleanup|test|shell) DETACH=0 ;;
    esac
fi

# 一次性任务用独立名，常驻调度无需停服；常驻容器才需要做同名残留检查
case "$MODE" in
    once|cleanup|test|shell)
        ACTIVE_CONTAINER_NAME="${CONTAINER_NAME}-task-$(date +%Y%m%d%H%M%S)-$$"
        ;;
    *)
        prepare_name
        ;;
esac

DOCKER_ARGS=(
    --name "$ACTIVE_CONTAINER_NAME"
    --user "${HOST_UID}:${HOST_GID}"
    -v "${PROJECT_ROOT}:/app"
    -w /app
    -e PYTHONUNBUFFERED=1
    -e PYTHONDONTWRITEBYTECODE=1
    -e TZ=Asia/Shanghai
)

if [[ "$DETACH" == "1" ]]; then
    DOCKER_ARGS+=(-d)
    case "$MODE" in
        schedule|all)
            DOCKER_ARGS+=(--restart "$RESTART_POLICY")
            if [[ "$DOCKER_LOG_LIMIT" == "1" ]]; then
                DOCKER_ARGS+=(
                    --log-opt "max-size=${DOCKER_LOG_MAX_SIZE}"
                    --log-opt "max-file=${DOCKER_LOG_MAX_FILE}"
                )
            fi
            ;;
    esac
else
    DOCKER_ARGS+=(--rm -i)
    if [[ -t 0 ]]; then
        DOCKER_ARGS+=(-t)
    fi
fi

echo "模式 : $MODE"
echo "容器 : $ACTIVE_CONTAINER_NAME"
echo "镜像 : $IMAGE"
echo "挂载 : $PROJECT_ROOT -> /app （整个项目）"
echo "用户 : ${HOST_UID}:${HOST_GID} （非 root，与当前终端一致）"
echo "命令 : ${CMD[*]}"
if [[ "$DETACH" == "1" ]]; then
    echo "运行 : 后台（失败时保留容器与日志，不自动删除）"
else
    echo "运行 : 前台（DETACH=0，占用终端）"
fi

if [[ "$DETACH" == "1" ]]; then
    if ! CONTAINER_ID="$(docker run "${DOCKER_ARGS[@]}" "$IMAGE" "${CMD[@]}")"; then
        echo "错误: docker run 创建容器失败（镜像 $IMAGE 是否存在？）" >&2
        exit 1
    fi
    echo "容器ID: $CONTAINER_ID"

    if [[ "$STARTUP_CHECK_SECONDS" != "0" ]]; then
        sleep "$STARTUP_CHECK_SECONDS"
        restarts="$(docker inspect -f '{{.RestartCount}}' "$ACTIVE_CONTAINER_NAME" 2>/dev/null || echo 0)"
        if [[ "$restarts" =~ ^[0-9]+$ ]] && (( restarts > 0 )); then
            echo "警告: 容器已自动重启 ${restarts} 次（可能处于崩溃循环），请查 ./run.sh logs" >&2
        fi
        state="$(docker inspect -f '{{.State.Status}}' "$ACTIVE_CONTAINER_NAME" 2>/dev/null || echo missing)"
        if [[ "$state" != "running" && "$state" != "missing" ]]; then
            code="$(docker inspect -f '{{.State.ExitCode}}' "$ACTIVE_CONTAINER_NAME" 2>/dev/null || echo '?')"
            archive_logs
            echo "----- 启动日志（已归档到 $LOG_FILE）-----"
            docker logs "$ACTIVE_CONTAINER_NAME" 2>&1 || true
            echo "------------------------------------------"
            if [[ "$code" != "0" ]]; then
                echo "启动失败（exit=$code），容器已保留为 $ACTIVE_CONTAINER_NAME" >&2
                echo "排查: docker logs $ACTIVE_CONTAINER_NAME | less $LOG_FILE" >&2
                exit 1
            fi
            echo "容器已正常结束（exit=0），自动清理"
            docker rm -f "$ACTIVE_CONTAINER_NAME" >/dev/null || true
            exit 0
        fi
    fi

    echo "看日志: docker logs -f $ACTIVE_CONTAINER_NAME   （常驻容器可用 ./run.sh logs）"
    echo "日志归档: $LOG_FILE （stop 时写入，容器删除后仍可查）"
    echo "停服务: ./run.sh stop   （归档日志后删除容器，释放容器名）"
    exit 0
fi
exec docker run "${DOCKER_ARGS[@]}" "$IMAGE" "${CMD[@]}"
