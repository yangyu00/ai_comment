#!/usr/bin/env python3
"""docker save 归档的 diffID 自查：按 Docker daemon 的 Go archive/tar 消费语义校验。

用法:
    python3 check_diffid.py <image.tar | 解包后的归档目录>

判据（三值同时成立才算该层通过）:
    go_consumed == len(layer.tar)                 # EOF 标记之后不得有字节
    sha256(layer.tar[:go_consumed]) == sha256(layer.tar)   # 文件哈希 == 消费流哈希
    sha256(layer.tar[:go_consumed]) == config.rootfs.diff_ids[i]

背景: Python tarfile 以 mode='w' 写出时会在两个 512 字节零块 EOF 标记之后
补零到 RECORDSIZE=10240 记录边界；daemon 读到 EOF 标记即停止消费，其 digester
只覆盖消费字节流。若把「含 padding 的完整文件」sha256 写进 config.diff_ids，
docker load 就会报 wrong diff id calculated on extraction "sha256:<声明值>"。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

BLOCK = 512
EOF_MARKER = 2 * BLOCK  # 两个连续零块


def go_consumed(data: bytes) -> int:
    """模拟 Go archive/tar Reader：读到第一个全零块（EOF 标记）即停止消费。

    返回 digester 实际覆盖的字节数 = 最后一个非全零块之后 + 1024 字节 EOF 标记。
    """
    assert len(data) % BLOCK == 0, 'layer.tar 长度必须是 512 的倍数'
    last = -1
    for b in range(len(data) // BLOCK):
        if any(data[b * BLOCK:(b + 1) * BLOCK]):
            last = b
    return (last + 1) * BLOCK + EOF_MARKER


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def load_archive(arg: str) -> tuple[Path, callable]:
    p = Path(arg)
    if p.is_dir():
        return p, (lambda: None)
    if not p.is_file():
        raise SystemExit(f'路径不存在: {p}')
    tmp = Path(tempfile.mkdtemp(prefix='diffid-check-'))
    with tarfile.open(p) as tf:
        tf.extractall(tmp)
    return tmp, (lambda: shutil.rmtree(tmp, ignore_errors=True))


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    ex, cleanup = load_archive(sys.argv[1])
    try:
        manifest = json.loads((ex / 'manifest.json').read_bytes())
        cfg_name = manifest[0]['Config']
        cfg_bytes = (ex / cfg_name).read_bytes()
        cfg = json.loads(cfg_bytes)
        layers = manifest[0]['Layers']
        # 有些生成物把 diff_ids 写成 "sha256:<hex>"；daemon 比较的是裸 hex，统一归一化
        diff_ids = [d.removeprefix('sha256:') for d in cfg['rootfs']['diff_ids']]
        print(f'config 文件名       : {cfg_name}')
        print(f'config 内容哈希     : {sha(cfg_bytes)}')
        print(f'config 文件名一致   : {sha(cfg_bytes) == cfg_name[:-5]}')
        print(f'层数 / diff_ids 数  : {len(layers)} / {len(diff_ids)}')
        ok = (sha(cfg_bytes) == cfg_name[:-5] and len(layers) == len(diff_ids))
        for i, l in enumerate(layers):
            p = ex / l
            d = p.read_bytes()
            c = go_consumed(d)
            consumed, full, declared = sha(d[:c]), sha(d), diff_ids[i]
            layer_ok = (c == len(d) and consumed == full == declared)
            ok &= layer_ok
            print(f'\n--- L{i+1} {l} ---')
            print(f'  go_consumed            = {c}')
            print(f'  len(layer.tar)         = {len(d)}   差 = {len(d) - c}')
            print(f'  sha256(消费流)         = {consumed}')
            print(f'  sha256(完整文件)       = {full}')
            print(f'  config.diff_ids[{i}]    = {declared}')
            print(f'  EOF 后无字节           = {c == len(d)}')
            print(f'  消费流 == 完整文件     = {consumed == full}')
            print(f'  消费流 == 声明 diff_id = {consumed == declared}')
            print(f'  => {"通过" if layer_ok else "判不通过"}'
                  + ('' if layer_ok else '  【该层会导致 docker load: wrong diff id】'))
        print(f'\n总结论: {"通过" if ok else "判不通过"}')
        return 0 if ok else 1
    finally:
        cleanup()


if __name__ == '__main__':
    sys.exit(main())
