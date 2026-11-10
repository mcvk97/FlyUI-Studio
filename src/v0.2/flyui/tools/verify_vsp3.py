# -*- coding: utf-8 -*-
"""vsp3 互操作验收（FR-EXP-03 + ACC-02 往返一致性）。

验的是三件可测量的事：
    1. **能导出**：整机建完写得出 .vsp3，部件数与算例一致，文件名/部件名保留；
    2. **能回读**：导出的文件再被 OpenVSP 读回来，几何量（包络/体积/面积）不漂；
    3. **能反解**：读回后逐参数与原算例一致（这是"可再编辑"的前提）。

不验的：文件字节是否相同——vsp3 里每个 geom 有随机 ID，字节比对没有意义。

跑法：D:\\FlyUI\\runtime\\python39\\python.exe tools\\verify_vsp3.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.engine import Engine  # noqa: E402

TOL_GEOM = 0.001      # 包络 / 体积：0.1%（ACC-02 口径）
TOL_PARAM = 1e-6      # 参数逐项
results = []


def step(no, title, ok, info=""):
    results.append({"no": no, "title": title, "ok": bool(ok), "info": info})
    print("  [%s] 第%d步 %s  %s" % ("OK  " if ok else "FAIL", no, title, info))
    return ok


def wait(eng, tid, timeout=180.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = eng.call("task.status", {"task_id": tid})["result"]
        if st["state"] in ("succeeded", "failed", "canceled", "rejected"):
            return st
        time.sleep(0.05)
    return {"state": "timeout"}


def rel(a, b):
    return abs(a - b) / max(abs(a), 1e-9)


def build(eng):
    r = eng.build_sync(120)
    if not r["ok"]:
        raise RuntimeError("重建失败：%s" % (r.get("task") or {}).get("error"))
    return r["task"]["result"]


def params_of(eng):
    """按**部件顺序**取参数。

    不能按名字做键：反解出来的件名是"发动机短舱 / 发动机短舱2"，
    而模板里叫"左短舱 / 右短舱"；名字本来就该由用户重起，不是一致性指标。
    """
    r = eng.call("model.state")
    return [(c["role"], dict(c["params"])) for c in r["result"]["components"]]


def volumes(res):
    """按部件顺序返回体积（不按名字：反解后件名会变，见 params_of 的说明）。"""
    return [(row.get("role"), row.get("volume_m3"))
            for row in (res.get("mass") or {}).get("components") or []]


def main():
    tmp = tempfile.mkdtemp(prefix="flyui-vsp3-")
    case_dir = os.path.join(tmp, "case")
    eng = Engine()
    try:
        eng.new_case(name="vsp3 验收", template="ga", path=case_dir)
        base = build(eng)
        env0 = dict(base["stats"]["envelope"])
        vol0 = volumes(base)
        par0 = params_of(eng)
        n_comp = len(par0)

        # ---- 1 导出（含中文 + 空格路径，FR-PRJ-08）----
        cn_dir = os.path.join(tmp, u"中文 目录")
        os.makedirs(cn_dir, exist_ok=True)
        target = os.path.join(cn_dir, u"模型 方案A.vsp3")
        r = eng.call("export.vsp3", {"path": target})
        st = wait(eng, r["result"]["task_id"]) if r["ok"] else {"state": "submit-failed"}
        ok = st["state"] == "succeeded" and os.path.isfile(target)
        step(1, "导出 .vsp3（中文+空格路径）", ok,
             "state=%s size=%s" % (st["state"],
                                   os.path.getsize(target) if os.path.isfile(target) else -1))
        if not ok:
            return finish(eng)

        res = st.get("result") or {}
        geoms = res.get("geoms") or []
        # 写后自检：内核回读确认过才算导出成功（2026-11-10 用户报"打不开"后加的）
        step(2, "导出结果带回读自检标记", bool(res.get("verified")),
             "verified=%s（%s）" % (res.get("verified"), res.get("verify_detail")))
        tmps = [f for f in os.listdir(os.path.dirname(target)) if f.endswith(".tmp")]
        step(3, "目标目录无 .tmp 残留（原子替换）", not tmps, "残留 %d 个" % len(tmps))
        step(4, "部件数与算例一致", len(geoms) == n_comp,
             "vsp3 %d / 算例 %d" % (len(geoms), n_comp))

        names = [g.get("name") for g in geoms]
        keep = all(n and ("_" in n) for n in names) and len(set(names)) == len(names)
        step(5, "部件名唯一且可辨认（c{i}_{role}）", keep, "、".join(names))

        # ---- 3.5 每个部件在 OpenVSP 里默认"显示" ----
        # CompGeom 会把源 geom 挪进 Not_Shown，导出前必须拨回（2026-11-10 用户实测）
        info0 = eng.geometry.import_vsp3(target)
        hidden = [g.get("name") for g in (info0.get("geoms") or [])
                  if not g.get("shown", True)]
        step(6, "部件在 OpenVSP 里默认显示（Shown 集）", not hidden,
             "全部显示" if not hidden else "被隐藏：%s" % "、".join(hidden[:4]))

        # ---- 4 文件确实是 OpenVSP 工程（XML + 版本号）----
        with open(target, "rb") as fh:
            head = fh.read(200)
        step(7, "文件是 OpenVSP 工程（XML/Vsp_Geometry）",
             head.startswith(b"<?xml") and b"Vsp_Geometry" in head,
             repr(head[:48]))

        # ---- 5 覆盖写（同名再导一次不应失败）----
        r = eng.call("export.vsp3", {"path": target})
        st2 = wait(eng, r["result"]["task_id"]) if r["ok"] else {"state": "submit-failed"}
        step(8, "同名文件可覆盖写出", st2["state"] == "succeeded",
             "state=%s" % st2["state"])

        # ---- 6 回读：几何量不漂 ----
        info = eng.geometry.import_vsp3(target)
        step(9, "OpenVSP 能回读该文件", (info.get("count") or 0) == n_comp,
             "回读 %s 个 geom" % info.get("count"))

        # ---- 7 反解成参数模型 ----
        r = eng.call("import.vsp3", {"path": target})
        ok = r["ok"] and r["result"].get("mapped") == n_comp
        step(10, "反解为参数模型（部件齐全）", ok,
             (r["result"].get("mapped") if r["ok"] else r["error"].get("message")) or "")
        if not ok:
            return finish(eng)

        # ---- 8 反解后重建，包络一致（ACC-02 口径）----
        again = build(eng)
        env1 = dict(again["stats"]["envelope"])
        worst, worst_k = 0.0, ""
        for k in ("length", "span", "height"):
            d = rel(env0[k], env1[k])
            if d > worst:
                worst, worst_k = d, k
        step(11, "往返后外形包络一致（≤0.1%）", worst <= TOL_GEOM,
             "%s 最差 %.4f%%（%.3f → %.3f）" % (worst_k, worst * 100,
                                              env0.get(worst_k, 0), env1.get(worst_k, 0)))

        # ---- 9 逐件体积一致 ----
        vol1 = volumes(again)
        diffs = []
        for i, (role, v) in enumerate(vol0):
            if v is None or i >= len(vol1) or not vol1[i][1]:
                continue
            diffs.append((rel(v, vol1[i][1]), "%s#%d" % (role, i + 1),
                          v, vol1[i][1]))
        diffs.sort(reverse=True)
        worst = diffs[0] if diffs else (0.0, "-", 0, 0)
        step(12, "往返后逐件体积一致（≤0.1%）", worst[0] <= TOL_GEOM,
             "%s %.4f%%（%.4f → %.4f）" % (worst[1], worst[0] * 100, worst[2], worst[3]))

        # ---- 10 逐参数一致 ----
        par1 = params_of(eng)
        bad = []
        for i, (role, orig) in enumerate(par0):
            now = par1[i][1] if i < len(par1) else {}
            if i >= len(par1) or par1[i][0] != role:
                bad.append("第%d件角色不符 %s≠%s" % (i + 1, role,
                                                   par1[i][0] if i < len(par1) else "-"))
                continue
            for k, v in orig.items():
                w = now.get(k)
                if isinstance(v, float) and isinstance(w, float):
                    if abs(v - w) > TOL_PARAM:
                        bad.append("%s#%d.%s %.6f≠%.6f" % (role, i + 1, k, v, w))
                elif v != w:
                    bad.append("%s#%d.%s %r≠%r" % (role, i + 1, k, v, w))
        step(13, "往返后参数逐项一致", not bad,
             "一致" if not bad else "；".join(bad[:4]))

        # ---- 11 密度随文件带入（否则质量会差 20%）----
        mass1 = again.get("mass") or {}
        mass0 = base.get("mass") or {}
        a, b = mass0.get("total_mass_kg") or 0.0, mass1.get("total_mass_kg") or 0.0
        step(14, "往返后总质量一致（密度随文件带入）",
             a > 0 and rel(a, b) <= TOL_GEOM,
             "%.1f → %.1f kg（Δ%+.3f%%）" % (a, b, (b - a) / max(a, 1e-9) * 100))

        # ---- 12 空算例 / 非算例文件的错误提示 ----
        bogus = os.path.join(tmp, "not_a_case.json")
        with open(bogus, "w", encoding="utf-8") as fh:
            json.dump({"hello": 1}, fh)
        r = eng.call("case.open", {"path": bogus})
        step(15, "打开非算例 JSON 有明确提示",
             (not r["ok"]) and "算例" in (r["error"].get("message") or ""),
             (r["error"].get("message") if not r["ok"] else "竟然打开了"))
    finally:
        try:
            eng.shutdown()
        except Exception:                    # noqa: BLE001
            pass
        shutil.rmtree(tmp, ignore_errors=True)
    return finish(eng)


def finish(eng):
    ok = all(x["ok"] for x in results)
    print("\n结论：%d/%d 通过 → %s"
          % (sum(1 for x in results if x["ok"]), len(results),
             "通过" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
