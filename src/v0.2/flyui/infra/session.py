"""会话草稿（基础设施层）。

用户 2026-11-14：**软件始终以上次结束时的状态打开**。

只记"最近打开的算例路径"是不够的——用户改了一堆参数、没保存就退出，
下次回来参数全没了，等于白改。所以这里把整个算例（含未保存改动）
序列化成一份草稿放在用户目录，启动时原样恢复，标题仍带 `*`。

三条边界：
- 草稿是**用户级**的（跟 APPDATA 走），不塞进算例目录，免得用户从别的
  机器打开算例时被一份陌生草稿顶掉；
- 草稿**不替代**保存：它只是"上次的样子"，正式成果仍然只有 case.json；
- 写失败不抛（磁盘满/权限），本次会话照常退出——为了一份草稿拦住用户退出
  是本末倒置，调用方会把失败记进日志。
"""

from __future__ import annotations

import json
import os
import time

DRAFT_VERSION = 1


def draft_path():
    """草稿位置。`FLYUI_SESSION` 可覆盖——验收要用临时文件，不能碰用户真实会话。"""
    env = os.environ.get("FLYUI_SESSION")
    if env:
        return env
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "FlyUI Studio", "session.json")


def save_draft(case, model_id="", clock=None):
    """把当前算例写成草稿。返回 (path, None) 或 (None, 错误说明)。"""
    if case is None:
        return None, "没有可保存的算例"
    data = {
        "version": DRAFT_VERSION,
        "saved_at": (clock.now_iso() if clock and hasattr(clock, "now_iso")
                     else time.strftime("%Y-%m-%dT%H:%M:%S")),
        "model_id": model_id or "",
        "dirty": bool(case.revision != case.saved_revision),
        "case": case.to_dict(),
    }
    path = draft_path()
    try:
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, path)
        return path, None
    except OSError as e:
        return None, "草稿写入失败：%s" % e.strerror


def load_draft():
    """读草稿。不存在或坏了都返回 None——启动流程退回"最近算例/默认模型"。"""
    path = draft_path()
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("case"), dict):
        return None
    if int(data.get("version") or 0) > DRAFT_VERSION:
        return None
    return data


def clear_draft():
    path = draft_path()
    try:
        if os.path.isfile(path):
            os.remove(path)
            return True
    except OSError:
        pass
    return False
