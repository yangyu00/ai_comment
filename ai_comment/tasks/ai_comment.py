"""阶段一：逐条生成绩效评语并写出 WA0285 明细文件。"""

from __future__ import annotations

import asyncio
import importlib
import logging
import math
import os
from datetime import datetime
from typing import Optional

import pandas as pd

from ai_comment.config import QA_config, file_config, llm_config
from ai_comment.tools.model_conn import inner_model_api as model_api, async_llm_batch_queries
from ai_comment.tools.utils import async_error_handler
from ai_comment import prompts
from ai_comment.prompts.base_template.base_op import PromptObjectGen

logger = logging.getLogger(__name__)


def is_nan(value):
    try:
        return math.isnan(float(value))
    except (ValueError, TypeError):
        return False


def nan_to_empty(value):
    if value is None or (isinstance(value, float) and is_nan(value)):
        return ''
    return value


@async_error_handler(on_error=None)
async def ai_comment(config):
    importlib.reload(prompts)
    prompt_registry = prompts.prompt_registry

    trigger_time = config["trigger_time"]
    file_inner_time_str = f"{trigger_time.year}{trigger_time.month:02d}{trigger_time.day:02d}000000"
    INPUT_PREFIX = config["INPUT_PREFIX"]
    FILE_MAIN_SUFFIX = config["FILE_MAIN_SUFFIX"]
    OUTPUT_PREFIX_CSV = config["OUTPUT_PREFIX_CSV"]
    LOCAL_INPUT_DIR = config["LOCAL_INPUT_DIR"]
    LOCAL_OUTPUT_DIR = config["LOCAL_OUTPUT_DIR"]
    BATCH_SIZE = config["BATCH_SIZE"]
    TYPE_IDS = config["TYPE_IDS"]

    # 待输入文件路径
    input_fn = os.path.join(LOCAL_INPUT_DIR, f"{INPUT_PREFIX}{file_inner_time_str}.{FILE_MAIN_SUFFIX}")
    if not os.path.exists(input_fn):
        logger.warning("输入文件不存在，跳过本轮: %s", input_fn)
        return None

    logger.info("文件 %s 解析中...", input_fn)

    # 创建输出 csv 文件（无表头，Tab 分隔）
    csv_output_path = os.path.join(LOCAL_OUTPUT_DIR, f"{OUTPUT_PREFIX_CSV}{file_inner_time_str}.csv")
    with open(csv_output_path, 'w', encoding='utf-8'):
        pass

    logger.info("单条对话分析中...，输出至 %s", csv_output_path)

    with open(csv_output_path, mode='a', newline='', encoding='utf-8') as csv_file:
        for df_input in pd.read_csv(input_fn, chunksize=BATCH_SIZE, header=None, sep="\t", dtype=str):
            sys_contents = []
            user_contents = []
            outputs = []

            for row in df_input.itertuples():
                type_id = str(row[-1])
                type_id.replace('\\', '')

                prompt_object: Optional[PromptObjectGen] = prompt_registry.get(type_id)
                if type_id in TYPE_IDS and prompt_object is not None:
                    qa_input = prompt_object.QaInput(*row[1:])
                    sys_contents.append(prompt_object.sys_prompt)
                    user_contents.append(prompt_object.get_user_prompt(qa_input))
                    outputs.append(prompt_object.QaOutput(qa_input))

            llm_results = await async_llm_batch_queries(model_api, sys_contents, user_contents)
            for one_output, one_llm_result in zip(outputs, llm_results):
                one_output.parse(one_llm_result, json_mode=False)
                csv_file.write(f"{one_output}\n")

    logger.info("已完成文件解析")


if __name__ == "__main__":
    trigger_date = "2025-12-21"
    trigger_time = datetime.strptime(trigger_date, "%Y-%m-%d")

    transport_cfg = {
        "trigger_time": trigger_time,
        **QA_config,
        **file_config,
        **llm_config
    }
    asyncio.run(ai_comment(transport_cfg))
