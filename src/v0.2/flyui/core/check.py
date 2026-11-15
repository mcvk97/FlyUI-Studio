"""完整校验的编排与 check_report 结构（领域层，零 IO）。

需求书 §4.5 与 §7.3 的落点。这里只有"算 + 拼字段"，不写文件、不读配置：

    metrics（几何量） + massprop（质量惯量） + interference（间距） + rules（规则）
                              ↓
                      check_report.json（结构由本模块定义，落盘在 infra）

两个等级：
- **light**：重建后自动跑，几何量 + 规则 + 包围盒粗判，毫秒级；
- **full**：用户点"完整校验"才跑，多出 DR-03 的表面采样间距。

报告的每个数都必须能被报告正文引用（DC-01），所以这里不做显示格式化，
只给数值 + 单位 + 方法标识；格式化是界面与报告模板的事。
"""

from __future__ import annotations

import hashlib
import json

from core.geometry.interference import check_all
from core.geometry.massprop import mass_properties
from core.geometry.metrics import aero_reference, basic_metrics
from core.rules.library import collect_facts, evaluate

SCHEMA_VERSION = "1.0"

# 哈希范围要排除的顶层字段：这些变了不代表几何变了
# core_vsp3 / vsp3_sha256 / geom_hash 是"写回结果"的记账字段，
# 不排除会自激：写回改了哈希 → 下一次保存又误判成几何变更。
_HASH_EXCLUDE = ("updated_at", "created_at", "results", "revision",
                 "core_vsp3", "vsp3_sha256", "geom_hash")


def snapshot_hash(case):
    """参数快照哈希（DC-03）。

    排除 meta.modifiedAt、results、revision 与 connections[].note：
    只存备注或另存一次，不该让校验结果变成"已过期"。
    序列化用 sort_keys + 紧凑分隔符，保证同一份参数在不同机器上哈希一致。
    """
    d = case.to_dict() if case is not None else {}
    for k in _HASH_EXCLUDE:
        d.pop(k, None)
    model = d.get("model") or {}
    for c in model.get("connections") or []:
        c.pop("note", None)
    raw = json.dumps(d, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


# 参与"几何指纹"的部件字段：这些变了，vsp3 必须重写
_GEOM_FIELDS = ("role", "parent", "params", "material", "density",
                "mass_mode", "areal_mass")


def geometry_hash(case):
    """几何指纹：决定"保存时要不要重建核心 vsp3"（FR-PRJ-05）。

    与 `snapshot_hash` 的区别：这里只算**会改变几何或要写进 vsp3** 的东西。
    部件名、可见性、id 不参与——改个名字或勾一下可见性，不该付出
    一次 0.6 秒的重建。顺序参与，因为内核按顺序给几何命名 `c{i}_{role}`。
    """
    comps = []
    for c in (case.components if case is not None else []):
        comps.append({k: getattr(c, k, None) for k in _GEOM_FIELDS})
    raw = json.dumps(comps, sort_keys=True, ensure_ascii=False,
                     default=str, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def pod_gap_ratio(pairs, case):
    """短舱与翼面间距 / 阈值（规则 R-POD-GAP 的输入）。

    只统计**未声明结构连接**的短舱-翼面对：吊挂/插入式安装本来就接触，
    已声明结构连接却拿间距去判，等于让用户天天看见一条注定违规的规则。
    全都被声明时不返回数值（规则显示"缺输入"，报告 assumptions 里说明原因）。
    """
    if not pairs:
        return None
    pod_ids = {c.id for c in case.components if c.role == "pod"}
    if not pod_ids:
        return None
    best = None
    for p in pairs:
        if p.get("declared"):        # "structural" 字符串与布尔两种来源都要认
            continue
        if p["a"] not in pod_ids and p["b"] not in pod_ids:
            continue
        d, thr = p.get("min_distance_m"), p.get("threshold_m")
        if d is None or not thr:
            continue
        ratio = 0.0 if p.get("penetration") else d / thr
        if best is None or ratio < best:
            best = ratio
    return best


def run_check(case, pairs, *, level="full", rules=None, overrides=None,
              geometry_stats=None, mass=None, sampling=2000,
              threshold=None, now_iso="", backend="analytic-preview",
              interference=None, cancel=None, progress=None, distances=None):
    """执行一次校验并返回 check_report 结构。

    pairs: [(Component, Mesh)]；level="light" 时不做采样，pairs 里的间距明细为空。
    interference: 已经算好的粗判结果（重建流程里刚算过，不必再算一遍）。
    distances: {(idA, idB): 米}，由 OpenVSP 内核解析求出。给了它就用内核口径，
               不再走表面采样（采样只是没有内核时的兜底）。
    """
    if progress is not None:
        progress(5, "几何量")

    basic = basic_metrics(pairs, geometry_stats)
    if mass is None:
        mass = mass_properties(case, pairs)
    aero = aero_reference(case, mass_kg=mass.get("total_mass_kg"))

    if progress is not None:
        progress(35, "间距检测")
    if cancel is not None and getattr(cancel, "canceled", False):
        return None

    if interference is None:
        bboxes = {c.id: m.bbox() for c, m in pairs}
        sampling_n = sampling if level == "full" else 0
        interference = check_all(
            case, bboxes,
            meshes={c.id: m for c, m in pairs} if sampling_n and not distances else None,
            sampling=0 if distances else sampling_n, threshold=threshold, cancel=cancel,
            distances=distances,
            progress=(lambda pct, msg: progress(35 + int(pct * 0.45), msg))
            if progress is not None else None)

    if progress is not None:
        progress(85, "规则判定")
    facts = collect_facts(aero, basic, pod_gap=pod_gap_ratio(
        interference.get("pairs"), case))
    rule_rows = evaluate(rules or [], facts, overrides)
    issues = list(interference.get("issues") or [])
    # 模板自带的相交降级成提示（2026-11-15）：机身↔座舱盖、机身↔进气道这些
    # 在原模型里就是插在一起的独立几何，不是用户改出来的问题。不降级的话
    # 载入 F-16 一打开就三处红点，用户会以为模型坏了。
    known = getattr(case, "known_pairs", None) or []
    if known:
        for it in issues:
            if it.get("kind") != "interference" or it.get("severity") == "info":
                continue
            names = it.get("names") or []
            if len(names) == 2 and case.is_known_pair(names[0], names[1]):
                it["severity"] = "info"
                it["known"] = True
                it["text"] = "（模板自带相交）" + str(it.get("text") or "")
                it["fix"] = "这两件在原模型里就是相交的；改安装位置会破坏原外形"

    assumptions = list(mass.get("assumptions") or [])
    pods = {c.id for c in case.components if c.role == "pod"}
    declared_pod = [p for p in (interference.get("pairs") or [])
                    if p.get("declared")
                    and (p["a"] in pods or p["b"] in pods)]
    if declared_pod:
        assumptions.append("短舱与翼面已声明结构连接，间距规则不参与判定（仅记录实测间距）")
    if level == "full":
        unc = (interference.get("check_info") or {}).get("uncertainty_m") or 0.0
        assumptions.append(f"部件间距为表面采样估算，误差约 ±{unc * 1000:.0f} mm")
    else:
        assumptions.append("本次为轻量校验：间距按包围盒粗判，未做表面采样")
    assumptions.append("规则判据为工程经验值，只提示值得复核，不构成合格判定")
    if mass.get("based_on_default_density"):
        assumptions.append("部分部件使用模板默认密度，质量与重心不可作为工程结论")

    counts = {"error": 0, "warning": 0, "info": 0}
    for it in issues:
        # 以前只认 warn/其它（info 会被算成 error）——降级成 info 的"模板自带相交"
        # 会继续计入阻断级，等于没降（2026-11-15 修）。
        sev = it.get("severity")
        if sev == "warn":
            counts["warning"] += 1
        elif sev == "info":
            counts["info"] += 1
        else:
            counts["error"] += 1
    for r in rule_rows:
        if r["status"] == "violate":
            counts[r["level"]] += 1
    # 阻断口径（FR-CHK-D1 / C2）：错误级才阻断报告，警告与提示只提醒
    counts["blocking"] = counts["error"]

    report = {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": now_iso,
        "level": level,
        "modelHash": snapshot_hash(case),
        "revision": getattr(case, "revision", None),
        "caseId": getattr(case, "id", None),
        "caseName": getattr(case, "name", None),
        "backend": backend,
        "method": {
            "interference": interference.get("method", "aabb"),
            "mass": mass.get("method") or "uniform-density",
            "mac": "trapezoid",
            "sampling": (interference.get("check_info") or {}).get(
                "sampling", sampling if level == "full" else 0),
        },
        "basic": basic,
        "massAero": {
            "mass_kg": mass.get("total_mass_kg"),
            "cg_m": mass.get("cg"),
            "inertia_kgm2": mass.get("inertia"),
            "based_on_default_density": mass.get("based_on_default_density", False),
            "unreliable_volume": mass.get("unreliable_volume") or [],
            "sRef_m2": aero.get("s_ref_m2"),
            "mac_m": aero.get("mac_m"),
            "mac_y_m": aero.get("mac_y_m"),
            "ar": aero.get("ar"),
            "taper_ratio": aero.get("taper_ratio"),
            "v_h": aero.get("v_h"),
            "v_v": aero.get("v_v"),
            "wing_loading_n_m2": aero.get("wing_loading_n_m2"),
            "available": aero.get("available", False),
            "reason": aero.get("reason"),
        },
        "interference": interference.get("pairs") or [],
        "issues": issues,
        "rules": rule_rows,
        "counts": counts,
        "assumptions": assumptions,
    }
    if progress is not None:
        progress(100, "完成")
    return report


def is_stale(report, case):
    """报告是否过期（FR-CHK-E3 / DC-02）。"""
    if not report:
        return True
    return report.get("modelHash") != snapshot_hash(case)


def summary_line(report):
    """一行摘要，界面状态栏与报告摘要共用。"""
    if not report:
        return "尚未校验"
    c = report.get("counts") or {}
    lv = "完整校验" if report.get("level") == "full" else "轻量校验"
    return (f"{lv}：{c.get('error', 0)} 项错误 · "
            f"{c.get('warning', 0)} 项警告 · {c.get('info', 0)} 项提示")


# ---------------------------------------------------------------- MassProp 对照

def compare_mass(own, kernel, tolerance=0.05):
    """ACC-01 的数值对照：自研质量属性 vs OpenVSP MassProp。

    只对照两边都有的量。内核 MassProp（3.42.3）不返回全机重心，
    所以重心这一项是"未参与对照"，不能记成"通过"——报告里写清楚，
    免得把"没比过"读成"比过了没问题"。
    """
    own = own or {}
    kernel = kernel or {}
    items = []

    def add(name, a, b, unit="", note=""):
        if a is None or b is None:
            items.append({"name": name, "own": a, "kernel": b, "rel": None,
                          "unit": unit, "status": "缺数据", "note": note})
            return
        rel = (a - b) / b if abs(b) > 1e-12 else None
        ok = rel is not None and abs(rel) <= tolerance
        items.append({"name": name, "own": round(a, 3) if unit else round(a, 5),
                      "kernel": round(b, 3) if unit else round(b, 5),
                      "rel": round(rel, 6) if rel is not None else None,
                      "unit": unit,
                      "status": "通过" if ok else "超差", "note": note})

    add("总质量", own.get("total_mass_kg"), kernel.get("total_mass_kg"), "kg")
    add("总体积", _own_volume(own), kernel.get("total_volume_m3"), "m³",
        "自研侧为逐件网格体积之和")
    for k in ("Ixx", "Iyy", "Izz"):
        add(f"绕重心 {k}", (own.get("inertia") or {}).get(k),
            (kernel.get("inertia") or {}).get(k), "kg·m²")

    rels = [abs(i["rel"]) for i in items if i["rel"] is not None]
    worst = max(rels) if rels else None
    if worst is None:
        verdict = "无法对照：两侧至少一侧缺数据"
    elif worst <= tolerance:
        verdict = f"通过：最大偏差 {worst * 100:.2f}%（判据 ≤{tolerance * 100:.0f}%）"
    else:
        verdict = f"未通过：最大偏差 {worst * 100:.2f}%（判据 ≤{tolerance * 100:.0f}%）"

    return {
        "items": items,
        "worst_rel": round(worst, 6) if worst is not None else None,
        "tolerance": tolerance,
        "verdict": verdict,
        "cg_compared": False,
        "note": "OpenVSP 3.42.3 的 MassProp 结果不含全机重心，重心未参与对照；"
                "本对照只证明两侧算得一致，不证明参数映射正确（ACC-01 需人手建参考模型）。",
        "densities": kernel.get("densities") or [],
        "per_comp": kernel.get("per_comp") or [],
    }


def _own_volume(own):
    rows = own.get("components") or []
    if not rows:
        return None
    return sum(float(r.get("volume_m3") or 0.0) for r in rows)
