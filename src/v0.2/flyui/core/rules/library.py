"""参数合理性规则库：判定部分（领域层，零 IO、零第三方依赖）。

DR-05（需求书 §5.5）的四条硬要求，直接体现在这里：

1. **判据用结构化字段**（interval / min / max / abs_max），不用表达式字符串。
   配置文件是可编辑的，如果判据写成 Python 表达式再 eval，改坏一次就等于
   给本机开了任意代码执行；结构化字段既安全，也便于界面生成阈值输入框。
2. **依据必填**：缺 basis 或 source 的规则整条不加载（FR-CHK-D2），
   宁可少一条提示，也不给一条查不到出处的结论。
3. **不输出"合格/不合格"**：状态只有"处于常用区间 / 超出常用区间"。
   软件没有资格对飞机设计下合格结论，只提示"值得复核"。
4. **可整体关闭**：关闭状态如实进报告（FR-CHK-D3）。

文件的读取在 infra/rules_repo.py，本模块只认已经解析好的字典。
"""

from __future__ import annotations

LEVELS = ("error", "warning", "info")
LEVEL_LABELS = {"error": "错误", "warning": "警告", "info": "提示"}

TYPE_LABELS = {
    "interval": "区间",
    "min": "下限",
    "max": "上限",
    "abs_max": "绝对值上限",
}

REQUIRED_FIELDS = ("id", "name", "target", "type", "level", "basis", "source")


def validate_rule(rule):
    """返回 (ok, 原因)。用于加载期体检，避免坏规则静默失效。"""
    if not isinstance(rule, dict):
        return False, "规则不是对象"
    for k in REQUIRED_FIELDS:
        if not str(rule.get(k, "")).strip():
            return False, f"缺少字段 {k}"
    if rule["level"] not in LEVELS:
        return False, f"级别非法：{rule['level']}"
    t = rule["type"]
    if t not in TYPE_LABELS:
        return False, f"判据类型非法：{t}"
    if t == "interval":
        if "min" not in rule or "max" not in rule:
            return False, "区间判据缺 min/max"
        if float(rule["min"]) > float(rule["max"]):
            return False, "区间下限大于上限"
    elif t in ("min", "max", "abs_max"):
        if t not in ("min",) and "max" not in rule:
            return False, "缺 max"
        if t == "min" and "min" not in rule:
            return False, "缺 min"
    return True, ""


def _fmt(value, digits, unit):
    if value is None:
        return "—"
    try:
        txt = f"{float(value):.{int(digits)}f}"
    except (TypeError, ValueError):
        txt = str(value)
    return f"{txt}{unit or ''}"


def _expected_text(rule):
    unit = rule.get("unit", "")
    digits = rule.get("digits", 2)
    t = rule["type"]
    if t == "interval":
        return f"{_fmt(rule['min'], digits, '')} ~ {_fmt(rule['max'], digits, unit)}"
    if t == "min":
        return f"≥ {_fmt(rule['min'], digits, unit)}"
    if t == "max":
        return f"≤ {_fmt(rule['max'], digits, unit)}"
    return f"|x| ≤ {_fmt(rule['max'], digits, unit)}"


def _check(rule, value):
    t = rule["type"]
    v = float(value)
    if t == "interval":
        return float(rule["min"]) <= v <= float(rule["max"])
    if t == "min":
        return v >= float(rule["min"])
    if t == "max":
        return v <= float(rule["max"])
    return abs(v) <= float(rule["max"])


def evaluate(rules, facts, overrides=None):
    """逐条判定。facts 是 {target: 数值}，缺的项记为 skipped。

    overrides: {rule_id: {"enabled": bool, "min": x, "max": y}}，来自用户设置；
    用户改过的阈值会原样进报告，保证报告里的判据与当时界面一致。
    """
    overrides = overrides or {}
    out = []
    for raw in rules or []:
        ok, _why = validate_rule(raw)
        if not ok:
            continue
        rule = dict(raw)
        ov = overrides.get(rule["id"]) or {}
        if "min" in ov and ov["min"] is not None:
            rule["min"] = ov["min"]
        if "max" in ov and ov["max"] is not None:
            rule["max"] = ov["max"]
        enabled = bool(ov.get("enabled", rule.get("enabled", True)))

        target = rule["target"]
        value = facts.get(target)
        digits = rule.get("digits", 2)
        unit = rule.get("unit", "")

        rec = {
            "id": rule["id"], "name": rule["name"],
            "level": rule["level"], "level_label": LEVEL_LABELS[rule["level"]],
            "target": target,
            "actual": value,
            "actual_text": _fmt(value, digits, unit),
            "expected_text": _expected_text(rule),
            "basis": rule["basis"], "source": rule["source"],
            "advice": rule.get("advice", ""),
            "enabled": enabled,
        }

        if not enabled:
            rec["status"] = "disabled"
            rec["status_label"] = "已关闭"
        elif value is None:
            rec["status"] = "skipped"
            rec["status_label"] = "缺输入"
        elif _check(rule, value):
            rec["status"] = "pass"
            rec["status_label"] = "处于常用区间"
        else:
            rec["status"] = "violate"
            rec["status_label"] = "超出常用区间"
        out.append(rec)
    return out


def collect_facts(aero, basic, spacing_info=None, pod_gap=None):
    """把几何量拼成规则库认的 facts。

    缺项一律给 None（而不是 0），让规则显示"缺输入"：
    0 会被判成"超出区间"，把"没算"显示成"不合格"是最容易误导人的错。
    """
    aero = aero or {}
    basic = basic or {}
    facts = {
        "ar": aero.get("ar"),
        "taper_ratio": aero.get("taper_ratio"),
        "sweep_deg": aero.get("sweep_deg"),
        "dihedral_deg": aero.get("dihedral_deg"),
        "v_h": aero.get("v_h"),
        "v_v": aero.get("v_v"),
        "pod_gap_ratio": pod_gap,
        # 规则 R-CLOSE 用整机口径（DR-05 的判据就是整机 ≤2%）；
        # 单件超差另由 check.py 生成 X_VOLUME_DEV 提示，不去改规则口径。
        "closed_volume_deviation": basic.get("volume_deviation"),
        # R-CLOSE 用它：未闭合部件数，0 才算闭合。
        # 体积偏差在部件相交时必然非零，拿它判闭合会一直误报。
        "non_closed_parts": basic.get("non_closed_parts"),
    }
    return facts
