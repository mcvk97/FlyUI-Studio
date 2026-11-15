"""量"只保留模板纳进来的那些件"时的原模型包围盒。

为什么需要：模板是整机的**子集**（未开发类型被跳过），拿整机 BBox 比包络
会永远差一截。而两条现成的路都走不通：

  · 文件里 `<Vehicle><BBox>` 是导出时缓存的，源模型改过就不准
    （S-97 记 6.07，实际旋翼翼展 10.37）；
  · `GetGeomBBoxMin/Max` 对镜像件/旋转件只覆盖原始那半边
    （JOBY 主翼量出 8.0，实际 12.5）；`ExportFile(..., SET_SHOWN, ...)`
    实测完全不尊重显示集。

所以这里用最实在的一条：读入 → **删掉不保留的件** → 导出 STL → 量顶点。
删件只在一次性探测里做（产品代码不做：删带子件的父件会让父子链失效，
倾斜翼模型会直接崩内核），结果写进模板 JSON 的 `envelope` 字段当基准。

用法：python tools/probe_keep_bbox.py [--only <id>]
"""
import json
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _vsp():
    sys.path.insert(0, r"D:\OpenVSP-3.42.3-win64\python\openvsp")
    sys.path.insert(0, r"D:\OpenVSP-3.42.3-win64\python\openvsp_config")
    import openvsp_config
    openvsp_config._IGNORE_IMPORTS = True
    import openvsp
    return openvsp


def _children(vsp, gid, depth=0):
    names = []
    try:
        names.append(vsp.GetGeomName(gid))
    except Exception:               # noqa: BLE001
        return names
    if depth > 6:
        return names
    try:
        kids = vsp.GetGeomChildren(gid)
    except Exception:               # noqa: BLE001
        kids = []
    for k in kids or []:
        names.extend(_children(vsp, k, depth + 1))
    return names


def _subtree(vsp, gid, alive_set, depth=0):
    """子树里还活着的件名（失效 id 直接跳过，不报错）。"""
    if gid not in alive_set or depth > 8:
        return []
    try:
        names = [vsp.GetGeomName(gid)]
    except Exception:               # noqa: BLE001
        return []
    try:
        kids = vsp.GetGeomChildren(gid) or []
    except Exception:               # noqa: BLE001
        kids = []
    for k in kids:
        names.extend(_subtree(vsp, k, alive_set, depth + 1))
    return names


def keep_bbox(vsp, path, keep, tmp):
    vsp.ClearVSPModel()
    vsp.ReadVSPFile(path)
    vsp.Update()
    # 从后往前删；一棵子树里只要还有保留件就整棵留着。
    # **必须每轮重新取 FindGeoms**：删父件会顺带删子件，列表里的 id 随即失效，
    # 拿失效 id 递归 GetGeomChildren 会刷一屏 Error Code 1（JOBY/倾斜翼踩过）。
    for _round in range(12):
        alive = [g for g in vsp.FindGeoms()]
        alive_set = set(alive)
        victims = []
        for g in alive:
            try:
                nm = vsp.GetGeomName(g)
            except Exception:       # noqa: BLE001
                continue
            if nm in keep:
                continue
            if any(x in keep for x in _subtree(vsp, g, alive_set)):
                continue
            victims.append(g)
        if not victims:
            break
        for g in victims[::-1]:
            try:
                vsp.DeleteGeom(g)
            except Exception:       # noqa: BLE001
                pass
    vsp.Update()
    out = os.path.join(tmp, "keep_%d.stl" % os.getpid())
    if os.path.exists(out):
        os.remove(out)
    vsp.ExportFile(out, vsp.SET_ALL, vsp.EXPORT_STL)
    raw = open(out, "r", errors="ignore").read()
    pts = [(float(m[0]), float(m[1]), float(m[2])) for m in
           re.findall(r"vertex\s+([-\d.eE+]+)\s+([-\d.eE+]+)\s+([-\d.eE+]+)", raw)]
    vsp.ClearVSPModel()
    if not pts:
        return None
    lo = [min(p[i] for p in pts) for i in range(3)]
    hi = [max(p[i] for p in pts) for i in range(3)]
    return {"length": hi[0] - lo[0], "span": hi[1] - lo[1],
            "height": hi[2] - lo[2], "x0": lo[0], "y0": lo[1], "z0": lo[2]}


def main():
    from core.model import templates as tpl
    only = None
    if "--only" in sys.argv:
        only = sys.argv[sys.argv.index("--only") + 1]
    vsp = _vsp()
    tmp = tempfile.mkdtemp()
    data = tpl.load_all()
    report = {}
    for t in data["items"]:
        if only and t["id"] != only:
            continue
        spec = tpl.map_spec(t)
        keep = [p["geom"] for p in spec.get("parts") or [] if p.get("geom")]
        bb = keep_bbox(vsp, os.path.abspath(t["file"]), keep, tmp)
        sc = spec.get("scale") or 1.0
        if bb:
            bb = {k: round(v * sc, 4) for k, v in bb.items()}
        report[t["id"]] = bb
        print("%-14s keep=%s -> %s" % (t["id"], keep,
                                       {k: round(v, 2) for k, v in (bb or {}).items()}))
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
