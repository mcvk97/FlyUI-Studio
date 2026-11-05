"""基础设施层：几何结果的文件交换（OBJ 落盘 / 读取）。

视图与内核之间只通过文件 + 元数据交换，不共享内存对象——这是进程隔离
（M2 起几何在内核子进程）的前提，现在就把接口定死。
"""

from __future__ import annotations

import os


class ObjMeshIO:
    def __init__(self, root):
        self.root = root

    def write_obj(self, meshes, revision):
        d = os.path.join(self.root, "derived", f"r{revision}")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "model.obj")
        lines = ["# FlyUI 几何预览（解析几何，非工程结果）",
                 f"# revision={revision}",
                 "# 坐标系：X 向后 / Y 向右 / Z 向上，原点=机头顶点"]
        base = 0
        groups = []
        for i, m in enumerate(meshes):
            gname = f"comp_{i}"
            groups.append({"group": gname, "name": m.name, "role": m.role,
                           "tris": m.tri_count})
            lines.append(f"g {gname}")
            lines.append(f"# 部件：{m.name}")
            p = m.points
            for k in range(0, len(p), 3):
                lines.append(f"v {p[k]:.6f} {p[k + 1]:.6f} {p[k + 2]:.6f}")
            t = m.tris
            for k in range(0, len(t), 3):
                lines.append(f"f {t[k] + 1 + base} {t[k + 1] + 1 + base} {t[k + 2] + 1 + base}")
            base += len(p) // 3
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines))
        _write_verify(path, meshes)
        return path


def _write_verify(path, meshes):
    """写出自检：按组校验面索引不越界。

    OBJ 的面索引全文件连续（第二个 g 之后从 base+1 开始），
    读取端若按"每组从 0 起"解析就会越界——这类错误在 VTK 里表现为
    内存踩踏（malloc corrupted），不做校验根本查不出来。此断言把它挡在上游。
    """
    counts, order = {}, []
    cur = None
    for line in open(path, "r", encoding="utf-8"):
        if line.startswith("g "):
            cur = line[2:].strip()
            order.append(cur)
            counts[cur] = [0, 0]      # [点数, 最大面索引(1-based)]
        elif line.startswith("v ") and cur:
            counts[cur][0] += 1
        elif line.startswith("f ") and cur:
            for tok in line.split()[1:]:
                counts[cur][1] = max(counts[cur][1], int(tok.split("/")[0]))
    base = 0
    for g in order:
        n, maxidx = counts[g]
        if maxidx > base + n or maxidx < base + 1:
            raise ValueError(f"OBJ 校验失败：{g} 面索引 {maxidx} 不在 [{base + 1}, {base + n}]")
        base += n


def read_obj(path):
    """读回 OBJ，返回 {group: (points, tris)}，索引已去基址。"""
    out = {}
    cur = None
    verts = []
    for line in open(path, "r", encoding="utf-8"):
        if line.startswith("g "):
            cur = line[2:].strip()
            out[cur] = {"points": [], "tris": []}
        elif line.startswith("v ") and cur:
            out[cur]["points"].extend(float(v) for v in line.split()[1:4])
        elif line.startswith("f ") and cur:
            idx = [int(tok.split("/")[0]) - 1 for tok in line.split()[1:]]
            for k in range(1, len(idx) - 1):
                out[cur]["tris"].extend((idx[0], idx[k], idx[k + 1]))
    return out
