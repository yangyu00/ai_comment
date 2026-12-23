import asyncio
import os
import sys
from datetime import datetime
from typing import Optional

import pandas as pd
import math
import importlib

from config import QA_config, file_config, llm_config

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools.model_conn import inner_model_api as model_api, async_llm_batch_queries
from tools.utils import async_error_handler
import prompts
from prompts.base_template.base_op import PromptObjectGen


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
    print()
    if not os.path.exists(input_fn):
        return None

    print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
          f"文件 {input_fn} 解析中...", flush=True)

    # 第一阶段，单条文本分析
    # 1. 创建输出csv文件，并设置标题头
    csv_output_path = os.path.join(LOCAL_OUTPUT_DIR, f"{OUTPUT_PREFIX_CSV}{file_inner_time_str}.csv")

    # 输出文件
    # df = pd.DataFrame(columns=["数据日期", "地市编码", "地市名称", "区县编码", "区县名称", "厅店编码", "厅店名称", "工号",
    #                            "等效产能", "等效产能同类型厅排名", "外拓产能", "外拓产能同类型厅排名",
    #                            "触点转化", "触点转化同类型厅排名", "邀约产能", "邀约产能同类型厅排名",
    #                            "平均受理时长", "平均受理时长同类型厅排名",
    #                            "评语", "身份标识"])
    # df.to_csv(csv_output_path, index=False, sep='\t')
    with open(csv_output_path, 'w') as f:
        pass

    print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
          f"单条对话分析中...，输出至 {csv_output_path}", flush=True)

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

    print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
          f"已完成文件解析", flush=True)
    # print(f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
    #       f"去除 {csv_output_path} 文件的header行", flush=True)
    # df = pd.read_csv(csv_output_path, skiprows=1, header=None, sep='\t', dtype=str)
    # df.to_csv(csv_output_path, index=False, header=False, sep='\t')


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
