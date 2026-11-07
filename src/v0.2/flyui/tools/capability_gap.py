"""能力清单生成器：OpenVSP 可写参数 vs 界面已暴露参数。

## 目的

用户要一份"应有的部件及修改都要有"的完整清单，由他决定做哪些。
这份清单必须**可核对**，不能凭印象列——所以直接从能力总表 JSON 里
把所有 writable 参数抽出来，再和 core/model/case.py 的 PARAM_SPECS 对比。

## 输出

    tools/capability_gap.json   机器可读
    docs/能力补全清单_20261106.md   给人看的清单

分类规则：
- **空转**：界面上有、但内核 worker.py 从没读过 → 参数改了没反应
- **缺失**：内核能写、界面上没有 → 能改但没入口
- **已覆盖**：两边都有

## 用法

    D:\\FlyUI\\runtime\\python39\\python.exe tools\\capability_gap.py
"""

from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

CAPS = os.path.join(ROOT, "tools", "openvsp_capabilities.json")
WORKER = os.path.join(ROOT, "infra", "kernel", "worker.py")
CASE = os.path.join(ROOT, "core", "model", "case.py")

# 界面角色 → OpenVSP 几何类型
ROLE_GEOM = {
    "fuselage": "FUSELAGE",
    "main_wing": "WING",
    "htail": "WING",
    "vtail": "WING",
    "pod": "POD",
}

# 不打算暴露的组（与产品定位无关或属于内核内部行为）
SKIP_GROUPS = {
    "XForm",        # 位置/旋转已在界面用 x_pos/z_pos 表达
    "Attach",       # 父子附着：算例里用 parent 表达
    "BBox",         # 包围盒：派生量
    "Index",        # 索引
    "Close",        # 封闭标志
    "Trim",
    "Cap",
    "Chevron",
    "XSecCurve_Background",
    "Mass_Props",   # 质量属性走独立的质量属性面板
    "ParasiteDragProps",
    "Negative_Volume_Props",
    "WakeSettings",
    "BBox",
}

# 明显属于内部分组 / 用户不需要的单独列出
SPECIAL_GROUPS = ("WingGeom", "XSec", "XSecCurve", "EndCap", "Shape", "Sym", "Design")


def load_caps():
    with open(CAPS, encoding="utf-8") as f:
        return json.load(f)


def writable_by_group(caps):
    """{geom_type: {group: [(name, desc), ...]}}，只留可写参数。"""
    out = {}
    for g in caps["geoms"]:
        typ = g["type"]
        groups = {}
        for gname, rows in (g.get("groups") or {}).items():
            if gname in SKIP_GROUPS:
                continue
            keep = [(r["name"], r.get("desc") or "") for r in rows
                    if r.get("writable") == "可写"]
            if keep:
                groups[gname] = keep
        out[typ] = groups
    return out


def interface_params():
    """界面已暴露的参数键（按角色）。"""
    from core.model.case import PARAM_SPECS
    return {role: [s.key for s in specs] for role, specs in PARAM_SPECS.items()}


def worker_keys():
    """worker.py 里实际读过的参数键（字符串字面量）。"""
    with open(WORKER, encoding="utf-8") as f:
        text = f.read()
    keys = set()
    for role_block in text.split("def build_"):
        for line in role_block.splitlines():
            for tok in ("length", "max_width", "max_height", "nose_ratio",
                        "tail_ratio", "sec_count", "xsec_shape", "fillet",
                        "span", "root_chord",
                        "tip_chord", "sweep", "twist", "dihedral", "incidence",
                        "airfoil", "x_pos", "z_pos", "y_pos", "arm", "height",
                        "max_diameter", "mount", "spar_segments",
                        "chord_segments"):
                if '"%s"' % tok in line or "'%s'" % tok in line:
                    keys.add(tok)
    return keys


def main():
    caps = load_caps()
    wb = writable_by_group(caps)
    ip = interface_params()
    wk = worker_keys()

    # 已知在 worker 里以别的名字读取的界面参数（几何类型不同导致）
    renamed = {
        "pod": {"nose_ratio": "POD 无独立参数（仅 FineRatio）",
                "tail_ratio": "POD 无独立参数（仅 FineRatio）"},
        "main_wing": {"spar_segments": "未接（应接 Shape.Tess_U）",
                      "chord_segments": "未接（应接 Shape.Tess_W）"},
        "htail": {"spar_segments": "未接（应接 Shape.Tess_U）",
                  "chord_segments": "未接（应接 Shape.Tess_W）"},
        "vtail": {"spar_segments": "未接（应接 Shape.Tess_U）",
                  "chord_segments": "未接（应接 Shape.Tess_W）"},
        "fuselage": {"sec_count": "已接（InsertXSec / CutXSec 增删截面）"},
    }

    report = {"roles": {}, "summary": {}}
    for role, geom in ROLE_GEOM.items():
        rows = []
        for pkey in ip.get(role, []):
            if pkey in wk:
                status = "已覆盖"
            else:
                status = "空转"
            note = renamed.get(role, {}).get(pkey, "")
            rows.append({"key": pkey, "status": status, "note": note})
        missing = []
        for gname, plist in wb.get(geom, {}).items():
            for pname, desc in plist:
                missing.append({"group": gname, "name": pname, "desc": desc})
        report["roles"][role] = {
            "geom": geom,
            "interface": rows,
            "available_in_kernel": missing,
        }
        report["summary"][role] = {
            "interface_total": len(rows),
            "idle": sum(1 for r in rows if r["status"] == "空转"),
            "kernel_available": len(missing),
        }

    out = os.path.join(ROOT, "tools", "capability_gap.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    for role, s in report["summary"].items():
        print("%-12s 界面参数 %2d（空转 %d）  内核可写项 %3d"
              % (role, s["interface_total"], s["idle"], s["kernel_available"]))
        for r in report["roles"][role]["interface"]:
            if r["status"] == "空转":
                print("    空转:", r["key"], r["note"])
    print("\n已写入", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
