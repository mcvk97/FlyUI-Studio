"""穿模与越界粗判（领域层，零 IO）。

M2 的判据是**包围盒重叠**（下一版 M3 换成 DR-03 的表面采样最近距离）。
先做粗判的理由：M2 的参数面板还没有"结构连接"概念之前，任何精算间距
在标准模板上都会满屏告警——机翼本来就插在机身里。所以这一版的重点不是
精度，而是"哪两个部件撞上了、撞了多大一块、点一下能飞过去看"。

两类问题：
1. interference —— 两个部件的包围盒在三个轴上都重叠，且未声明结构连接；
2. param —— 单参数合法、但组合起来不成立（短舱装到翼展外、尾翼伸出机尾）。

已知误报（LIM-03 同类）：薄壁、尖角、共面贴合；包围盒比实际外形大，
大后掠或大上反的翼面在包围盒角落会被误判。界面必须标注"粗判"，
不得据此下"干涉成立"的结论。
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


def _tail_end(case, wing, tail):
    """尾翼后缘的近似 X 位置。

    尾翼参数里只有力臂（相对机翼气动中心），没有绝对坐标——由
    「主翼气动中心 + 力臂 − ¼ 根弦」反推前缘，再加根弦得到后缘。
    机翼气动中心按 ¼ 弦长近似，与 worker.py 的内核算法保持同一口径。
    """
    wing_ac = wing.params.get("x_pos", 0.0) + 0.25 * wing.params.get("root_chord", 0.0)
    ac = wing_ac + tail.params.get("arm", 0.0)
    return ac + 0.75 * tail.params.get("root_chord", 0.0)


def check_param_sanity(case):
    """组合参数合理性（M2 只做会直接把部件装错地方的三条）。"""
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
                    "text": f"{tail.name}后缘伸出机尾 {end - length:.2f} m（力臂偏大）",
                    "detail": {"tail_end": round(end, 3), "length": length},
                    "fix": "减小力臂长度，或加长机身",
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


def check_all(case, bboxes):
    """完整粗判。返回 {issues, by_component}，by_component 供界面标红用。"""
    issues = check_interference(case, bboxes) + check_param_sanity(case)
    by_component = {}
    for it in issues:
        for cid in it["ids"]:
            by_component.setdefault(cid, []).append(it["code"])
    return {"issues": issues, "by_component": by_component,
            "method": "aabb", "error_count": sum(1 for i in issues if i["severity"] == "error"),
            "warn_count": sum(1 for i in issues if i["severity"] == "warn")}
