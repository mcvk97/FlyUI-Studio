"""OpenVSP 能力与参数总表（逆向，开发期工具）。

## 做什么

把 OpenVSP 3.42.3 对外暴露的东西抄一遍，形成"我们能映射什么"的地图：

1. **分析类型**：`ListAnalysis()` — CompGeom / MassProp / …
2. **几何类型**：每种 Geom 的全参数（组 / 名 / 默认值 / 官方描述）
3. **可写性**：关键组逐参数做"写 ×1.1 → Update → 读回"，区分输入参数与派生量

## 为什么

OpenVSP 的同一组参数里，一半是输入、一半是派生。写派生量不会报错，写后立即读
也一致，只有 `Update()` 之后才被求解器算回去——这正是 M3.5 之前机翼面积只剩
40%、后掠角从未生效的原因。这张表让"哪些能写"变成可查事实，而不是靠猜。

## 用法

    D:\\FlyUI\\runtime\\python39\\python.exe tools\\dump_openvsp.py

输出：
    tools/openvsp_capabilities.json      机读，供映射层引用
    docs/OpenVSP能力总表_20261105.md      人读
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

# AddGeom 接受的类型（多余的类型会被 try 过滤掉）
GEOM_TYPES = ["POD", "FUSELAGE", "WING", "BLANK", "STACK", "BODY_OF_REVOLUTION",
              "HUMAN", "PROP", "DISK", "ELLIPSOID"]

# 做可写性探测的组（其余组只记录参数名，避免探测耗时过长）
PROBE_GROUPS = {"WingGeom", "XSec", "XSecCurve", "Design", "Mass_Props",
                "Shape", "Sym", "EndCap", "Attach"}

# 禁止写入的参数：写了会改坐标系或做多次缩放，属于破坏性操作
SKIP_WRITE = {("XForm", "Scale"), ("XForm", "Last_Scale"),
              ("XForm", "Abs_Or_Relitive_flag")}

DELTA = 1.1
EPS = 1e-6


def boot():
    for p in (os.path.join(OPENVSP_PY, "openvsp"),
              os.path.join(OPENVSP_PY, "openvsp_config")):
        if os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)
    import openvsp_config
    openvsp_config._IGNORE_IMPORTS = True
    import openvsp as vsp
    return vsp


def probe(vsp, pid, group, name):
    """写 ×1.1 → Update → 读回，判断是否被求解器算回去。"""
    if (group, name) in SKIP_WRITE:
        return "跳过（破坏性）"
    before = vsp.GetParmVal(pid)
    target = before * DELTA if abs(before) > 1e-9 else 1.0
    try:
        vsp.SetParmVal(pid, target)
        vsp.Update()
        after = vsp.GetParmVal(pid)
    except Exception as e:                   # noqa: BLE001
        return f"异常 {type(e).__name__}"
    finally:
        try:
            vsp.SetParmVal(pid, before)
            vsp.Update()
        except Exception:                    # noqa: BLE001
            pass
    return "可写" if abs(after - before) > max(EPS, abs(before) * EPS) else "派生"


def dump_geom(vsp, gtype):
    vsp.ClearVSPModel()
    try:
        g = vsp.AddGeom(gtype)
    except Exception:                        # noqa: BLE001
        return None
    vsp.Update()

    groups = {}
    for pid in vsp.GetGeomParmIDs(g):
        grp = vsp.GetParmGroupName(pid)
        nm = vsp.GetParmName(pid)
        try:
            desc = vsp.GetParmDescript(pid) or ""
        except Exception:                    # noqa: BLE001
            desc = ""
        rec = {"name": nm, "value": round(vsp.GetParmVal(pid), 6), "desc": desc}
        if grp in PROBE_GROUPS:
            rec["writable"] = probe(vsp, pid, grp, nm)
        groups.setdefault(grp, []).append(rec)

    info = {"type": gtype, "num_params": sum(len(v) for v in groups.values()),
            "groups": groups}
    try:
        sid = vsp.GetXSecSurf(g, 0)
        info["num_xsec"] = vsp.GetNumXSec(sid)
        info["xsec_shapes"] = [vsp.GetXSecShape(vsp.GetXSec(sid, i))
                               for i in range(info["num_xsec"])]
    except Exception:                        # noqa: BLE001
        pass
    vsp.ClearVSPModel()
    return info


def dump_analyses(vsp):
    out = []
    try:
        names = list(vsp.ListAnalysis())
    except Exception:                        # noqa: BLE001
        return out
    for nm in names:
        try:
            vsp.SetAnalysisInputDefaults(nm)
            ins = list(vsp.GetAnalysisInputNames(nm))
        except Exception:                    # noqa: BLE001
            ins = []
        doc = ""
        try:
            doc = vsp.GetAnalysisDoc(nm) or ""
        except Exception:                    # noqa: BLE001
            doc = ""
        out.append({"name": nm, "inputs": ins, "doc": doc.strip()[:300]})
    return out


def render_md(payload):
    L = ["# OpenVSP 能力总表（自动生成）", "",
         f"版本：{payload['version']}　生成脚本：`tools/dump_openvsp.py`", "",
         "> 判据说明：**可写** = 输入参数，映射时可以写；**派生** = 写进去 `Update()` 后被求解器算回，只能读。", ""]

    L += ["## 1. 分析类型", "", "| 分析 | 输入参数 | 说明 |", "|---|---|---|"]
    for a in payload["analyses"]:
        L.append(f"| `{a['name']}` | {', '.join(a['inputs']) or '—'} | {(a['doc'] or '—')[:60]} |")

    L += ["", "## 2. 几何类型", "", "| 类型 | 参数数 | 关键组 |", "|---|---|---|"]
    for g in payload["geoms"]:
        keys = ", ".join(sorted(g["groups"].keys())[:10])
        L.append(f"| `{g['type']}` | {g['num_params']} | {keys} |")

    for g in payload["geoms"]:
        L += ["", f"## 3.{payload['geoms'].index(g) + 1} {g['type']}", ""]
        if "num_xsec" in g:
            L.append(f"截面数：{g['num_xsec']}　形状枚举：{g['xsec_shapes']}")
            L.append("")
        for grp in sorted(g["groups"]):
            items = g["groups"][grp]
            writable = [i for i in items if i.get("writable") == "可写"]
            if not writable:
                continue
            L.append(f"### {grp}（{len(items)} 个参数，可写 {len(writable)}）")
            L.append("")
            L.append("| 参数 | 默认值 | 可写性 | 官方说明 |")
            L.append("|---|---|---|---|")
            for i in items:
                w = i.get("writable", "—")
                L.append(f"| `{i['name']}` | {i['value']} | {w} | {(i['desc'] or '—')[:50]} |")
            L.append("")
    return "\n".join(L)


def main():
    vsp = boot()
    os.chdir(tempfile.mkdtemp(prefix="flyui-dump-"))

    payload = {"version": vsp.GetVSPVersion(),
               "analyses": dump_analyses(vsp),
               "geoms": []}
    for t in GEOM_TYPES:
        info = dump_geom(vsp, t)
        if info is None:
            print(f"跳过 {t}（AddGeom 不支持）")
            continue
        payload["geoms"].append(info)
        write = sum(1 for grp in info["groups"].values()
                    for i in grp if i.get("writable") == "可写")
        print(f"{t}: {info['num_params']} 参数，可写 {write}，截面 {info.get('num_xsec', '-')}")

    jp = os.path.join(ROOT, "tools", "openvsp_capabilities.json")
    with open(jp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)

    mp = os.path.join(os.path.dirname(ROOT), "docs", "OpenVSP能力总表_20261105.md")
    with open(mp, "w", encoding="utf-8") as f:
        f.write(render_md(payload))

    print(f"\nJSON: {jp}\nMarkdown: {mp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
