"""frontline 业务线专属：输出行渲染与三段式评语解析。

列顺序来自同目录 ``columns.OUTPUT_FIELDS``；
三段式 JSON 的结构与标题在本模块固定，模型返回的自由文本在此收敛为契约格式。
"""

from __future__ import annotations

import json
import re

from .columns import OUTPUT_FIELDS

_SECTIONS = (
    ("能力定位", "title1", "content1"),
    ("关键数据参照", "title2", "content2"),
    ("针对性训练建议", "title3", "content3"),
)
_TITLES = {"title1": "能力定位", "title2": "关键数据", "title3": "训练建议"}


class QaOutputBase:
    """输出行：透传输入字段，仅替换评语列为三段式 JSON 字符串。"""

    def __init__(self, qa_input):
        for name in OUTPUT_FIELDS:
            setattr(self, name, getattr(qa_input, name))
        self.comment = ""  # 评语列由模型结果填充
        self._has_content = False

    def parse(self, llm_result: str) -> None:
        text = (llm_result or "").replace(":", "：")
        payload = {}
        self._has_content = False
        for label, title_key, content_key in _SECTIONS:
            match = re.search(rf"{label}：(.*?)(?=\n|$)", text, re.DOTALL)
            payload[title_key] = _TITLES[title_key]
            payload[content_key] = match.group(1).strip() if match else ""
            if payload[content_key]:
                self._has_content = True
        self.comment = json.dumps(payload, ensure_ascii=False)

    def is_empty(self) -> bool:
        """三段内容全空（供流水线统计降级率）。"""
        return not self._has_content

    def __str__(self):
        return "\t".join(str(getattr(self, name, "")) for name in OUTPUT_FIELDS)


# 提示词包对外暴露的统一别名
QaOutput = QaOutputBase
