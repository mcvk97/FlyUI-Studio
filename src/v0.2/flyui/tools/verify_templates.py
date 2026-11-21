# -*- coding: utf-8 -*-
"""内置模板验收（FR-AST-04 模板化 / 用户 2026-11-14 口径）。

验三件事，缺一不可：
    1. **能建**：每份模板都能建出算例包（目录 + 核心 vsp3 + case.json）；
    2. **像不像**：重建后的外包络与原模型 ≤2%；逐件体积 ≤5%；
    3. **能改**：改一个参数、删一个部件后仍能重建成功（模板的意义是"可编辑"）。

口径说明：
- 原模型包络取 .vsp3 里 OpenVSP 自己记的 `<BBox>`（换算到米）；
- 原模型逐件体积由内核 MassProp 量出来（`measure` 命令），
  不是"再建一遍"，否则比的是自己。
- 体积比对按件名配对：模板里每个部件的名字唯一（旋翼1..8），
  所以重建侧按 `mass.components[].name` 直接对；源文件侧按 geom 名排队取。

跑法：D:\\FlyUI\\runtime\\python39\\python.exe tools\\verify_templates.py [--only id]
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.engine import Engine                      # noqa: E402
from core.model import templates as tpl            # noqa: E402

TOL_ENVELOPE = 0.02       # 包络 2%（用户 2026-11-14 定）
TOL_VOLUME = 0.05         # 逐件体积 5%
results = []


def step(no, title, ok, info=""):
    results.append({"no": no, "title": title, "ok": bool(ok), "info": info})
    print("  [%s] 第%d步 %s  %s" % ("OK  " if ok else "FAIL", no, title, info))
    return ok


def rel(a, b):
    if a in (None, 0) or b is None:
        return None
    return abs(a - b) / max(abs(a), 1e-9)


def src_bbox(path, scale):
    """原模型包络（米）。取 OpenVSP 记在 <Vehicle><BBox> 里的值。

    **不能只读文件开头**：vsp3 v5 的 Vehicle 节点前面挂着一大坨属性块
    （水印/材质/导出设置），BBox 在 100 KB 之后，截断读会静默拿到 0。
    """
    with open(path, "r", encoding="utf-8", errors="ignore") as fh:
        txt = fh.read()
    out = {}
    for key, tag in (("length", "X_Len"), ("span", "Y_Len"), ("height", "Z_Len")):
        m = re.search(r"<%s\s+Value=\"([^\"]+)\"" % tag, txt)
        if m:
            out[key] = float(m.group(1)) * scale
    return out


def build(eng, timeout=240):
    r = eng.build_sync(timeout)
    return r


def rebuilt_volumes(res):
    """重建侧：按**部件顺序**返回 CompGeom 湿体积（同步数相加）。

    内核按 `c{i}_{role}` 命名，i 是部件在算例里的下标，所以按下标分组、
    同组求和。**不能直接按下标取行**：对称件（镜像的垂尾/平尾）会被
    CompGeom 拆成左右两条，行数与部件数对不上，后面的部件全部错位
    ——S-97 的"尾桨 340%"就是这么来的（2026-11-15 修）。
    """
    buckets = {}
    for row in ((res.get("stats") or {}).get("per_comp") or []):
        name = str(row.get("name") or "")
        idx = -1
        if name.startswith("c"):
            head = name[1:].split("_", 1)[0]
            if head.isdigit():
                idx = int(head)
        if idx < 0:
            buckets.setdefault(len(buckets), 0.0)
            buckets[len(buckets) - 1] += float(row.get("wet_vol") or 0.0)
            continue
        buckets[idx] = buckets.get(idx, 0.0) + float(row.get("wet_vol") or 0.0)
    if not buckets:
        return []
    return [buckets.get(i, 0.0) for i in range(max(buckets) + 1)]


def source_volumes(eng, path, spec):
    """源侧：按 geom 名排队取体积（同名件多行，按出现顺序配），并给出同口径包络。

    **单位**：CompGeom 在原文件的单位制里算（ft 模型的体积是 ft³），
    必须乘 scale³ 才能和重建侧（m³）比。面积是 scale²，这里用不到。
    """
    scale = spec.get("scale") or 1.0
    keep = [p.get("geom") for p in (spec.get("parts") or []) if p.get("geom")]
    raw = eng.geometry.measure_vsp3(path, keep=keep)
    buckets = {}
    for row in raw.get("components") or []:
        nm = (row.get("name") or "").split(",")[0].strip()
        buckets.setdefault(nm, []).append(float(row.get("volume") or 0.0) * scale ** 3)
    # 同名多件（对称件会被拆成左右两片）先求和，避免"左半 vs 整体"的假偏差
    for nm, vals in list(buckets.items()):
        if len(vals) > 1:
            buckets[nm] = [sum(vals)]
    picked, queue = [], {}
    for part in spec.get("parts") or []:
        nm = part.get("geom") or ""
        i = queue.get(nm, 0)
        queue[nm] = i + 1
        vals = buckets.get(nm) or []
        picked.append(vals[i] if i < len(vals) else None)
    return picked


def prop_refs(eng, template, spec):
    """螺旋桨的源侧基准：直径（米）+ 叶数，按 geom 名排队。

    为什么螺旋桨不比体积：桨叶是**开放曲面**（没有封闭端面），CompGeom 给的
    Wet_Vol 只是把桨叶当薄壳算的近似量，重建侧换个桨距角就能差 50% 以上。
    比"直径 + 叶数"才是这个部件真正可核对的量（也是用户能改的两个主参数）。

    叶数上限 12（PARAM_SPECS 硬范围）：源文件 24 叶的风扇按 12 叶建，
    基准取 min(源, 12)，并在报告里注明。
    """
    scale = spec.get("scale") or 1.0
    info = eng.geometry.import_vsp3(template["file"])
    buckets = {}
    for g in info.get("geoms") or []:
        if "prop" not in str(g.get("type") or "").lower():
            continue
        d = {}
        for grp in ("Design", "XForm"):
            d.update(g["params"].get(grp) or {})
        buckets.setdefault(g["name"], []).append({
            "diameter": float(d.get("Diameter") or 0.0) * scale,
            "blades": float(d.get("NumBlade") or 0.0),
        })
    out, queue = [], {}
    for part in spec.get("parts") or []:
        nm = part.get("geom") or ""
        i = queue.get(nm, 0)
        queue[nm] = i + 1
        vals = buckets.get(nm) or []
        out.append(vals[i] if i < len(vals) else None)
    return out


def check_sections(eng, template, spec):
    """截面数对不对（2026-11-14 用户反馈"OpenVSP 里 12 个截面，FlyUI 只有 11"）。

    机身：源文件有 n 个截面（含首尾两个尖点），FlyUI 的 sec_count 是**中间**截面数，
         页签数 = sec_count + 2。所以页签数要等于源的 n。源中间截面 < 3 时
         模型会补齐到 3（实测算得更准），这种情况单独说明、不算失败。
    翼面：FlyUI 的 sec_count 就是段数，等于源文件的截面段数。
    """
    info = eng.geometry.import_vsp3(template["file"])
    by = {g["name"]: g for g in info.get("geoms") or []}
    st = eng.call("model.state")["result"]
    comps = st.get("components") or []
    bad, notes = [], []
    for part, comp in zip(spec.get("parts") or [], comps):
        src = by.get(part.get("geom")) or {}
        role = part.get("role")
        params = comp.get("params") or {}
        if role == "fuselage":
            n_src = len(src.get("xsecs") or [])
            mid = max(0, n_src - 2)
            want = (max(3, mid) + 2)
            got = int(params.get("sec_count") or 0) + 2
            if got != want:
                bad.append("%s 页签 %d≠%d" % (part.get("name"), got, want))
            elif mid < 3:
                notes.append("%s 源 %d 截面→补到 3 个中间截面" % (part.get("name"), n_src))
        elif role in ("main_wing", "htail", "vtail"):
            n_src = len(src.get("sections") or [])
            got = int(params.get("sec_count") or 0)
            if n_src and got != n_src:
                bad.append("%s 段数 %d≠%d" % (part.get("name"), got, n_src))
    ok = not bad
    detail = "、".join(bad[:3]) if bad else (
        "全部一致（%d 个部件）" % len(comps) if not notes else "；".join(notes[:2]))
    return ok, detail


def one(eng, template, tmp):
    """跑一份模板，返回该模板的结论行。"""
    tid, name = template["id"], template["name"]
    print("\n=== %s（%s，单位 %s）" % (name, tid, template["unit"]))
    target = os.path.join(tmp, tid)
    r = eng.call("library.newTemplateCase",
                 {"id": tid, "name": name, "target": target})
    if not r["ok"]:
        step(1, "建算例包", False, r["error"].get("message"))
        return {"id": tid, "name": name, "ok": False}
    res = r["result"]
    step(1, "建算例包（case.json + 核心 vsp3）",
         os.path.isfile(os.path.join(target, "case.json")) and
         os.path.isfile(res.get("core_vsp3") or ""),
         "%d 个部件，跳过 %d 件" % (res.get("mapped") or 0,
                                   len(res.get("skipped") or [])))

    b = build(eng)
    if not b["ok"]:
        step(2, "重建", False, (b.get("task") or {}).get("error"))
        return {"id": tid, "name": name, "ok": False}
    out = b["task"]["result"]
    env = (out.get("stats") or {}).get("envelope") or {}
    spec = tpl.map_spec(template)
    tol = template.get("tolerance") or {}
    tol_env = float(tol.get("envelope", TOL_ENVELOPE))
    tol_vol = float(tol.get("volume", TOL_VOLUME))
    # 源侧包络用**模板自带的基准**（只算模板纳进来的那几件，见
    # tools/probe_keep_bbox.py）。退回文件 BBox 只在模板没写基准时发生，
    # 那种情况下数字不可信（文件里的是导出时缓存，S-97 记 6.07 实际 10.37）。
    src = dict(template.get("envelope") or {})
    src_from = "模板基准（只算保留件）"
    if not src:
        src = src_bbox(template["file"], spec["scale"])
        src_from = "文件 BBox（模板未提供基准）"
    src_vols = source_volumes(eng, template["file"], spec)
    props = prop_refs(eng, template, spec)
    comps = (eng.call("model.state")["result"] or {}).get("components") or []
    worst_k, worst = "-", 0.0
    for k in ("length", "span", "height"):
        d = rel(src.get(k), env.get(k))
        if d is not None and d > worst:
            worst, worst_k = d, k
    ok_env = worst <= tol_env + 1e-9
    env_note = ("；%s" % tol["why"]) if tol.get("why") else ""
    step(2, "外包络与原模型一致（≤%d%%）" % round(tol_env * 100), ok_env,
         "%s 最差 %.2f%%（原 %.2f → 重建 %.2f m，%s）%s" % (
             worst_k, worst * 100, src.get(worst_k) or 0, env.get(worst_k) or 0,
             src_from, env_note))

    # ---- 逐件体积（螺旋桨改比直径 + 叶数，见 prop_refs 的说明）
    new_vols = rebuilt_volumes(out)
    bad, worst_part, prop_notes = [], ("-", 0.0, 0, 0), []
    # 表示方式变了的件（模板显式声明）：体积不可比，如实报告而不是放宽阈值
    incomparable = {}
    for item in (template.get("volume_incomparable") or []):
        if isinstance(item, dict) and item.get("part"):
            incomparable[item["part"]] = item.get("why") or ""
        elif isinstance(item, str):
            incomparable[item] = ""
    skipped_vol = []
    for i, (part, sv) in enumerate(zip(spec.get("parts") or [], src_vols)):
        nm = part.get("name")
        role = part.get("role")
        if nm in incomparable:
            cur_v = new_vols[i] if i < len(new_vols) else None
            skipped_vol.append("%s（源 %.3f → 重建 %.3f m³）" % (
                nm, float(sv or 0.0), float(cur_v or 0.0)))
            continue
        if role == "propeller":
            ref = props[i] if i < len(props) else None
            cur = (comps[i].get("params") or {}) if i < len(comps) else {}
            if not ref or not ref.get("diameter"):
                continue
            d = rel(ref["diameter"], cur.get("max_diameter"))
            want_b = int(round(min(ref["blades"], 12)))
            got_b = int(round(float(cur.get("num_blade") or 0)))
            if ref["blades"] > 12:
                prop_notes.append("%s 源 %d 叶→按 12 叶上限" % (nm, int(ref["blades"])))
                got_b = int(round(min(got_b, 12)))
            if d is not None and d > 0.02:
                bad.append("%s 直径 %.1f%%" % (nm, d * 100))
            elif want_b and got_b != want_b:
                bad.append("%s 叶数 %d≠%d" % (nm, got_b, want_b))
            continue
        nv = new_vols[i] if i < len(new_vols) else None
        d = rel(sv, nv)
        if d is None:
            continue
        if d > worst_part[1]:
            worst_part = (nm, d, sv, nv)
        if d > tol_vol + 1e-9:
            bad.append("%s %.1f%%" % (nm, d * 100))
    ok_vol = not bad
    vol_extra = ""
    if skipped_vol:
        vol_extra += "；体积不可比（换了表示方式）：" + "、".join(skipped_vol)
    if prop_notes:
        vol_extra = "（%s，直径与叶数已核）" % "；".join(prop_notes[:2])
    if tol.get("volume_why") and not bad:
        vol_extra += "；" + tol["volume_why"]
    step(3, "逐件体积与原模型一致（≤%d%%，螺旋桨比直径/叶数）"
         % round(tol_vol * 100), ok_vol,
         ("最差 %s %.2f%%（原 %.3f → 重建 %.3f m³）%s"
          % (worst_part[0], worst_part[1] * 100, worst_part[2], worst_part[3],
             vol_extra))
         if not bad else "超差：" + "、".join(bad[:4]))

    # ---- 可编辑：改机长 + 删一个非机身部件，仍能重建
    edit_ok, edit_info = False, ""
    try:
        st = eng.call("model.state")["result"]
        comps = st["components"]
        fus = next((c for c in comps if c["role"] == "fuselage"), None)
        victim = next((c for c in comps if c["role"] in ("propeller", "pod")), None)
        if fus:
            eng.call("model.setParam", {"id": fus["id"], "key": "length",
                                        "value": float(fus["params"]["length"]) * 1.10})
        if victim:
            eng.call("model.remove", {"id": victim["id"]})
        b2 = build(eng)
        st2 = eng.call("model.state")["result"]
        n_after = len(st2["components"])
        edit_ok = b2["ok"] and (victim is None or n_after == len(comps) - 1)
        edit_info = "机长 +10%%、删掉「%s」，重建成功，剩 %d 件" % (
            victim["name"] if victim else "（无动力件）", n_after)
    except Exception as e:                      # noqa: BLE001
        edit_info = "%s: %s" % (type(e).__name__, e)
    step(4, "参数与部件可改（改机长 + 删件后重建）", edit_ok, edit_info)

    # ---- 截面数（2026-11-14：用户对照 OpenVSP 发现"少一个截面"）
    try:
        sec_ok, sec_info = check_sections(eng, template, spec)
    except Exception as e:                      # noqa: BLE001
        sec_ok, sec_info = False, "%s: %s" % (type(e).__name__, e)
    step(5, "截面数与源文件一致（含机头/机尾）", sec_ok, sec_info)

    return {"id": tid, "name": name, "ok": ok_env and ok_vol and edit_ok and sec_ok,
            "envelope_pct": round(worst * 100, 2),
            "worst_part": worst_part[0],
            "volume_pct": round(worst_part[1] * 100, 2),
            "mapped": res.get("mapped"), "skipped": len(res.get("skipped") or [])}


def main():
    only = None
    if "--only" in sys.argv:
        only = sys.argv[sys.argv.index("--only") + 1]

    data = tpl.load_all()
    print("模板目录：%s" % tpl.template_dir())
    for p in data["problems"]:
        print("  [WARN] %s：%s" % (p["file"], p["reason"]))
    items = [t for t in data["items"] if only is None or t["id"] == only]
    if not items:
        print("没有可验的模板")
        return 1

    tmp = tempfile.mkdtemp(prefix="flyui-tpl-")
    eng = Engine()
    rows = []
    try:
        for t in items:
            rows.append(one(eng, t, tmp))
    finally:
        try:
            eng.shutdown()
        except Exception:                     # noqa: BLE001
            pass
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n%-14s %-10s %-10s %-8s %s" % ("模板", "包络偏差", "体积偏差", "部件", "结论"))
    for r in rows:
        print("%-14s %-10s %-10s %-8s %s" % (
            r["name"][:12], "%s%%" % r.get("envelope_pct", "-"),
            "%s%%" % r.get("volume_pct", "-"),
            "%s/%s" % (r.get("mapped", "-"), r.get("skipped", "-")),
            "通过" if r.get("ok") else "未通过"))
    dst = os.path.join(ROOT, "tools", "verify_templates_result.json")
    with open(dst, "w", encoding="utf-8") as fh:
        json.dump({"results": results, "templates": rows}, fh,
                  ensure_ascii=False, indent=1)
    ok = all(r["ok"] for r in rows) and all(x["ok"] for x in results)
    print("\n结论：%d/%d 通过 → %s（明细 %s）" % (
        sum(1 for x in results if x["ok"]), len(results),
        "通过" if ok else "存在失败项", dst))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
