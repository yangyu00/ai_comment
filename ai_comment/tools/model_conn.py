"""大模型接口（OpenAI 兼容 /v1/chat/completions）。

凭据与超时统一来自 Settings，不再从硬编码字典读取；
超时、返回结构异常、网络异常都降级为空串并由调用方继续处理。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Callable, List

import aiohttp

from ai_comment.settings import get_settings

logger = logging.getLogger(__name__)


async def inner_model_api(sys_content: str, user_content: str):
    settings = get_settings()
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {settings.model.api_key}"
    }
    post_data = {
        "model": settings.model.name,
        "messages": [
            {"role": "system", "content": sys_content},
            {"role": "user", "content": user_content}
        ],
        "temperature": settings.model.temperature
    }

    conn = aiohttp.TCPConnector(verify_ssl=False)
    timeout = aiohttp.ClientTimeout(total=settings.model.timeout_seconds)
    res_data = ""
    async with aiohttp.ClientSession(connector=conn, timeout=timeout) as client:
        retries = max(1, settings.model.max_retries)
        while retries > 0:
            try:
                async with client.post(settings.model.base_url, json=post_data, headers=headers) as response:
                    payload = await response.json()
                    res_data = payload['choices'][0]['message']['content']
                break
            except asyncio.TimeoutError:
                logger.error("TimeoutError，模型地址 %s", settings.model.base_url)
                return ""
            except KeyError:
                logger.error("KeyError，返回结构异常 sys_content=%s user_content=%s res_data=%s",
                             sys_content, user_content, res_data)
                return ""
            except Exception as e:
                logger.exception("大模型报错: %s", e)
                return ""
            finally:
                retries -= 1

    return res_data


async def async_llm_batch_queries(model_api: Callable, sys_contents: List[str], user_contents: List[str]):
    results = await asyncio.gather(*(model_api(sys_content, user_content)
                                     for sys_content, user_content in zip(sys_contents, user_contents)))
    return results


if __name__ == '__main__':
    ...
