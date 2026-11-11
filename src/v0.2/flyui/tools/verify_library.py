"""模型库（外部 vsp3 素材库）验收，12 步。

覆盖：
- 添加素材目录、扫描、只读 stat（不解析）
- 按需解析单份素材（部件构成 + 机长/翼展）、结果按 (大小, 修改时间) 缓存
- 文件改动后缓存失效；损坏文件单独标注、不影响其它条目
- 搜索过滤
- 用素材新建算例包（根目录核心 vsp3 + case.json + 四个子目录 + 参数一致）

运行：
    cd D:\\FlyUI\\src\\v0.2\\flyui
    python tools\\verify_library.py

需要 OpenVSP 后端。库配置写到临时目录，不碰用户真实的
`%APPDATA%\\FlyUI Studio\\library.json`。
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
from infra.library.local import LocalModelLibrary  # noqa: E402

TOL = 1e-3


def run_all():
    tmp = tempfile.mkdtemp(prefix="flyui-lib-")
    results = []

    def step(no, title, ok, detail="", evidence=None):
        results.append({"no": no, "title": title, "ok": bool(ok),
                        "detail": detail, "evidence": evidence or {}})
        print(f"  {'√' if ok else '×'} 第{no}步 {title}  {detail}")

    print("模型库验收")
    eng = Engine(workdir=os.path.join(tmp, "work"))
    if eng.geometry.name != "openvsp":
        print("  跳过：当前几何后端为 %s，本组验收需要 OpenVSP" % eng.geometry.name)
        eng.shutdown()
        return results
    # 库配置隔离到临时目录：验收不能改写用户真实的模型库
    eng.library = LocalModelLibrary(path=os.path.join(tmp, "library.json"),
                                    backend=eng.geometry, clock=eng.clock)
    eng.ctx.config["library"] = eng.library

    try:
        # ---- 0 准备素材：先做一份真算例，把它的核心 vsp3 当素材
        src_case = os.path.join(tmp, "素材源")
        eng.call("case.new", {"name": "素材源", "template": "ga", "path": src_case})
        src_vsp3 = os.path.join(src_case, "素材源.vsp3")
        mats = os.path.join(tmp, "素材库")
        os.makedirs(os.path.join(mats, "机型A"), exist_ok=True)
        good = os.path.join(mats, "机型A", "单发上单翼.vsp3")
        shutil.copy2(src_vsp3, good)
        bad = os.path.join(mats, "机型A", "损坏示例.vsp3")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("<Vsp_Geometry><Version>5</Version><Vehicle>")

        # ---- 1 添加素材目录
        r = eng.call("library.addDir", {"path": mats})
        step(1, "添加素材目录", (r.get("result") or {}).get("added") is True,
             (r.get("result") or {}).get("reason") or mats)

        # ---- 2 扫描到 2 份素材
        r = eng.call("library.list", {})
        res = r.get("result") or {}
        items = res.get("items") or []
        step(2, "扫描素材目录", len(items) == 2,
             "扫到 %d 份" % len(items))

        # ---- 3 列表阶段不解析（只读 stat）
        step(3, "列表不触发解析", all(not it.get("indexed") for it in items),
             "已解析=%d" % len([it for it in items if it.get("indexed")]))

        # ---- 4 解析正常素材
        it = next(x for x in items if x["name"] == "单发上单翼")
        r = eng.call("library.inspect", {"id": it["id"], "path": it["path"]})
        good_det = r.get("result") or {}
        step(4, "解析素材得到部件构成与尺寸",
             good_det.get("geoms") == 6 and (good_det.get("length_m") or 0) > 1
             and (good_det.get("span_m") or 0) > 1,
             "部件=%s 机长=%s 翼展=%s" % (good_det.get("geoms"),
                                        good_det.get("length_m"),
                                        good_det.get("span_m")))

        # ---- 5 第二次解析命中缓存
        r = eng.call("library.inspect", {"id": it["id"], "path": it["path"]})
        cached = (r.get("result") or {}).get("cached")
        step(5, "重复解析命中缓存", cached is True, "cached=%s" % cached)

        # ---- 6 文件改动后缓存失效
        time.sleep(0.02)
        os.utime(good, None)
        r = eng.call("library.list", {})
        row = next(x for x in (r.get("result") or {}).get("items") or []
                   if x["id"] == it["id"])
        step(6, "文件改动后标记缓存过期", row.get("stale") is True,
             "stale=%s" % row.get("stale"))

        # ---- 7 损坏文件单独报错，不抛异常
        bit = next(x for x in items if x["name"] == "损坏示例")
        r = eng.call("library.inspect", {"id": bit["id"], "path": bit["path"]})
        det = r.get("result") or {}
        step(7, "损坏素材只标注不中断", bool(det.get("error")),
             str(det.get("error"))[:40])

        # ---- 8 搜索过滤
        r = eng.call("library.list", {"query": "损坏"})
        got = [x["name"] for x in (r.get("result") or {}).get("items") or []]
        step(8, "按名称筛选", got == ["损坏示例"], "命中=%s" % got)

        # ---- 9 用素材新建算例包
        target = os.path.join(tmp, "新算例 从素材")
        r = eng.call("library.newCase", {"id": it["id"], "path": it["path"],
                                         "name": "新算例 从素材", "target": target})
        res = r.get("result") or {}
        core = os.path.join(target, "新算例 从素材.vsp3")
        dirs = [d for d in ("CAD", "Check", "Report", "log")
                if os.path.isdir(os.path.join(target, d))]
        step(9, "从素材新建算例包",
             r.get("ok") and os.path.isfile(core)
             and os.path.isfile(os.path.join(target, "case.json"))
             and len(dirs) == 4,
             "核心=%s 子目录=%d/4" % (os.path.basename(core or ""), len(dirs)))

        # ---- 10 新算例参数与素材一致
        d = json.load(open(os.path.join(target, "case.json"), encoding="utf-8"))
        fus = next(c for c in d["model"]["components"] if c["role"] == "fuselage")
        wing = next(c for c in d["model"]["components"] if c["role"] == "main_wing")
        step(10, "新算例参数与素材一致",
             bool(good_det.get("length_m")) and abs(
                 float(fus["params"]["length"])
                 - float(good_det["length_m"])) <= TOL,
             "机长 %s / 素材 %s" % (fus["params"].get("length"),
                                  good_det.get("length_m")))

        # ---- 11 新算例已记录核心文件哈希
        step(11, "新算例记录核心文件哈希",
             d.get("core_vsp3") == "新算例 从素材.vsp3" and bool(d.get("vsp3_sha256")),
             "%s" % d.get("core_vsp3"))

        # ---- 12 文件被删除后仍能报"已不在"
        os.remove(bad)
        r = eng.call("library.inspect", {"id": bit["id"], "path": bit["path"]})
        det2 = r.get("result") or {}
        step(12, "素材被删除后给出明确状态", bool(det2.get("error") or det2.get("stale")),
             str(det2.get("error") or "stale")[:40])
    finally:
        eng.shutdown()

    ok = sum(1 for x in results if x["ok"])
    print(f"\n结果：{ok}/{len(results)} 通过")
    out = os.path.join(ROOT, "tools", "verify_library_result.json")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"passed": ok, "total": len(results), "steps": results},
                  f, ensure_ascii=False, indent=2)
    print("明细：%s" % out)
    return results


if __name__ == "__main__":
    rs = run_all()
    sys.exit(0 if all(x["ok"] for x in rs) else 1)
