"""规则库加载（基础设施层）。

把 JSON 配置文件读成 domain 认得的结构，并在加载期做体检：
坏规则剔除、记原因，而不是让它在校验时静默失效——报告里少一条判据
比多一条错判据更隐蔽，必须留痕。

用户覆盖（改阈值 / 关闭规则）存在算例目录的 Check/rules_override.json，
不写回随包发布的规则文件：那份文件属于安装目录，可能没有写权限，
而且升级时会被覆盖。
"""

from __future__ import annotations

import json
import os

from core.errors import CommandError
from core.rules.library import validate_rule

PKG_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_LIBRARY = os.path.join(PKG_ROOT, "assets", "rules", "fixed_wing_ga.json")
OVERRIDE_FILE = "rules_override.json"


def library_path():
    return DEFAULT_LIBRARY


def load_library(path=None):
    """返回 {id, name, disclaimer, appliesTo, rules, problems}。

    文件缺失或格式坏掉时不抛异常：校验照常跑，只是规则表为空并在
    problems 里说明原因。一份规则配置读不出来，不该让整个校验按钮变成报错。
    """
    fp = path or DEFAULT_LIBRARY
    base = {"id": "none", "name": "（未加载规则库）", "disclaimer": "",
            "appliesTo": [], "rules": [], "problems": [], "source": fp}
    if not os.path.isfile(fp):
        base["problems"].append(f"规则库文件不存在：{fp}")
        return base
    try:
        with open(fp, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        base["problems"].append(f"规则库读取失败：{type(e).__name__}: {e}")
        return base

    rules, problems = [], []
    for raw in data.get("rules") or []:
        ok, why = validate_rule(raw)
        if ok:
            rules.append(raw)
        else:
            problems.append(f"{raw.get('id', '?')}：{why}")
    return {
        "id": data.get("id", "unknown"),
        "name": data.get("name", ""),
        "disclaimer": data.get("disclaimer", ""),
        "appliesTo": list(data.get("appliesTo") or []),
        "rules": rules,
        "problems": problems,
        "source": fp,
    }


def load_overrides(case_dir):
    """读用户覆盖；没有文件就是空覆盖（不是错误）。"""
    if not case_dir:
        return {}
    fp = os.path.join(case_dir, "Check", OVERRIDE_FILE)
    if not os.path.isfile(fp):
        return {}
    try:
        with open(fp, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
    return data.get("rules") or {}


def save_overrides(case_dir, overrides):
    """原子写覆盖文件（NFR-06：写临时文件再替换）。"""
    if not case_dir:
        raise CommandError("尚未保存算例，规则设置无处可存", code="E_STATE_CONFLICT",
                           fix="先另存为算例目录，再改规则设置")
    d = os.path.join(case_dir, "Check")
    os.makedirs(d, exist_ok=True)
    fp = os.path.join(d, OVERRIDE_FILE)
    payload = json.dumps({"schemaVersion": "1.0", "rules": overrides or {}},
                         ensure_ascii=False, indent=2)
    tmp = fp + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, fp)
    return fp
