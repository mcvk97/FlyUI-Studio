# -*- coding: utf-8 -*-
"""
R12-TV-15 静默失败可检测性专项

对每一处"本版本不抛异常但实际失败"的调用做取证，并验证"写后读回 + 对象非空 +
几何量变化"三重断言能否捕获。任一处无法被断言捕获，即属 FAIL 项。

用法：python t15_silent.py <outdir>
"""

import os
import sys
import json

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "T01"))
import vspcore as core

RESULTS = []


def probe(case_id, title, fn, detect, expect):
    """
    fn: 被测调用，返回任意值（可能抛异常）
    detect: 三重断言中的检测函数 (vsp, ret) -> (captured: bool, detail: str)
    expect: 'silent_fail' | 'ok' | 'raises'
    """
    vsp = core.bootstrap()
    rec = {"case": case_id, "title": title, "expect": expect}
    try:
        ret = fn(vsp)
        rec["raised"] = False
        rec["ret"] = repr(ret)[:200]
    except Exception as e:
        rec["raised"] = True
        rec["exc"] = "%s: %s" % (type(e).__name__, e)
        ret = None
    try:
        captured, detail = detect(vsp, ret) if not rec["raised"] else (True, "异常即已捕获")
        rec["captured"] = captured
        rec["detail"] = detail
    except Exception as e:
        rec["captured"] = False
        rec["detail"] = "检测函数本身出错: %s" % e
    RESULTS.append(rec)
    return rec


def fresh(vsp, kind="WING", name="t"):
    vsp.ClearVSPModel()
    gid = core.add_geom(vsp, kind, name)
    vsp.Update()
    return gid


def main():
    outdir = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "artifacts")
    os.makedirs(outdir, exist_ok=True)
    os.chdir(outdir)

    def _area(vsp_):
        core.purge_mesh(vsp_)
        rid = vsp_.ExecAnalysis("CompGeom")
        v = vsp_.GetDoubleResults(rid, "Total_Wet_Area")
        core.purge_mesh(vsp_)
        return v[0] if v else -1.0

    # ---- 1. FindParm 组名/参数名写错 ----
    def c1(vsp):
        fresh(vsp, "WING", "wing")
        return vsp.FindParm("WingGeom_NOT_EXIST", "TotalSpan", "wing")

    def d1(vsp, ret):
        empty = (ret == "" or ret == b"" or ret is None)
        return empty, "FindParm 返回 %r（空串=失败但无异常）" % (ret,)

    probe("S-01", "FindParm 用错误的组名", c1, d1, "silent_fail")

    # ---- 2. SetParmVal 传空串 parm_id ----
    def c2(vsp):
        gid = fresh(vsp, "WING", "wing")
        before = _area(vsp)
        nret = vsp.SetParmVal("", 11.0)
        after = _area(vsp)
        return {"set_ret": nret, "area_before": before, "area_after": after}

    def d2(vsp, ret):
        same = abs(ret["area_after"] - ret["area_before"]) < 1e-9
        return same, "SetParmVal('') 返回 %r，湿面积 %.4f→%.4f（未变=%s）" % (
            ret["set_ret"], ret["area_before"], ret["area_after"], same)

    probe("S-02", "SetParmVal 传空 parm_id", c2, d2, "silent_fail")

    # ---- 3. AddGeom 传无效类型名 ----
    def c3(vsp):
        vsp.ClearVSPModel()
        return vsp.AddGeom("NOT_A_GEOM_TYPE", "")

    def d3(vsp, ret):
        return (ret == "" or ret is None), "AddGeom 返回 %r" % (ret,)

    probe("S-03", "AddGeom 传无效类型名", c3, d3, "silent_fail")

    # ---- 4. AddGeom 传本版本不支持的已知类型 ----
    def c4(vsp):
        vsp.ClearVSPModel()
        out = {}
        for t in ("ROTOR", "CONE", "SPHERE", "CUSTOM", "MS_WING", "RULED"):
            out[t] = vsp.AddGeom(t, "") or "<空串>"
        return out

    def d4(vsp, ret):
        n_empty = sum(1 for v in ret.values() if v == "<空串>")
        return n_empty > 0, "%d/%d 个类型返回空串：%s" % (n_empty, len(ret), ret)

    probe("S-04", "AddGeom 传不支持类型（6 种）", c4, d4, "silent_fail")

    # ---- 5. 超限值写入是否被静默裁剪 ----
    def c5(vsp):
        gid = fresh(vsp, "WING", "wing")
        pid = core.parm_ids(vsp, gid, "WingGeom", "TotalSpan")[0]
        hi = vsp.GetParmUpperLimit(pid)
        target = hi * 3 if hi > 1 else 999.0
        vsp.SetParmVal(pid, target)
        return {"target": target, "read": vsp.GetParmVal(pid), "hi": hi}

    def d5(vsp, ret):
        clamped = abs(ret["read"] - ret["target"]) > 1e-9
        return clamped, "目标 %.3f，读回 %.3f（上限 %.3f）→ 被裁剪=%s" % (
            ret["target"], ret["read"], ret["hi"], clamped)

    probe("S-05", "写超上限值", c5, d5, "ok")

    # ---- 6. 数值接口取"计数类"结果 ----
    def c6(vsp):
        gid = fresh(vsp, "WING", "wing")
        rid = vsp.ExecAnalysis("CompGeom")
        names = list(vsp.GetAllDataNames(rid))
        out = {}
        for n in ("Num_Comps", "Num_Meshes", "Total_Num_Tris", "Total_Num_Meshes"):
            if n in names:
                out[n] = {"doubles": len(vsp.GetDoubleResults(rid, n)),
                          "strings": len(vsp.GetStringResults(rid, n))}
        out["_described_in_datatree"] = [n for n in out if n in names]
        return out

    def d6(vsp, ret):
        bad = [k for k, v in ret.items() if isinstance(v, dict)
               and v["doubles"] == 0 and v["strings"] == 0]
        return bool(bad), "名字存在但两种接口都取不到值：%s" % bad

    probe("S-06", "计数类结果名存在但取不到值", c6, d6, "silent_fail")

    # ---- 7. 取一个根本不存在的结结果名 ----
    def c7(vsp):
        gid = fresh(vsp, "WING", "wing")
        rid = vsp.ExecAnalysis("CompGeom")
        return {"doubles": len(vsp.GetDoubleResults(rid, "NoSuchResult")),
                "strings": len(vsp.GetStringResults(rid, "NoSuchResult"))}

    def d7(vsp, ret):
        return (ret["doubles"] == 0 and ret["strings"] == 0), "两种接口均为空：%r" % (ret,)

    probe("S-07", "取不存在的结结果名", c7, d7, "silent_fail")

    # ---- 8. 给数值参数写字符串 ----
    def c8(vsp):
        gid = fresh(vsp, "WING", "wing")
        pid = core.parm_ids(vsp, gid, "WingGeom", "TotalSpan")[0]
        return vsp.SetParmVal(pid, "abc")

    def d8(vsp, ret):
        gid = [g for g in vsp.FindGeoms()][0]
        pid = core.parm_ids(vsp, gid, "WingGeom", "TotalSpan")[0]
        v = vsp.GetParmVal(pid)
        return abs(v - 18.0) > 1e-9, "写 'abc' 后读回 %.3f（原值 18.0），返回 %r" % (v, ret)

    probe("S-08", "数值参数写字符串", c8, d8, "raises")

    # ---- 9. 删除不存在的几何 ID ----
    def c9(vsp):
        fresh(vsp, "WING", "wing")
        n0 = len(vsp.FindGeoms())
        ret = vsp.DeleteGeom("NOT_A_GEOM_ID")
        return {"ret": ret, "n_before": n0, "n_after": len(vsp.FindGeoms())}

    def d9(vsp, ret):
        return ret["n_after"] != ret["n_before"], "DeleteGeom 返回 %r，几何数 %d→%d" % (
            ret["ret"], ret["n_before"], ret["n_after"])

    probe("S-09", "删除不存在的几何 ID", c9, d9, "no_side_effect")

    # ---- 10. 读不存在的 vsp3 ----
    def c10(vsp):
        vsp.ClearVSPModel()
        ret = vsp.ReadVSPFile(r"D:\FlyUI\spike\T02\artifacts\__no_such_file.vsp3")
        return {"ret": ret, "n": len(vsp.FindGeoms())}

    def d10(vsp, ret):
        return ret["n"] == 0, "ReadVSPFile 返回 %r，几何数 %d" % (ret["ret"], ret["n"])

    probe("S-10", "读不存在的 .vsp3", c10, d10, "silent_fail")

    # ---- 11. SetParmVal 之后不 Update，读几何量 ----
    def c11(vsp):
        gid = fresh(vsp, "WING", "wing")
        rid = vsp.ExecAnalysis("CompGeom")
        a0 = vsp.GetDoubleResults(rid, "Total_Wet_Area")[0]
        pid = core.parm_ids(vsp, gid, "WingGeom", "TotalSpan")[0]
        vsp.SetParmVal(pid, 30.0)          # 故意不 Update
        core.purge_mesh(vsp)
        rid2 = vsp.ExecAnalysis("CompGeom")   # 分析内部是否自动 Update？
        a1 = vsp.GetDoubleResults(rid2, "Total_Wet_Area")[0]
        return {"a_before": a0, "a_after": a1, "param": vsp.GetParmVal(pid)}

    def d11(vsp, ret):
        changed = abs(ret["a_after"] - ret["a_before"]) / max(ret["a_before"], 1e-12) > 1e-6
        return changed, "改翼展 18→30 但未 Update，CompGeom 面积 %.4f→%.4f（自动重算=%s）" % (
            ret["a_before"], ret["a_after"], changed)

    probe("S-11", "改参后不 Update 直接分析", c11, d11, "behavior")

    # ---- 12. 同名几何 ----
    def c12(vsp):
        a = fresh(vsp, "WING", "dup")
        b = core.add_geom(vsp, "FUSELAGE", "dup")
        vsp.Update()
        names = [vsp.GetGeomName(g) for g in vsp.FindGeoms()]
        return {"names": names, "id_a": a, "id_b": b}

    def d12(vsp, ret):
        dup = len(ret["names"]) != len(set(ret["names"]))
        return dup, "同名为 dup 的几何被允许：%s" % ret["names"]

    probe("S-12", "创建同名几何", c12, d12, "silent_fail")

    # ---- 汇总 ----
    silent = [r for r in RESULTS if r["expect"] == "silent_fail"]
    others = [r for r in RESULTS if r["expect"] != "silent_fail"]
    n_captured = sum(1 for r in silent if r["captured"])
    payload = {
        "total": len(RESULTS),
        "silent_fail_cases": len(silent),
        "silent_fail_captured": n_captured,
        "all_silent_captured": n_captured == len(silent),
        "other_cases": [{"case": r["case"], "title": r["title"], "detail": r.get("detail", "")} for r in others],
        "results": RESULTS,
    }
    with open(os.path.join(outdir, "t15_result.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    for r in RESULTS:
        print("[%s] %-32s raised=%-5s captured=%-5s" % (r["case"], r["title"], r["raised"], r["captured"]))
        print("      %s" % r.get("detail", ""))
    print("\n静默失败用例捕获率 %d/%d；另有 %d 个行为/无副作用用例单独记录" % (n_captured, len(silent), len(others)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
