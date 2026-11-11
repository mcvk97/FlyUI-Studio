"""领域层：参数表导出（FR-EXP-06）。

报告附录 A 与本模块**同源**：报告的参数表不再另写一套取数逻辑，
否则"报告里印的数"和"导出的数"迟早对不上（DC-01 三方一致）。

取数只走 `param_table`（界面用的那张表）：它已经把逐截面/逐段参数
按当前段数展开好了，值与单位也就与界面完全一致——用户在界面上看到的
12.5，导出的就是 12.5，不存在"另一套口径"。
"""

from __future__ import annotations

from core.model.case import ROLE_LABELS, param_table

COLUMNS = ("部件", "类型", "分组", "参数键", "参数名", "值", "单位", "说明")


def _fmt(value):
    """数值统一 6 位有效小数：够表达工程精度，又不会把 12.50000000001 写进去。"""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        if float(value).is_integer():
            return str(int(value))
        return ("%.6f" % float(value)).rstrip("0").rstrip(".")
    return "" if value is None else str(value)


def parameter_rows(case, include_mass=True):
    """把算例展平成一行一个参数。

    `include_mass` 额外写出材料/密度/质量口径三行：它们不在 `param_table` 里
    （那是几何参数表），但报告附录 A 说"全部参数"，漏掉质量口径就说不清
    报告里的质量是按什么算出来的。
    """
    rows = []
    for comp in (case.components if case is not None else []):
        label = ROLE_LABELS.get(comp.role, comp.role)
        for r in param_table(comp.role, comp.params):
            key = r.get("key")
            if key not in comp.params:
                continue            # 当前截面形状用不到的字段，不写空行
            rows.append({
                "部件": comp.name or label,
                "类型": label,
                "分组": r.get("group") or "",
                "参数键": key,
                "参数名": r.get("cn") or key,
                "值": _fmt(comp.params.get(key)),
                "单位": r.get("unit") or "",
                "说明": r.get("desc") or "",
            })
        if include_mass:
            rho, src = comp.effective_density()
            source_cn = {"manual": "手工输入", "material": "材料库",
                         "default": "模板默认"}.get(src, src)
            rows.append({"部件": comp.name or label, "类型": label,
                         "分组": "质量属性", "参数键": "material",
                         "参数名": "材料", "值": comp.material_label(),
                         "单位": "", "说明": "空表示用模板默认材料"})
            rows.append({"部件": comp.name or label, "类型": label,
                         "分组": "质量属性", "参数键": "density",
                         "参数名": "密度", "值": _fmt(rho), "单位": "kg/m³",
                         "说明": "取值来源：%s" % source_cn})
            if comp.mass_mode == "areal":
                areal, asrc = comp.effective_areal_mass()
                rows.append({"部件": comp.name or label, "类型": label,
                             "分组": "质量属性", "参数键": "areal_mass",
                             "参数名": "单位面积质量", "值": _fmt(areal),
                             "单位": "kg/m²",
                             "说明": "薄壁件按面积折算（来源：%s）"
                                     % {"manual": "手工输入", "material": "材料库",
                                        "default": "模板默认"}.get(asrc, asrc)})
    return rows
