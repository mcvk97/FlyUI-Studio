"""领域层：覆盖层合并（FR-IO-07 / FR-PRJ-03①）。

打开算例时有两份"真相"：
- `<算例名>.vsp3`：几何本身，反解后得到 `case_geom`；
- `case.json`：覆盖层，只对**用户显式改过的键**（`Component.touched`）有最终解释权。

合并规则（《产品逻辑定义 v2.0》§4.2）：

1. 配对标 (role, 同类序号)，与内核几何名 `c{i}_{role}` 同一口径——
   按 id 配对不行：id 存在 case.json 里，vsp3 里根本没有。
2. 参数以 geom 为底，overlay 中 `touched` 的键盖回去；同一键值不同才算冲突，
   冲突进清单（调用方写日志），不静默。
3. 非参数字段一律用 overlay：名称、父子、可见性、材料/密度/质量口径。
   vsp3 里没有这些语义，反解也就无从产生它们。
4. 结构不一致（部件数量不同）时**不阻断**：多出的部件用 geom 的，缺的保留 overlay 的，
   整件事记一条 note，让用户知道"文件里多了/少了部件"。
"""

from __future__ import annotations

import copy


def _pair_key(role, seen):
    n = seen.get(role, 0)
    seen[role] = n + 1
    return (role, n)


def merge_overlay(overlay, geom):
    """把 vsp3 反解结果与 case.json 覆盖层合成一份可编辑的 Case。

    参数 `overlay` 是 case.json 读出来的 Case，`geom` 是 vsp3 反解出的 Case。
    返回 `(case, notes)`：case 以 overlay 为骨架（保住 id / 名称 / 连接 / 元信息），
    参数与部件集合按上面的规则替换；notes 是给人看的冲突说明列表。
    """
    notes = []
    if geom is None or not geom.components:
        return overlay, notes

    seen_o, seen_g = {}, {}
    by_key = {}
    for c in overlay.components:
        by_key[_pair_key(c.role, seen_o)] = c

    merged_components = []
    for gc in geom.components:
        oc = by_key.pop(_pair_key(gc.role, seen_g), None)
        if oc is None:
            # vsp3 里多出来的部件：原样收下，标一条说明
            notes.append({"kind": "extra", "role": gc.role, "name": gc.name,
                          "text": "几何文件里的“%s”在算例中没有记录，已按文件收下"
                                  % (gc.name or gc.role)})
            merged_components.append(gc)
            continue
        merged_components.append(_merge_component(oc, gc, notes))

    for oc in by_key.values():
        notes.append({"kind": "missing", "role": oc.role, "name": oc.name,
                      "text": "算例中的“%s”在几何文件里找不到，已按算例保留"
                              % (oc.name or oc.role)})
        merged_components.append(oc)

    case = copy.copy(overlay)
    case.components = merged_components
    return case, notes


def _merge_component(overlay, geom, notes):
    """单个部件：geom 的参数打底，overlay 的 touched 键盖回，身份字段用 overlay。"""
    merged = dict(geom.params)
    touched = [k for k in (overlay.touched or []) if k in overlay.params]
    for key in touched:
        old = merged.get(key)
        new = overlay.params[key]
        if old is not None and old != new:
            notes.append({"kind": "conflict", "role": overlay.role,
                          "name": overlay.name, "key": key,
                          "overlay": new, "geom": old,
                          "text": "“%s”的 %s 在算例与几何文件中不一致，按算例取值"
                                  % (overlay.name or overlay.role, key)})
        merged[key] = new
    # 逐段白名单跟着走，否则内核会忽略用户改过的逐段参数
    if overlay.params.get("sec_touched"):
        merged["sec_touched"] = list(overlay.params["sec_touched"])

    comp = copy.copy(geom)
    comp.id = overlay.id                     # 身份用算例的：父子、连接、界面选中都靠它
    comp.name = overlay.name or geom.name
    comp.parent = overlay.parent
    comp.visible = overlay.visible
    comp.material = overlay.material
    comp.density = overlay.density
    comp.mass_mode = overlay.mass_mode
    comp.areal_mass = overlay.areal_mass
    comp.touched = list(overlay.touched or [])
    comp.params = merged
    return comp
