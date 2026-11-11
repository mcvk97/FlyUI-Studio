"""算例包与核心 vsp3 验收（T1–T6，15 步）。

覆盖需求：
- FR-PRJ-02 新建即生成完整成果包（根目录 vsp3 + case.json + 四个子目录）
- FR-EXP-03 核心 .vsp3 与算例同名、位于算例根目录
- FR-PRJ-05 保存双写：几何变了才重建写回，几何没变只写 case.json
- FR-PRJ-06 / FR-IO-09 元信息记 SHA-256；打开时识别"文件被外部改过"
- FR-IO-07 覆盖层合并：touched 的键优先，其余跟随几何文件
- FR-PRJ-12 旧结构迁移：CAD/model.vsp3 → 根目录，留 .bak，幂等
- FR-PRJ-10 另存为要把核心 vsp3 一起带走

运行：
    cd D:\\FlyUI\\src\\v0.2\\flyui
    python tools\\verify_case_package.py

需要 OpenVSP 后端：analytic 后端不产出 vsp3，脚本会直接跳过并说明。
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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.engine import Engine                      # noqa: E402
from infra.files import sha256_file                # noqa: E402

CASE_NAME = "验收 方案A"
TOL = 1e-3


def _by_role(case, role):
    return next(c for c in case.components if c.role == role)


def run_all():
    tmp = tempfile.mkdtemp(prefix="flyui-pkg-")
    results = []

    def step(no, title, ok, detail="", evidence=None):
        results.append({"no": no, "title": title, "ok": bool(ok),
                        "detail": detail, "evidence": evidence or {}})
        print(f"  {'√' if ok else '×'} 第{no}步 {title}  {detail}")

    print("算例包与核心 vsp3 验收（T1–T6）")
    eng = Engine(workdir=os.path.join(tmp, "work"))
    if eng.geometry.name != "openvsp":
        print("  跳过：当前几何后端为 %s，本组验收需要 OpenVSP" % eng.geometry.name)
        eng.shutdown()
        return results
    try:
        case_dir = os.path.join(tmp, CASE_NAME)
        core = os.path.join(case_dir, CASE_NAME + ".vsp3")

        # ---- 1 新建即生成完整成果包（FR-PRJ-02）
        r = eng.call("case.new", {"name": CASE_NAME, "template": "ga", "path": case_dir})
        ok = bool(r.get("ok"))
        vsp3 = (r.get("result") or {}).get("vsp3") or {}
        dirs = [d for d in ("CAD", "Check", "Report", "log")
                if os.path.isdir(os.path.join(case_dir, d))]
        step(1, "新建写出完整成果包", ok and vsp3.get("written")
             and os.path.isfile(os.path.join(case_dir, "case.json")) and len(dirs) == 4,
             "vsp3=%s 子目录=%d/4" % (vsp3.get("written"), len(dirs)),
             {"case_dir": case_dir, "vsp3": vsp3})

        # ---- 2 核心 vsp3 在根目录、与算例同名（FR-EXP-03）
        step(2, "核心 .vsp3 位于算例根目录且同名", os.path.isfile(core),
             os.path.basename(core), {"path": core,
                                      "bytes": os.path.getsize(core) if os.path.isfile(core) else 0})

        # ---- 3 内核能回读，几何数与部件数一致
        info = eng.geometry.import_vsp3(core)
        n_comp = len(eng.case.components)
        step(3, "OpenVSP 回读核心文件，几何数与部件数一致",
             (info.get("count") or 0) == n_comp,
             "回读 %s / 部件 %d" % (info.get("count"), n_comp))

        # ---- 4 元信息记 core_vsp3 / sha256 / geom_hash（FR-PRJ-06）
        d = json.load(open(os.path.join(case_dir, "case.json"), encoding="utf-8"))
        real = sha256_file(core)
        step(4, "case.json 记录核心文件名与 SHA-256",
             d.get("core_vsp3") == CASE_NAME + ".vsp3"
             and d.get("vsp3_sha256") == real and bool(d.get("geom_hash")),
             "sha 一致=%s" % (d.get("vsp3_sha256") == real))

        # ---- 5 改几何 → 保存 → vsp3 重写（FR-PRJ-05）
        sha0 = sha256_file(core)
        wing = _by_role(eng.case, "main_wing")
        span0 = float(wing.params["span"])
        eng.call("model.setParam", {"id": wing.id, "key": "span", "value": span0 + 0.8})
        r = eng.call("case.save", {})
        sha1 = sha256_file(core)
        vsp3r = (r.get("result") or {}).get("vsp3") or {}
        step(5, "几何变更后保存会把 .vsp3 重写",
             vsp3r.get("written") and sha1 != sha0 and sha1 == vsp3r.get("sha256"),
             "sha 前缀 %s → %s" % (sha0[:14], sha1[:14]))

        # ---- 6 只改部件名 → 保存不重建（几何指纹不含名称）
        eng.call("model.rename", {"id": wing.id, "name": "主翼 A"})
        r = eng.call("case.save", {})
        sha2 = sha256_file(core)
        vsp3r = (r.get("result") or {}).get("vsp3") or {}
        step(6, "只改名称时保存不重建 .vsp3",
             sha2 == sha1 and vsp3r.get("skipped") == "unchanged",
             "skipped=%s" % vsp3r.get("skipped"))

        # ---- 7 外部修改识别（FR-IO-09）
        # 模拟"在 OpenVSP 里改了并保存"：直接用内存模型导出覆盖磁盘文件，
        # case.json 不动 —— 正是外部工具的行为。
        case = eng.case
        fus = _by_role(case, "fuselage")
        new_len = round(float(fus.params["length"]) - 0.9, 3)
        fus.params["length"] = new_len            # 绕开 set_param，不记 touched
        eng.geometry.export_vsp3(case, core)
        r = eng.call("case.open", {"path": case_dir})
        res = r.get("result") or {}
        step(7, "打开时识别出核心文件被外部改过",
             (res.get("vsp3") or {}).get("external_change") is True,
             "external_change=%s" % (res.get("vsp3") or {}).get("external_change"))

        # ---- 8 未 touched 的参数跟随文件（FR-IO-07）
        got = float(_by_role(eng.case, "fuselage").params["length"])
        step(8, "未改过的参数跟随几何文件", abs(got - new_len) <= TOL,
             "文件 %.3f / 打开后 %.3f" % (new_len, got))

        # ---- 9 touched 的参数保持算例值，并记一条冲突
        wing = _by_role(eng.case, "main_wing")
        span_kept = round(float(wing.params["span"]), 3)
        eng.call("case.save", {})                 # 让 case.json 记下当前 geom_hash
        case = eng.case
        _by_role(case, "main_wing").params["span"] = span_kept + 1.5   # 外部再改一次
        eng.geometry.export_vsp3(case, core)
        r = eng.call("case.open", {"path": case_dir})
        got = float(_by_role(eng.case, "main_wing").params["span"])
        notes = (r.get("result") or {}).get("merge_notes") or []
        conflicts = [n for n in notes if n.get("kind") == "conflict"]
        step(9, "用户改过的参数不被文件覆盖（记冲突）",
             abs(got - span_kept) <= TOL and bool(conflicts),
             "算例 %.3f / 打开后 %.3f / 冲突 %d" % (span_kept, got, len(conflicts)))

        # ---- 10 旧结构检测（FR-PRJ-12）
        legacy_dir = os.path.join(tmp, "旧算例")
        os.makedirs(os.path.join(legacy_dir, "CAD"))
        old = json.load(open(os.path.join(case_dir, "case.json"), encoding="utf-8"))
        for k in ("core_vsp3", "vsp3_sha256", "geom_hash"):
            old.pop(k, None)
        old["name"] = "旧算例"
        with open(os.path.join(legacy_dir, "case.json"), "w", encoding="utf-8",
                  newline="\n") as f:
            json.dump(old, f, ensure_ascii=False, indent=2)
        shutil.copy2(core, os.path.join(legacy_dir, "CAD", "model.vsp3"))
        r = eng.call("case.open", {"path": os.path.join(legacy_dir, "case.json")})
        res = r.get("result") or {}
        step(10, "打开旧结构算例时给出迁移提示", bool(res.get("legacy_vsp3")),
             os.path.basename(res.get("legacy_vsp3") or "-"))

        # ---- 11 迁移执行（.bak 留档、原位置清空）
        r = eng.call("case.migrate", {})
        res = r.get("result") or {}
        tgt = os.path.join(legacy_dir, "旧算例.vsp3")
        step(11, "迁移把核心文件提到根目录并留 .bak",
             res.get("migrated") and os.path.isfile(tgt)
             and os.path.isfile(os.path.join(legacy_dir, "CAD", "model.vsp3.bak"))
             and not os.path.isfile(os.path.join(legacy_dir, "CAD", "model.vsp3")),
             "target=%s" % os.path.basename(tgt))

        # ---- 12 迁移幂等 + 迁移后元信息写入
        r = eng.call("case.migrate", {})
        again = (r.get("result") or {}).get("reason")
        d = json.load(open(os.path.join(legacy_dir, "case.json"), encoding="utf-8"))
        step(12, "迁移幂等且写入哈希",
             again == "no_legacy" and d.get("core_vsp3") == "旧算例.vsp3"
             and d.get("vsp3_sha256") == sha256_file(tgt),
             "第二次 reason=%s" % again)

        # ---- 13 迁移后能正常打开并读到几何
        r = eng.call("case.open", {"path": os.path.join(legacy_dir, "case.json")})
        res = r.get("result") or {}
        notes = res.get("merge_notes") or []
        step(13, "迁移后重新打开可反解核心文件",
             bool((res.get("vsp3") or {}).get("read")) and res.get("components") == n_comp,
             "反解=%s 部件=%s 说明=%s" % (
                 (res.get("vsp3") or {}).get("read"), res.get("components"),
                 " | ".join(n.get("text", "") for n in notes) or "-"))

        # ---- 14 另存为把核心 vsp3 一起带走（FR-PRJ-10）
        as_dir = os.path.join(tmp, "另存 目标")
        r = eng.call("case.saveAs", {"path": as_dir})
        core_new = os.path.join(as_dir, eng.case.core_vsp3_file())
        step(14, "另存为复制核心 .vsp3",
             os.path.isfile(core_new),
             "目标=%s 复制=%s" % (os.path.basename(core_new),
                               (r.get("result") or {}).get("copied")))

        # ---- 15 导出到核心路径后不误报"文件被外部修改"
        r = eng.call("export.vsp3", {"path": core_new})
        tid = (r.get("result") or {}).get("task_id")
        for _ in range(1200):
            st = eng.call("task.status", {"task_id": tid})["result"]
            if st["state"] in ("succeeded", "failed", "canceled", "rejected"):
                break
            time.sleep(0.05)
        r = eng.call("case.open", {"path": as_dir})
        ext = (r.get("result") or {}).get("vsp3", {}).get("external_change")
        step(15, "导出到核心路径后重新打开不误报外部修改", ext is False,
             "external_change=%s 任务=%s" % (ext, st.get("state")))
    finally:
        eng.shutdown()

    ok = sum(1 for x in results if x["ok"])
    print(f"\n结果：{ok}/{len(results)} 通过")
    out = os.path.join(ROOT, "tools", "verify_case_package_result.json")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"passed": ok, "total": len(results), "steps": results},
                  f, ensure_ascii=False, indent=2)
    print("明细：%s" % out)
    return results


if __name__ == "__main__":
    rs = run_all()
    sys.exit(0 if all(x["ok"] for x in rs) else 1)
