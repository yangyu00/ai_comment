"""阶段 1：逐条生成绩效评语并原子写出明细文件。

- 路径与凭据统一来自 transport_config（含 MAX_EMPTY_COMMENT_RATIO，无第二处默认值）；
- 读取层用标准库 csv 按 Tab 解析无表头 TSV，不做 NA 推断，按契约归一化空值，
  输出不会出现 'nan'；输入句柄用 with 管理，异常路径也关闭；
- 读取层统一校验输入列数（由各业务线 Profile 声明），三条线口径一致；
- 先写 .part 再原子 replace，异常时清理半成品；
- 无可处理行直接失败，不落 0 字节正式产物；
- 结果行数与「应处理行数」校验，不达标即失败上抛；
- 空评语比例超过阈值时判批次失败。
"""

from __future__ import annotations

import csv
import logging
import os

from ai_comment.clients.model_client import async_llm_batch_queries, make_model_api
from ai_comment.contract.normalize import normalize_null
from ai_comment.common.atomic_io import atomic_text_write

logger = logging.getLogger(__name__)


class PipelineResultError(RuntimeError):
    """输入缺失、无可处理行、结果行数不符、空评语超标或写出失败。"""


def _iter_chunks(input_path: str, batch_size: int):
    """按 batch_size 分块读取无表头 TSV；跳过空行，字段一律保持字符串。"""
    with open(input_path, "r", encoding="utf-8", newline="") as file:
        chunk: list[list[str]] = []
        for row in csv.reader(file, delimiter="\t"):
            if not row:
                continue
            chunk.append(row)
            if len(chunk) >= batch_size:
                yield chunk
                chunk = []
        if chunk:
            yield chunk


async def _batch_query(config, client, sys_contents, user_contents) -> list:
    """一个分块只占一次跨进程配额，块内并发由 ModelClient 的进程内信号量限流。

    配额由 cli 经 transport_config 下发（常驻与补跑容器共享 output/ 下的 token 文件）；
    原先每条模型请求都做一次 flock 扫描 + to_thread 调度，是全流程最明显的热点。
    """
    quota = config.get("BATCH_QUOTA")
    if quota is None:
        return await async_llm_batch_queries(client, sys_contents, user_contents)
    async with quota:
        return await async_llm_batch_queries(client, sys_contents, user_contents)


async def ai_comment(config):
    # 业务线差异（提示词注册中心与「行 → 包键」映射）由 Settings.transport_config 下发
    prompt_registry = config["PROMPT_REGISTRY"]
    prompt_key = config["PROMPT_KEY"]

    input_path = config["INPUT_PATH"]
    output_path = config["OUTPUT_PATH"]
    batch_size = config["BATCH_SIZE"]
    type_ids = config["TYPE_IDS"]
    max_empty_ratio = float(config["MAX_EMPTY_COMMENT_RATIO"])
    expected_columns = int(config["EXPECTED_INPUT_COLUMNS"])

    if not os.path.exists(input_path):
        raise PipelineResultError(f"输入文件不存在: {input_path}")

    logger.info("文件 %s 解析中...", input_path)
    logger.info("单条对话分析中...，输出至 %s", output_path)

    client = make_model_api(config)
    expected_rows = 0
    skipped_rows = 0
    output_rows = 0
    empty_rows = 0

    try:
        with atomic_text_write(output_path) as csv_file:
            for chunk in _iter_chunks(input_path, batch_size):
                sys_contents = []
                user_contents = []
                outputs = []

                for row in chunk:
                    if expected_columns and len(row) != expected_columns:
                        raise PipelineResultError(
                            f"输入列数不符: 契约要求 {expected_columns} 列，"
                            f"实际 {len(row)} 列（文件 {input_path}）")
                    values = [normalize_null(value) for value in row]
                    key = prompt_key(values)
                    prompt_object = prompt_registry.get(key)
                    if key not in type_ids or prompt_object is None:
                        skipped_rows += 1
                        logger.warning("提示词键 %s 未纳入处理，跳过该行", key)
                        continue
                    qa_input = prompt_object.QaInput(*values)
                    sys_contents.append(prompt_object.sys_prompt)
                    user_contents.append(prompt_object.get_user_prompt(qa_input))
                    outputs.append(prompt_object.QaOutput(qa_input))
                    expected_rows += 1

                if not sys_contents:
                    continue
                llm_results = await _batch_query(
                    config, client, sys_contents, user_contents)
                if len(llm_results) != len(outputs):
                    raise PipelineResultError(
                        f"模型返回条数不符: 期望 {len(outputs)}，实际 {len(llm_results)}")
                for one_output, one_llm_result in zip(outputs, llm_results):
                    one_output.parse(one_llm_result)
                    if one_output.is_empty():
                        empty_rows += 1
                    csv_file.write(f"{one_output}\n")
                    output_rows += 1

            # 必须在 os.replace 之前拦截：否则 0 字节文件会成为正式产物并进入保留期
            if expected_rows == 0:
                raise PipelineResultError(
                    f"输入文件无符合契约的可处理行（跳过 {skipped_rows} 行），拒绝写出空结果")
            if output_rows != expected_rows:
                raise PipelineResultError(
                    f"结果行数校验失败: 应处理 {expected_rows} 行，实际写出 {output_rows} 行")
            if empty_rows / expected_rows > max_empty_ratio:
                raise PipelineResultError(
                    f"空评语比例超标: {empty_rows}/{expected_rows} 行评语为空，"
                    f"阈值 {max_empty_ratio:.0%}，疑似模型服务故障，拒绝回传")
    finally:
        await client.aclose()

    logger.info("已完成文件解析：跳过 %d 行，输出 %d 行（空评语 %d 行），原子写出 %s",
                skipped_rows, output_rows, empty_rows, output_path)
