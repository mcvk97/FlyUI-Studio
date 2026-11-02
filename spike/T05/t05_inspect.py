# -*- coding: utf-8 -*-
"""
R12-TV-05 STEP 结构自检（不依赖 CAD）

在"你手动用 CAD 打开"之外，先把 STEP 文件本身能查的都查掉：
    文件完整性 / 实体类型分布（是实体还是散面）/ 引用完整性 / 单位声明 / 坐标尺度
再对比 EXPORT_STEP 与 EXPORT_STEP_STRUCTURE 两种导出模式。

用法：
    python t05_inspect.py inspect <file.stp> [...]
    python t05_inspect.py export <outdir>      # 两种模式各导一份再对比
"""

import os
import re
import sys
import json
import collections

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "T01"))
import vspcore as core

ENT_RE = re.compile(r"^#(\d+)\s*=\s*(.*?);\s*$", re.S | re.M)
TYPE_RE = re.compile(r"([A-Z_][A-Z0-9_]{2,})\s*\(")
REF_RE = re.compile(r"#(\d+)")


def parse_step(path):
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        text = f.read()

    info = {
        "file": os.path.basename(path),
        "bytes": os.path.getsize(path),
        "has_header": text.lstrip().startswith("ISO-10303-21;"),
        "has_trailer": "END-ISO-10303-21;" in text,
        "file_schema": None,
        "length_unit": None,
        "n_entities": 0,
        "types": {},
        "n_dangling_refs": 0,
        "dangling_samples": [],
        "n_pts": 0,
        "bbox_min": None,
        "bbox_max": None,
    }

    m = re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", text)
    if m:
        info["file_schema"] = m.group(1)

    # 长度单位：找 GLOBAL_UNIT_ASSIGNED_CONTEXT 引用的第一个实体，读它是 SI_UNIT 还是 CONVERSION_BASED
    ids = {}
    for m in ENT_RE.finditer(text):
        ids[int(m.group(1))] = m.group(2).strip()
    info["n_entities"] = len(ids)

    types = collections.Counter()
    for body in ids.values():
        for t in TYPE_RE.findall(body):
            types[t] += 1
    info["types"] = dict(types.most_common(30))

    # 单位
    gctx = re.search(r"GLOBAL_UNIT_ASSIGNED_CONTEXT\s*\(\s*\(\s*#(\d+)", text)
    if gctx:
        body = ids.get(int(gctx.group(1)), "")
        if "CONVERSION_BASED_UNIT" in body:
            u = re.search(r"CONVERSION_BASED_UNIT\s*\(\s*'([^']+)'", body)
            info["length_unit"] = u.group(1) + "（换算型）" if u else "换算型"
        elif ".MILLI." in body:
            info["length_unit"] = "mm"
        elif ".METRE." in body:
            info["length_unit"] = "m"
        else:
            info["length_unit"] = body[:80]

    # 引用完整性
    defined = set(ids)
    refs = set()
    for body in ids.values():
        for r in REF_RE.findall(body):
            refs.add(int(r))
    dangling = sorted(refs - defined)
    info["n_dangling_refs"] = len(dangling)
    info["dangling_samples"] = dangling[:5]

    # 坐标范围
    pts = re.findall(r"CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\(\s*([-\d.E+]+)\s*,\s*([-\d.E+]+)\s*,\s*([-\d.E+]+)\s*\)", text)
    info["n_pts"] = len(pts)
    if pts:
        xs = [float(p[0]) for p in pts]
        ys = [float(p[1]) for p in pts]
        zs = [float(p[2]) for p in pts]
        info["bbox_min"] = [round(min(xs), 3), round(min(ys), 3), round(min(zs), 3)]
        info["bbox_max"] = [round(max(xs), 3), round(max(ys), 3), round(max(zs), 3)]

    # 几何顶层类型（决定是"实体"还是"散面"）
    key = ["MANIFOLD_SOLID_BREP", "CLOSED_SHELL", "OPEN_SHELL",
           "SHELL_BASED_SURFACE_MODEL", "ADVANCED_FACE", "GEOMETRIC_SET",
           "SHAPE_REPRESENTATION", "MAPPED_ITEM"]
    info["geometry"] = {k: types.get(k, 0) for k in key}
    return info


def verdict(info):
    """把结构特征翻译成一句判断。"""
    g = info["geometry"]
    if g["MANIFOLD_SOLID_BREP"] > 0:
        kind = "实体（MANIFOLD_SOLID_BREP）"
    elif g["CLOSED_SHELL"] > 0:
        kind = "封闭壳（CLOSED_SHELL，未组装为实体）"
    elif g["SHELL_BASED_SURFACE_MODEL"] > 0:
        kind = "曲面模型（SHELL_BASED_SURFACE_MODEL，非实体）"
    elif g["ADVANCED_FACE"] > 0:
        kind = "散面（只有 ADVANCED_FACE）"
    else:
        kind = "无几何"
    ok = info["has_header"] and info["has_trailer"] and info["n_dangling_refs"] == 0
    return kind, ok


def cmd_inspect(files):
    out = []
    for p in files:
        if not os.path.exists(p):
            print("跳过（不存在）：%s" % p)
            continue
        info = parse_step(p)
        kind, ok = verdict(info)
        out.append({"path": p, "info": info, "kind": kind, "structurally_ok": ok})
        print("\n=== %s ===" % os.path.basename(p))
        print("  大小            : %.2f MB" % (info["bytes"] / 1048576.0))
        print("  头/尾完整       : %s / %s" % (info["has_header"], info["has_trailer"]))
        print("  schema          : %s" % info["file_schema"])
        print("  长度单位        : %s" % info["length_unit"])
        print("  实体总数        : %d" % info["n_entities"])
        print("  引用悬空        : %d %s" % (info["n_dangling_refs"], info["dangling_samples"] or ""))
        print("  几何体形态      : %s" % kind)
        print("  面数(ADVANCED_FACE): %d   封闭壳: %d" % (
            info["geometry"]["ADVANCED_FACE"], info["geometry"]["CLOSED_SHELL"]))
        print("  点数为 %d，包络 %s .. %s" % (info["n_pts"], info["bbox_min"], info["bbox_max"]))
    return out


def cmd_export(outdir):
    """同一模型分别用 EXPORT_STEP 与 EXPORT_STEP_STRUCTURE 导出，比较结构差异。"""
    os.makedirs(outdir, exist_ok=True)
    os.chdir(outdir)
    vsp = core.bootstrap()
    vsp.ClearVSPModel()
    core.build_ac_gold(vsp)
    vsp.Update()
    core.purge_mesh(vsp)

    res = {}
    for label, code, fn in (("STEP", vsp.EXPORT_STEP, "ac_gold.stp"),
                            ("STEP_STRUCTURE", vsp.EXPORT_STEP_STRUCTURE, "ac_gold_structure.stp")):
        p = os.path.join(outdir, fn)
        try:
            vsp.ExportFile(p, vsp.SET_ALL, code)
            core.purge_mesh(vsp)
            info = parse_step(p)
            kind, ok = verdict(info)
            res[label] = {"file": fn, "info": info, "kind": kind, "structurally_ok": ok}
            print("\n[%s] %s  %.0f KB  单位=%s  形态=%s  面数=%d  引用悬空=%d"
                  % (label, fn, info["bytes"] / 1024, info["length_unit"], kind,
                     info["geometry"]["ADVANCED_FACE"], info["n_dangling_refs"]))
        except Exception as e:
            res[label] = {"error": "%s: %s" % (type(e).__name__, e)}
            print("\n[%s] 导出失败：%s" % (label, e))

    with open("t05_structure.json", "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    return res


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    mode = sys.argv[1]
    if mode == "inspect":
        res = cmd_inspect(sys.argv[2:])
        with open(os.path.join(HERE, "artifacts", "t05_inspect.json"), "w",
                  encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)
    elif mode == "export":
        cmd_export(os.path.abspath(sys.argv[2]))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    os.makedirs(os.path.join(HERE, "artifacts"), exist_ok=True)
    sys.exit(main())
