"""截面编辑实现的最后两个前置探测（开发用）。

1. **追加站位插在哪**：加一个中间站位时，插在末尾（保住已有站位的编号含义）
   还是插在机头后面（现有 worker 的做法）？后者会让"第N站位"整体错位——
   界面里逐站位编辑时这是致命的。

2. **首尾截面改形状**：把机头尖点（XS_POINT）改成实体截面，能不能得到钝头？
   长度语义会怎么变？

3. **逐站位形状的隔离性复核**：改一个站位的形状，其余站位的形状保持不变吗？
   （第一轮已初步验证，这里连同"改形状后宽高参数名变化"一起复核）

用法：
    D:\\FlyUI\\runtime\\python39\\python.exe tools\\probe_section_append.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

OPENVSP_PY = os.environ.get("FLYUI_OPENVSP_PY", r"D:\OpenVSP-3.42.3-win64\python")


def _boot():
    for p in (os.path.join(OPENVSP_PY, "openvsp"),
              os.path.join(OPENVSP_PY, "openvsp_config")):
        if os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)
    import openvsp_config
    openvsp_config._IGNORE_IMPORTS = True
    import openvsp as vsp
    return vsp


def _setp(vsp, gid, group, name, value, idx=0):
    ids = [pid for pid in vsp.GetGeomParmIDs(gid)
           if vsp.GetParmGroupName(pid) == group and vsp.GetParmName(pid) == name]
    if len(ids) <= idx:
        return False
    vsp.SetParmVal(ids[idx], float(value))
    return True


def _sections(vsp, g):
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)
    rows = []
    for i in range(n):
        xs = vsp.GetXSec(sid, i)
        row = {"i": i, "shape": vsp.GetXSecShape(xs)}
        for nm in ("XLocPercent", "Ellipse_Width", "Ellipse_Height",
                   "RoundedRect_Width", "RoundedRect_Height"):
            try:
                row[nm] = round(float(vsp.GetParmVal(vsp.GetXSecParm(xs, nm))), 4)
            except Exception:   # noqa: BLE001
                row[nm] = None
        rows.append(row)
    return rows


def q1_append_index(vsp):
    """在末尾追加一个中间站位：插在哪个索引能加出来且不影响已有站位编号。"""
    out = []
    for n_before in (5, 6, 7):
        vsp.ClearVSPModel()
        g = vsp.AddGeom("FUSELAGE")
        vsp.Update()
        sid = vsp.GetXSecSurf(g, 0)
        before = _sections(vsp, g)
        # 末位中间截面（= n_before-2）之后再插 → 新站位落在最后
        for idx in (n_before - 2, n_before - 1):
            vsp.ClearVSPModel()
            g = vsp.AddGeom("FUSELAGE")
            vsp.Update()
            try:
                vsp.InsertXSec(g, idx, vsp.XS_ELLIPSE)
                vsp.Update()
                added = vsp.GetNumXSec(vsp.GetXSecSurf(g, 0)) - n_before
            except Exception as e:      # noqa: BLE001
                out.append({"n_before": n_before, "index": idx,
                            "error": str(e)[:80], "added": 0})
                continue
            after = _sections(vsp, g)
            # 已有站位的 XLocPercent 保持不变 → 编号含义没漂
            locs_before = [r["XLocPercent"] for r in before]
            locs_after = [r["XLocPercent"] for r in after]
            out.append({
                "n_before": n_before, "index": idx, "added": added,
                "locs_before": locs_before,
                "locs_after": locs_after,
                "kept_positions": (len(locs_after) > len(locs_before)
                                   and locs_after[:len(locs_before) - 2]
                                   == locs_before[1:-1]),
            })
    return out


def q2_end_shape(vsp):
    """把机头尖点改成实体截面：能不能加出来？长度语义怎么变？"""
    out = []
    for idx, label in ((0, "机头"), (-1, "机尾")):
        vsp.ClearVSPModel()
        g = vsp.AddGeom("FUSELAGE")
        _setp(vsp, g, "Design", "Length", 8.5)
        vsp.Update()
        sid = vsp.GetXSecSurf(g, 0)
        n = vsp.GetNumXSec(sid)
        target = idx if idx >= 0 else n - 1
        before = _sections(vsp, g)
        try:
            vsp.ChangeXSecShape(sid, target, vsp.XS_ELLIPSE)
            vsp.Update()
            ok = True
            err = ""
        except Exception as e:      # noqa: BLE001
            ok = False
            err = str(e)[:120]
        after = _sections(vsp, g)
        # 长度是否还是 8.5（首尾截面改成实体后长度语义可能变）
        length = None
        try:
            length = round(float(vsp.GetParmVal(
                [pid for pid in vsp.GetGeomParmIDs(g)
                 if vsp.GetParmGroupName(pid) == "Design"
                 and vsp.GetParmName(pid) == "Length"][0])), 4)
        except Exception:   # noqa: BLE001
            pass
        out.append({"which": label, "index": target, "ok": ok, "error": err,
                    "shapes_before": [r["shape"] for r in before],
                    "shapes_after": [r["shape"] for r in after],
                    "length_param": length})
    return out


def q3_shape_isolation(vsp):
    """改一个站位的形状，其余站位形状不变；切形状后宽高参数名跟着变。"""
    vsp.ClearVSPModel()
    g = vsp.AddGeom("FUSELAGE")
    vsp.Update()
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)
    before = _sections(vsp, g)
    vsp.ChangeXSecShape(sid, 2, vsp.XS_ROUNDED_RECTANGLE)
    vsp.Update()
    # 改形状后必须重设宽高（参数名变了）
    vsp.SetXSecWidthHeight(vsp.GetXSec(sid, 2), 1.7, 2.1)
    vsp.Update()
    after = _sections(vsp, g)
    return {"before": before, "after": after,
            "others_unchanged": ([r["shape"] for r in before][0]
                                 == [r["shape"] for r in after][0]
                                 and [r["shape"] for r in before][-1]
                                 == [r["shape"] for r in after][-1]),
            "sec2_width_after": after[2]["RoundedRect_Width"],
            "sec2_height_after": after[2]["RoundedRect_Height"]}


def q4_copy_paste_scope(vsp):
    """CopyXSec/PasteXSec 复制的是什么？会不会把邻站的形状也带过去？"""
    vsp.ClearVSPModel()
    g = vsp.AddGeom("FUSELAGE")
    vsp.Update()
    sid = vsp.GetXSecSurf(g, 0)
    n = vsp.GetNumXSec(sid)
    # 把第 1 站位改成圆角矩形，复制给第 3 站位
    vsp.ChangeXSecShape(sid, 1, vsp.XS_ROUNDED_RECTANGLE)
    vsp.Update()
    vsp.SetXSecWidthHeight(vsp.GetXSec(sid, 1), 1.3, 1.6)
    vsp.Update()
    before = _sections(vsp, g)
    try:
        vsp.CopyXSec(g, 1)
        vsp.PasteXSec(g, 3)
        vsp.Update()
        ok = True
        err = ""
    except Exception as e:      # noqa: BLE001
        ok = False
        err = str(e)[:120]
    after = _sections(vsp, g)
    return {"ok": ok, "error": err,
            "shapes_before": [r["shape"] for r in before],
            "shapes_after": [r["shape"] for r in after],
            "widths_before": [r["Ellipse_Width"] for r in before],
            "widths_after": [r["Ellipse_Width"] for r in after],
            "rr_widths_after": [r["RoundedRect_Width"] for r in after]}


def main():
    vsp = _boot()
    os.chdir(tempfile.mkdtemp(prefix="flyui-append-"))
    out = {"openvsp": vsp.GetVSPVersion()}
    out["q1_append_index"] = q1_append_index(vsp)
    out["q2_end_shape"] = q2_end_shape(vsp)
    out["q3_shape_isolation"] = q3_shape_isolation(vsp)
    out["q4_copy_paste_scope"] = q4_copy_paste_scope(vsp)
    path = os.path.join(ROOT, "tools", "probe_section_append_result.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
