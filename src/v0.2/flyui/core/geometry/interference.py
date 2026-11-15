"""穿模与越界判定（领域层，零 IO）。

两条通道，用途不同，不互相替代：

- **粗判**（bboxes，M2 起）：包围盒重叠即告警。重建后每次都跑，毫秒级，
  给界面"哪两个部件撞上了、点一下飞过去看"。
- **完整校验**（meshes + sampling，M3 起）：DR-03 的 AABB 粗筛 + 表面采样最近
  距离，给出实测值/阈值。只在用户点"完整校验"时跑，因为 5 部件要约 0.5–2 s。

需求书 §4.5 的触发规则就是这么分的（重建后轻量、手动触发完整）。把采样塞进
每次重建会让拖滑块变成每帧秒级等待，得不偿失。

两类问题：
1. interference —— 部件对间距低于阈值，或表面已交叠（判"可能穿透"）；
   已声明"结构连接"的部件对不告警，但仍记录间距。
2. param —— 单参数合法、但组合起来不成立（短舱装到翼展外、尾翼伸出机尾）。

已知误判（LIM-03）：薄壁件（蒙皮厚度 < 采样间距）、尖角、共面贴合。
界面必须标注"估算，误差约 ±X mm"，不得据此下"干涉成立"的结论。
"""

from __future__ import annotations

EPS = 1e-6


def _overlap(b1, b2):
    """两个包围盒的交集尺寸；任一轴不重叠则返回 None。"""
    dx = min(b1[1], b2[1]) - max(b1[0], b2[0])
    dy = min(b1[3], b2[3]) - max(b1[2], b2[2])
    dz = min(b1[5], b2[5]) - max(b1[4], b2[4])
    if dx > EPS and dy > EPS and dz > EPS:
        return dx, dy, dz
    return None


def _bbox_gap(b1, b2):
    """两个包围盒的最小间距（相交为 0）。用于采样前的粗筛，省掉绝大多数远距离对。"""
    import math
    dx = max(b1[0] - b2[1], b2[0] - b1[1], 0.0)
    dy = max(b1[2] - b2[3], b2[2] - b1[3], 0.0)
    dz = max(b1[4] - b2[5], b2[4] - b1[5], 0.0)
    return math.sqrt(dx * dx + dy * dy + dz * dz)


# ---------------------------------------------------------------- 粗判（M2）

def check_interference(case, bboxes):
    """bboxes: {component_id: (xmin,xmax,ymin,ymax,zmin,zmax)}"""
    ids = [c.id for c in case.components if c.id in bboxes]
    by_id = {c.id: c for c in case.components}
    connected = case.connected_pairs()
    issues = []
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            ia, ib = ids[i], ids[j]
            if frozenset((ia, ib)) in connected:
                continue
            box = _overlap(bboxes[ia], bboxes[ib])
            if box is None:
                continue
            ca, cb = by_id[ia], by_id[ib]
            vol = box[0] * box[1] * box[2]
            issues.append({
                "kind": "interference",
                "severity": "error",
                "code": "X_OVERLAP",
                "ids": [ia, ib],
                "names": [ca.name, cb.name],
                "text": f"{ca.name} 与 {cb.name} 包围盒重叠 "
                        f"{box[0]:.2f}×{box[1]:.2f}×{box[2]:.2f} m（约 {vol:.3f} m³）",
                "detail": {"overlap": [round(v, 4) for v in box],
                           "volume": round(vol, 4)},
                "fix": "确属结构性相交时，在部件上声明“结构连接”；否则调整安装位置",
            })
    return issues


# ---------------------------------------------------------------- 完整校验（M3）

def check_interference_sampled(case, bboxes, meshes, sampling=2000,
                               threshold=None, cancel=None, progress=None,
                               include_declared=True):
    """DR-03 完整间距检测。返回 (issues, pairs, method_info)。

    meshes: {component_id: Mesh}；缺网格的部件跳过（不静默当作间距 0）。
    """
    from core.geometry.spacing import (default_threshold, pair_metrics,
                                       sample_mesh)

    ids = [c.id for c in case.components
           if c.id in bboxes and c.id in meshes]
    by_id = {c.id: c for c in case.components}
    connected = case.connected_pairs()
    thr = float(threshold) if threshold else default_threshold(case)

    samples, spacings = {}, {}
    for k, cid in enumerate(ids):
        if cancel is not None and getattr(cancel, "canceled", False):
            break
        samples[cid], spacings[cid] = sample_mesh(meshes[cid], sampling)
        if progress is not None:
            progress(10 + int(40 * (k + 1) / max(1, len(ids))), "表面采样")

    pairs, issues = [], []
    total = len(ids) * (len(ids) - 1) // 2 or 1
    done = 0
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            ia, ib = ids[i], ids[j]
            done += 1
            if cancel is not None and getattr(cancel, "canceled", False):
                break
            if progress is not None:
                progress(50 + int(45 * done / total), "计算部件间距")

            ca, cb = by_id[ia], by_id[ib]
            declared = frozenset((ia, ib)) in connected
            gap = _bbox_gap(bboxes[ia], bboxes[ib])
            uncertainty = max(spacings[ia], spacings[ib])
            # 粗筛：包围盒都还隔着 3 倍阈值 + 误差带，采样不可能把它拉近
            if not declared and gap > thr * 3 + uncertainty:
                continue

            rec = pair_metrics(ca, cb, samples[ia], samples[ib],
                               bboxes[ia], bboxes[ib], thr,
                               spacings[ia], spacings[ib], declared)
            if declared and not include_declared:
                continue
            pairs.append(rec)
            if declared:
                continue

            if rec["penetration"]:
                issues.append({
                    "kind": "interference", "severity": "error",
                    "code": "X_OVERLAP",
                    "ids": [ia, ib], "names": [ca.name, cb.name],
                    "text": f"{ca.name} 与 {cb.name} 表面已交叠"
                            f"（采样间距 {rec['min_distance_m']:.3f} m，"
                            f"误差 ±{rec['uncertainty_m'] * 1000:.0f} mm）",
                    "detail": {"min_distance_m": rec["min_distance_m"],
                               "inside_points": rec["inside_points"],
                               "method": rec["method"]},
                    "fix": "确属结构性相交时，声明“结构连接”；否则调整安装位置",
                })
            elif rec["below_threshold"]:
                issues.append({
                    "kind": "interference", "severity": "warn",
                    "code": "X_SPACING",
                    "ids": [ia, ib], "names": [ca.name, cb.name],
                    "text": f"{ca.name} 与 {cb.name} 间距 "
                            f"{rec['min_distance_m']:.3f} / {thr:.3f} m"
                            f"（估算，误差 ±{rec['uncertainty_m'] * 1000:.0f} mm）",
                    "detail": {"min_distance_m": rec["min_distance_m"],
                               "threshold_m": thr,
                               "uncertainty_m": rec["uncertainty_m"],
                               "method": rec["method"]},
                    "fix": "调整安装位置或放宽阈值（阈值可在规则设置中修改）",
                })

    info = {"method": f"aabb+sample@{sampling}", "threshold_m": round(thr, 4),
            "sampling": sampling, "pairs_checked": len(pairs),
            "uncertainty_m": round(max(spacings.values()), 4) if spacings else 0.0}
    return issues, pairs, info


def check_interference_kernel(case, bboxes, distances, threshold=None,
                             include_declared=True):
    """DR-03 完整间距检测（内核版）。返回 (issues, pairs, method_info)。

    distances: {(idA, idB): 米}，由 OpenVSP ComputeMinClearanceDistance 实测。
    与采样版的差别只有一点：距离是解析求出来的，没有"误差 ±xx mm"这一说，
    所以 uncertainty 恒为 0，告警文案里不再带估算区间。

    相交时内核返回 0.0，分不清"刚好贴合"和"插进去 10 cm"，
    因此只判"是否接触/交叠"，不给重叠体积——与 DR-03 的口径一致。
    """
    from core.geometry.spacing import default_threshold

    ids = [c.id for c in case.components if c.id in bboxes]
    by_id = {c.id: c for c in case.components}
    connected = case.connected_pairs()
    thr = float(threshold) if threshold else default_threshold(case)
    eps = 1e-6                       # 1 µm：内核返回 0 就是接触

    pairs, issues = [], []
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            ia, ib = ids[i], ids[j]
            ca, cb = by_id[ia], by_id[ib]
            declared = frozenset((ia, ib)) in connected
            d = distances.get((ia, ib))
            if d is None:
                d = distances.get((ib, ia))
            if d is None:
                continue

            rec = {
                "a": ia, "b": ib, "a_name": ca.name, "b_name": cb.name,
                "min_distance_m": round(float(d), 6),
                "threshold_m": round(thr, 6),
                "penetration": float(d) <= eps,
                "below_threshold": float(d) <= thr,
                "declared": declared,
                "uncertainty_m": 0.0,
                "method": "openvsp-clearance",
            }
            if declared and not include_declared:
                continue
            pairs.append(rec)
            if declared:
                continue

            if rec["penetration"]:
                issues.append({
                    "kind": "interference", "severity": "error",
                    "code": "X_OVERLAP",
                    "ids": [ia, ib], "names": [ca.name, cb.name],
                    "text": f"{ca.name} 与 {cb.name} 表面接触或交叠"
                            f"（内核最小间距 {rec['min_distance_m']:.4f} m）",
                    "detail": {"min_distance_m": rec["min_distance_m"],
                               "method": "openvsp-clearance"},
                    "fix": "确属结构性相交时，声明“结构连接”；否则调整安装位置",
                })
            elif rec["below_threshold"]:
                issues.append({
                    "kind": "interference", "severity": "warn",
                    "code": "X_SPACING",
                    "ids": [ia, ib], "names": [ca.name, cb.name],
                    "text": f"{ca.name} 与 {cb.name} 间距 "
                            f"{rec['min_distance_m']:.3f} / {thr:.3f} m",
                    "detail": {"min_distance_m": rec["min_distance_m"],
                               "threshold_m": thr,
                               "method": "openvsp-clearance"},
                    "fix": "调整安装位置或放宽阈值（阈值可在规则设置中修改）",
                })

    info = {"method": "openvsp-clearance", "threshold_m": round(thr, 4),
            "uncertainty_m": 0.0, "pairs_checked": len(pairs)}
    return issues, pairs, info


# ---------------------------------------------------------------- 组合参数

def _tail_end(case, wing, tail):
    """尾翼后缘的近似 X 位置。

    尾翼参数里只有力臂（相对机翼气动中心），没有绝对坐标——由
    「主翼气动中心 + 力臂 − ¼ 根弦」反推前缘，再加根弦得到后缘。
    机翼气动中心按 ¼ 弦长近似，与 worker.py 的内核算法保持同一口径。
    """
    # 2026-11-14 起尾翼有绝对 X（x_pos = 前缘），力臂口径已废弃；
    # 老算例残留的 arm 由模型层在打开时换算成 x_pos，这里不再兜底。
    x_le = float(tail.params.get("x_pos", 0.0) or 0.0)
    return x_le + float(tail.params.get("root_chord", 0.0) or 0.0)


def check_param_sanity(case):
    """组合参数合理性（组合层面直接装错地方的三条，其余归规则库）。"""
    issues = []
    fus = next((c for c in case.components if c.role == "fuselage"), None)
    wing = next((c for c in case.components if c.role == "main_wing"), None)
    length = fus.params.get("length") if fus else None

    if fus and wing and length:
        end = wing.params.get("x_pos", 0.0) + wing.params.get("root_chord", 0.0)
        if end > length + 1e-6:
            issues.append({
                "kind": "param", "severity": "error", "code": "X_WING_BEYOND",
                "ids": [wing.id, fus.id], "names": [wing.name, fus.name],
                "text": f"{wing.name}后缘伸出机身尾部 {end - length:.2f} m",
                "detail": {"wing_end": round(end, 3), "length": length},
                "fix": "减小纵向位置或根弦长，或加长机身",
            })

    if wing and length:
        for tail in [c for c in case.components if c.role in ("htail", "vtail")]:
            end = _tail_end(case, wing, tail)
            if end > length + 1e-6:
                issues.append({
                    "kind": "param", "severity": "warn", "code": "X_TAIL_BEYOND",
                    "ids": [tail.id], "names": [tail.name],
                    "text": f"{tail.name}后缘伸出机尾 {end - length:.2f} m（X 位置偏后）",
                    "detail": {"tail_end": round(end, 3), "length": length},
                    "fix": "把尾翼 X 位置往前移，或加长机身",
                })

    if wing:
        half_span = wing.params.get("span", 0.0) / 2.0
        for pod in [c for c in case.components if c.role == "pod"]:
            y = abs(pod.params.get("y_pos", 0.0))
            tip = y + pod.params.get("max_diameter", 0.0) / 2.0
            if tip > half_span + 1e-6:
                issues.append({
                    "kind": "param", "severity": "warn", "code": "X_POD_OUTSIDE",
                    "ids": [pod.id, wing.id], "names": [pod.name, wing.name],
                    "text": f"{pod.name}外侧超出翼尖 {tip - half_span:.2f} m",
                    "detail": {"pod_outer": round(tip, 3),
                               "half_span": round(half_span, 3)},
                    "fix": "减小横向位置，或加大翼展",
                })
    return issues


def _summarize(issues, method, extra=None):
    by_component = {}
    for it in issues:
        for cid in it["ids"]:
            by_component.setdefault(cid, []).append(it["code"])
    out = {"issues": issues, "by_component": by_component, "method": method,
           "error_count": sum(1 for i in issues if i["severity"] == "error"),
           "warn_count": sum(1 for i in issues if i["severity"] == "warn")}
    if extra:
        out.update(extra)
    return out


def check_all(case, bboxes, meshes=None, sampling=0, threshold=None,
              cancel=None, progress=None, distances=None):
    """统一入口。

    distances 给了 → 内核解析间距（最准，M3.5 起的默认完整校验路径）；
    sampling>0 且给了 meshes → 自研表面采样（解析预览后端兜底）；
    都没有 → 包围盒粗判，与 M2 行为完全一致。
    """
    if distances:
        issues, pairs, info = check_interference_kernel(
            case, bboxes, distances, threshold=threshold)
        issues = issues + check_param_sanity(case)
        return _summarize(issues, info["method"],
                          {"pairs": pairs, "check_info": info})
    if sampling and meshes:
        issues, pairs, info = check_interference_sampled(
            case, bboxes, meshes, sampling=sampling, threshold=threshold,
            cancel=cancel, progress=progress)
        issues = issues + check_param_sanity(case)
        return _summarize(issues, info["method"],
                          {"pairs": pairs, "check_info": info})
    issues = check_interference(case, bboxes) + check_param_sanity(case)
    return _summarize(issues, "aabb")
