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
    """读回 OBJ，返回 {group: {"points": [...], "tris": [...]}}，索引已去基址。

    注意基址：`write_obj` 写的是**全文件连续**的面索引（第二组从上一组末尾继续编号），
    所以解析时必须减去"该组第一个顶点的全局偏移"，否则第二组起索引全部越界。
    这里原来只减了 1（OBJ 的 1-based → 0-based），漏了基址，结果是
    **除第一个部件外，其余部件的面全部被丢掉**——三视图上表现为只有机身和
    零星一片机翼（2026-11-11 踩到）。视口层有自己的一份实现（`viewport._read_obj`）
    是对的，所以这个 bug 一直没暴露。
    """
    out = {}
    cur = None
    vbase = 0
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if line.startswith("g "):
                cur = line[2:].strip()
                out[cur] = {"points": [], "tris": []}
                vbase = sum(len(v["points"]) // 3 for k, v in out.items() if k != cur)
            elif line.startswith("v ") and cur is not None:
                parts = line.split()
                out[cur]["points"].extend((float(parts[1]), float(parts[2]),
                                           float(parts[3])))
            elif line.startswith("f ") and cur is not None:
                npt = len(out[cur]["points"]) // 3
                raw = [int(tok.split("/")[0]) for tok in line.split()[1:]]
                # 兼容两种写法：全局连续编号（本项目自己写的）与组内从 1 起
                idx = ([t - 1 for t in raw] if max(raw) > vbase + npt
                       else [t - 1 - vbase for t in raw])
                if min(idx) < 0 or max(idx) >= npt:
                    continue            # 坏面直接丢，不让越界索引流下去
                for k in range(1, len(idx) - 1):
                    out[cur]["tris"].extend((idx[0], idx[k], idx[k + 1]))
    return out
