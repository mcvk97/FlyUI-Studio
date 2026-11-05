"""无界面主链路（CI / 快速验收）。不依赖 Qt。"""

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

from app.engine import Engine          # noqa: E402


def run(verbose=True):
    tmp = tempfile.mkdtemp(prefix="flyui-demo-")
    eng = Engine(workdir=tmp, backend="analytic")
    report = []
    ok_all = True

    def step(name, ok, info=""):
        nonlocal ok_all
        ok_all = ok_all and ok
        report.append({"step": name, "ok": bool(ok), "info": info})
        if verbose:
            print(f"  {'✓' if ok else '✗'} {name}  {info}")

    print("FlyUI 无界面主链路")
    r = eng.new_case("演示算例", "ga", os.path.join(tmp, "case"))
    step("新建算例（通用飞机模板）", r["ok"], f"rev={r['result']['revision'] if r['ok'] else '-'}")

    st = eng.call("model.state")
    comps = st["result"]["components"] if st["ok"] else []
    # 模板是双短舱：机身 1 + 主翼 1 + 平尾 1 + 垂尾 1 + 左/右短舱 2 = 6
    step("部件树生成", len(comps) == 6, "、".join(c["name"] for c in comps))

    t0 = time.time()
    b = eng.build_sync()
    ms = (time.time() - t0) * 1000
    step("几何重建", b["ok"], f"{ms:.0f} ms")
    if b["ok"]:
        stats = b["task"]["result"]["stats"]
        env = stats["envelope"]
        step("翼展与输入一致（11.0 m）", abs(env["span"] - 11.0) < 0.01, f"{env['span']} m")
        # 整机外形长度 = max(机身长, 垂尾后缘) —— 不是机身参数本身
        fus = next((c for c in b["task"]["result"]["components"] if c["role"] == "fuselage"), None)
        fl = (fus["bbox"][1] - fus["bbox"][0]) if fus else -1
        step("机身长度一致（8.5 m）", abs(fl - 8.5) < 0.05, f"机身 {fl:.3f} m / 整机外形 {env['length']} m")

    wing = next((c for c in comps if c["role"] == "main_wing"), None)
    if wing:
        m = eng.call("model.setParam", {"id": wing["id"], "key": "span", "value": 13.0})
        step("改参（翼展 11→13）", m["ok"])
        b2 = eng.build_sync()
        step("改参后几何更新", b2["ok"] and
             abs(b2["task"]["result"]["stats"]["envelope"]["span"] - 13.0) < 0.01,
             f"{b2['task']['result']['stats']['envelope']['span']} m")
        bad = eng.call("model.setParam", {"id": wing["id"], "key": "span", "value": -5})
        step("非法值被拦截（E_PARAM_RANGE）",
             (not bad["ok"]) and bad["error"]["code"] == "E_PARAM_RANGE")

    s = eng.call("case.save")
    step("保存算例", s["ok"], s["result"]["path"] if s["ok"] else "")

    cid0 = comps[0]["id"] if comps else None
    o = eng.call("case.open", {"path": os.path.join(tmp, "case")})
    step("重新打开算例", o["ok"])
    st2 = eng.call("model.state")
    wing2 = next((c for c in st2["result"]["components"] if c["role"] == "main_wing"), None)
    step("重开后参数一致", wing2 is not None and abs(wing2["params"]["span"] - 13.0) < 1e-9,
         f"span={wing2['params']['span'] if wing2 else '-'}")

    shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n结论：{'全部通过' if ok_all else '存在失败项'}")
    if verbose:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(run())
