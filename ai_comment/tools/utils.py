"""通用工具：JSON 容错解析、动态导入、异步异常装饰器。"""

from __future__ import annotations

import functools
import importlib
import json
import logging
import re
import traceback
from typing import Callable, Union

logger = logging.getLogger(__name__)


def de_think(ori_input: str) -> str:
    return re.sub(r'<think>[\s\S]*?</think>', '', ori_input)


def load_json(ori_input: str) -> Union[dict, str]:
    json_content = None
    if "```json" in ori_input:
        pattern = r'(?:```json)\s*(.*?)\s*```'
        match = re.search(pattern, ori_input, re.DOTALL)
        if match:
            json_content = match.group(1)

    if json_content is None and "{" in ori_input and "}" in ori_input:
        pattern = r'\{.*?\}'
        match = re.search(pattern, ori_input, re.DOTALL)
        if match:
            json_content = match.group()

    if json_content is None:
        logger.warning("无法解析的数据: %s", ori_input)
        return ""

    retry_times = 3
    while retry_times > 0:
        if retry_times == 3:
            try:
                return json.loads(json_content)
            except Exception:
                continue
            finally:
                retry_times -= 1

        if retry_times == 2:
            try:
                json_content = (json_content.replace('“', '"')
                                .replace('”', '"')
                                .replace('：', ':'))
                return json.loads(json_content)
            except Exception:
                continue
            finally:
                retry_times -= 1

        if retry_times == 1:
            try:
                json_content = (json_content.replace('“', '"')
                                .replace('”', '"')
                                .replace('：', ':'))
                pattern = r':\s*"(.*)"\s*(?=,|\n)'
                json_content = re.sub(pattern, lambda matched: matched.group(1).replace('"', ''),
                                      json_content)
                return json.loads(json_content)
            except Exception:
                continue
            finally:
                retry_times -= 1
    logger.warning("无法解析的数据: %s", ori_input)
    return ""


def json_output_format(ori_input: str) -> dict:
    return load_json(de_think(ori_input))


def extract_useful_info(useful_keys, *multi_jsons):
    """按 useful_keys 提取并可选改名；缺失字段补空串。"""
    useful_info = {}
    all_info = {}
    for one_multi_dict in multi_jsons:
        if isinstance(one_multi_dict, str):
            one_valid_json = json_output_format(one_multi_dict)
            if isinstance(one_valid_json, dict):
                all_info.update(one_valid_json)
        elif isinstance(one_multi_dict, dict):
            all_info.update(one_multi_dict)

    for key in useful_keys:
        if isinstance(key, str):
            useful_info[key] = all_info[key] if key in all_info and all_info[key] else ""
        elif isinstance(key, dict) and len(key) == 1:
            ori_key_name, update_key_name = list(key.items())[0]
            useful_info[update_key_name] = (
                all_info[ori_key_name] if ori_key_name in all_info and all_info[ori_key_name] else ""
            )
    return useful_info


def abs_import(this_module_name, this_module_path):
    spec = importlib.util.spec_from_file_location(this_module_name, this_module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def async_error_handler(on_error=None, reraise=False):
    """异步异常装饰器：默认降级返回 None，reraise=True 时向调度器上抛。"""
    def decorator(func):
        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            try:
                return await func(*args, **kwargs)
            except Exception as e:
                logger.error("%s 执行出错: %s", func.__name__, str(e))
                logger.debug(traceback.format_exc())
                if on_error:
                    await on_error(e)
                if reraise:
                    raise
                return None
        return wrapper
    return decorator
