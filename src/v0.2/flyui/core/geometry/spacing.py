"""部件间距与穿透判定（领域层，零 IO）。

口径见 DR-03（需求书 §5.3）：
  ① AABB 粗筛 → ② 表面均匀采样（每部件按面积 N 点，默认 2000）
  → ③ 点对最近距离作为间距估算 → ④ 标注"估算，误差约 ±X mm"

精度是估算，误差约等于采样间距（每个采样点均摊的面积开方）。这一点必须
如实标出来：间距 0.148 m 与阈值 0.150 m 的差别在误差带以内，报告不能拿它
去下"合格/不合格"的结论，只能说"低于常用区间"。

采样用固定种子。同一算例两次校验必须给出同一个数——ACC-03（三方数值一致）
和 DC-01（报告数值可在 check_report 找到）都依赖这个，随机种子会让它们偶发失败。

三角网格只有面，没有"面内部"的概念：间距为 0 且采样点落进对方包围盒时，
只能判"可能穿透"，不给重叠体积（DR-03 明确如此，C2 因此降级为标记而不是测量）。
"""

from __future__ import annotations

import bisect
import math
import random

try:                       # 可选加速：没有 numpy 时走纯 Python 剪枝，数值一致
    import numpy as _np
except Exception:          # noqa: BLE001
    _np = None

BASE_SEED = 20261105       # 固定采样种子，见模块头注释
DEFAULT_THRESHOLD_M = 0.15  # DR-03 默认阈值下限，可被算例配置覆盖
POD_DIAMETER_RATIO = 0.05   # 阈值另一半：5% 短舱直径（取大者）


# ---------------------------------------------------------------- 采样

def _tri_area(p, ia, ib, ic):
    ax, ay, az = p[ia], p[ia + 1], p[ia + 2]
    ux, uy, uz = p[ib] - ax, p[ib + 1] - ay, p[ib + 2] - az
    vx, vy, vz = p[ic] - ax, p[ic + 1] - ay, p[ic + 2] - az
    cx = uy * vz - uz * vy
    cy = uz * vx - ux * vz
    cz = ux * vy - uy * vx
    return 0.5 * math.sqrt(cx * cx + cy * cy + cz * cz)


def sample_mesh(mesh, n=2000, seed=BASE_SEED):
    """按面积加权在三角面上均匀取 n 点。

    返回 (points, spacing)：points 是 [(x,y,z), ...]，
    spacing 是每个采样点的等效边长 sqrt(总面积 / n)，作为误差带 ±值。
    """
    p, t = mesh.points, mesh.tris
    tri_n = len(t) // 3
    if tri_n == 0 or n <= 0:
        return [], 0.0

    cum, total = [], 0.0
    for i in range(0, len(t), 3):
        total += _tri_area(p, t[i] * 3, t[i + 1] * 3, t[i + 2] * 3)
        cum.append(total)
    if total <= 0:
        return [], 0.0

    rnd = random.Random(seed)
    out = []
    for _ in range(n):
        k = bisect.bisect_left(cum, rnd.random() * total)
        if k >= tri_n:
            k = tri_n - 1
        i0, i1, i2 = t[k * 3] * 3, t[k * 3 + 1] * 3, t[k * 3 + 2] * 3
        # 三角形内均匀采样：先取单位三角形再折叠，避免点在重心附近堆积
        u, v = rnd.random(), rnd.random()
        if u + v > 1.0:
            u, v = 1.0 - u, 1.0 - v
        ax, ay, az = p[i0], p[i0 + 1], p[i0 + 2]
        dx1, dy1, dz1 = p[i1] - ax, p[i1 + 1] - ay, p[i1 + 2] - az
        dx2, dy2, dz2 = p[i2] - ax, p[i2 + 1] - ay, p[i2 + 2] - az
        out.append((ax + u * dx1 + v * dx2,
                    ay + u * dy1 + v * dy2,
                    az + u * dz1 + v * dz2))
    return out, math.sqrt(total / n)


# ---------------------------------------------------------------- 距离

def min_distance(a, b):
    """两组采样点之间的最小距离（m）。任一组为空返回 None。"""
    if not a or not b:
        return None
    if _np is not None:
        return _min_distance_np(a, b)
    return _min_distance_py(a, b)


def _min_distance_np(a, b):
    A = _np.asarray(a, dtype=float)
    B = _np.asarray(b, dtype=float)
    best = float("inf")
    step = 256                              # 256×2000 的临时数组约 4 MB，够用且不撑内存
    for i in range(0, len(A), step):
        chunk = A[i:i + step]
        d2 = (chunk[:, None, 0] - B[None, :, 0]) ** 2
        d2 += (chunk[:, None, 1] - B[None, :, 1]) ** 2
        d2 += (chunk[:, None, 2] - B[None, :, 2]) ** 2
        m = float(d2.min())
        if m < best:
            best = m
    return math.sqrt(best)


def _min_distance_py(a, b):
    """纯 Python 回落：粗采样定上界 + 按 x 排序剪枝。

    没有剪枝时 2000×2000 是 400 万次距离计算（秒级），
    剪枝后正常构型降到几万次。数值与 numpy 分支完全一致，只是慢一些。
    """
    ka = max(1, len(a) // 240)
    kb = max(1, len(b) // 240)
    best = float("inf")
    for px, py, pz in a[::ka]:
        for qx, qy, qz in b[::kb]:
            d = (px - qx) ** 2 + (py - qy) ** 2 + (pz - qz) ** 2
            if d < best:
                best = d

    order = sorted(range(len(b)), key=lambda i: b[i][0])
    bx = [b[i][0] for i in order]
    for px, py, pz in a:
        # 窗口半径每点按当前 best 重算：best 一旦收敛，窗口立刻收窄
        r = math.sqrt(best) if best < float("inf") else 0.0
        lo = bisect.bisect_left(bx, px - r)
        hi = bisect.bisect_right(bx, px + r)
        for k in range(lo, hi):
            q = b[order[k]]
            d = (px - q[0]) ** 2 + (py - q[1]) ** 2 + (pz - q[2]) ** 2
            if d < best:
                best = d
    return math.sqrt(best)


# ---------------------------------------------------------------- 穿透

def _inside(bbox, p, eps=1e-9):
    return (bbox[0] - eps <= p[0] <= bbox[1] + eps
            and bbox[2] - eps <= p[1] <= bbox[3] + eps
            and bbox[4] - eps <= p[2] <= bbox[5] + eps)


def penetration(a, b, bbox_a, bbox_b):
    """是否有采样点落进对方包围盒（DR-03 的"可能穿透"判据）。

    返回 (bool, 落在对方盒内的点数)。点数只用于说明证据强度，不是体积。
    """
    na = sum(1 for p in a if _inside(bbox_b, p))
    nb = sum(1 for p in b if _inside(bbox_a, p))
    return (na + nb) > 0, na + nb


# ---------------------------------------------------------------- 阈值

def default_threshold(case):
    """DR-03 阈值：max(0.15 m, 5% × 最大短舱直径)（Q-07 待确认，先按此实现）。"""
    diam = 0.0
    for c in case.components:
        if c.role == "pod":
            diam = max(diam, float(c.params.get("max_diameter", 0.0) or 0.0))
    return max(DEFAULT_THRESHOLD_M, diam * POD_DIAMETER_RATIO)


# ---------------------------------------------------------------- 对外

def pair_metrics(comp_a, comp_b, samples_a, samples_b,
                 bbox_a, bbox_b, threshold_m, spacing_a, spacing_b, declared):
    """一对部件的间距结果，字段与 check_report.interference 对齐。"""
    d = min_distance(samples_a, samples_b)
    pen, hits = (False, 0)
    if d is not None:
        pen, hits = penetration(samples_a, samples_b, bbox_a, bbox_b)
    uncertainty = max(spacing_a, spacing_b)
    return {
        "a": comp_a.id, "b": comp_b.id,
        "a_name": comp_a.name, "b_name": comp_b.name,
        "min_distance_m": round(d, 4) if d is not None else None,
        "threshold_m": round(threshold_m, 4),
        "uncertainty_m": round(uncertainty, 4),
        "penetration": bool(pen and (d is not None and d <= uncertainty)),
        "inside_points": hits,
        "declared": "structural" if declared else "none",
        "method": "sample@%d" % len(samples_a),
        "below_threshold": (d is not None and d < threshold_m),
    }
