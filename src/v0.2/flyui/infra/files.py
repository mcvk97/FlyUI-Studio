"""基础设施层：文件哈希。

用途只有两处，但都不可省：
- 核心 vsp3 的 SHA-256（FR-PRJ-06）——报告要靠它说清"这份数据来自哪份文件"；
- 打开算例时比对哈希（FR-IO-09）——文件在 FlyUI 之外被改过要能发现。

放在 infra 而不是 core，是因为 core 层零 IO（可脱离文件系统单测）。
"""

from __future__ import annotations

import hashlib
import os

_CHUNK = 1 << 20


def sha256_file(path):
    """返回 `sha256:<hex>`；文件不存在或读不了时返回空串（调用方决定怎么提示）。"""
    if not path or not os.path.isfile(path):
        return ""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while True:
                block = f.read(_CHUNK)
                if not block:
                    break
                h.update(block)
    except OSError:
        return ""
    return "sha256:" + h.hexdigest()
