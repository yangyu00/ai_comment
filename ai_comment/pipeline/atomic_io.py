"""原子写与原子下载：输入输出两侧对称，避免留下能被误判为完整的残缺文件。"""

from __future__ import annotations

import contextlib
import os


@contextlib.contextmanager
def atomic_text_write(path):
    """产出 .part 文件句柄，正常退出后 os.replace；异常时清理半成品。"""
    part_path = f"{path}.part"
    try:
        with open(part_path, "w", encoding="utf-8", newline="") as file:
            yield file
        os.replace(part_path, path)
    except BaseException:
        if os.path.exists(part_path):
            os.remove(part_path)
        raise


def atomic_download(fetch_to_part, target) -> None:
    """fetch_to_part(part_path) 写临时文件，成功后原子替换到 target。"""
    part_path = f"{target}.part"
    try:
        fetch_to_part(part_path)
        os.replace(part_path, target)
    except BaseException:
        if os.path.exists(part_path):
            os.remove(part_path)
        raise
