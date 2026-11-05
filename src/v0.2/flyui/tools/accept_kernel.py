# -*- coding: utf-8 -*-
"""M1 内核模式验收（AC-08 崩溃隔离 + 真内核几何）。

与 accept.py 的分工：
    accept.py        —— 走解析后端，验「没有 OpenVSP 也能完整跑通」的降级路径；
    accept_kernel.py —— 走真内核，验「有 OpenVSP 时数值是否权威、崩了能否自愈」。

判定不看「界面有没有报错」，只看可测量的东西：
    网格是否非空、改参后包络是否真的变、强杀后多久恢复、退出后有无孤儿进程。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.engine import Engine  # noqa: E402

RECOVER_LIMIT_MS = 30000.0
results = []


def step(no, title, ok, info="", extra=None):
    results.append({"no": no, "title": title, "ok": bool(ok), "info": info,
                    "extra": extra or {}})
    mark = "OK  " if ok else "FAIL"
    print("  [%s] 第%d步 %s  %s" % (mark, no, title, info))
    return ok


def worker_pid(eng):
    client = getattr(eng.geometry, "sup", None)
    client = getattr(client, "client", None)
    proc = getattr(client, "_proc", None)
    return proc.pid if proc is not None else None


def kill_tree(pid):
    if not pid:
        return
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                   capture_output=True, shell=False,
                   encoding="utf-8", errors="replace")


def main():
    print("M1 内核模式验收（真 OpenVSP + 进程隔离）\n")
    eng = Engine(backend="openvsp")
    ok_env, env_msg = eng.geometry.warm_up()
    if not step(1, "内核可启动并完成握手", ok_env, env_msg):
        print("\n内核不可用，后续步骤跳过。")
        return 1

    # ---- 2 五部件几何 ----
    eng.new_case("内核验收", "ga")
    r = eng.build_sync(timeout=90)
    st = (r.get("task") or {}).get("result") or {}
    stats = st.get("stats") or {}
    comps = st.get("components") or []
    non_empty = [c for c in comps if c.get("triangles", 0) > 0]
    area = stats.get("wet_area_m2") or 0
    step(2, "五部件全部生成有效网格",
         len(non_empty) >= 5 and area > 0,
         "部件 %d 个 · 三角面 %s · 湿面积 %.3f m² · 后端 %s"
         % (len(non_empty), stats.get("triangles"), area, st.get("backend")),
         {"components": [c.get("name") for c in comps]})

    # ---- 3 改参数，几何必须跟着变 ----
    before = (stats.get("envelope") or {})
    wing = next((c for c in eng.case.components if c.role == "main_wing"), None)
    if wing is None:
        step(3, "找到主翼部件", False, "算例里没有主翼")
        return 1
    eng.call("model.setParam", {"id": wing.id, "key": "span", "value": 13.0})
    r2 = eng.build_sync(timeout=90)
    st2 = (r2.get("task") or {}).get("result") or {}
    after = ((st2.get("stats") or {}).get("envelope") or {})
    area2 = (st2.get("stats") or {}).get("wet_area_m2")
    d_span = abs((after.get("span") or 0) - (before.get("span") or 0))
    step(3, "改翼展 11 → 13 m，包络随之变化",
         d_span > 1.5,
         "翼展 %.3f → %.3f m（变化 %.3f），湿面积 %.3f m²"
         % (before.get("span") or 0, after.get("span") or 0, d_span, area2 or 0))

    # ---- 4 强杀内核，宿主必须活着 ----
    pid = worker_pid(eng)
    kill_tree(pid)
    t0 = time.time()
    time.sleep(0.6)                       # 等进程真正退出，poll() 才反映得出来
    dead = not eng.geometry.sup.client.alive
    step(4, "强杀内核进程（PID %s），宿主存活" % pid,
         bool(pid) and dead,
         "内核已退出=%s，宿主仍在运行" % dead)

    # ---- 5 崩溃后自动重启并恢复操作 ----
    t1 = time.time()
    r3 = eng.build_sync(timeout=60)
    dt = (time.time() - t1) * 1000.0
    st3 = (r3.get("task") or {}).get("result") or {}
    recovered_area = (st3.get("stats") or {}).get("wet_area_m2")
    step(5, "崩溃后自动重启并恢复（≤30 s）",
         bool(r3.get("ok")) and dt < RECOVER_LIMIT_MS,
         "恢复耗时 %.0f ms · 重启 %d 次 · 湿面积 %s"
         % (dt, eng.geometry.sup.restarts, recovered_area),
         {"elapsed_ms": round(dt, 1), "restarts": eng.geometry.sup.restarts})

    # ---- 6 崩溃前后结果一致（不能因为重启就换了个数） ----
    base = area2 if area2 else area
    same = recovered_area is not None and abs(recovered_area - base) / max(base, 1e-9) < 0.001
    step(6, "重启前后结果一致（数值不漂）",
         same, "崩溃前 %.4f / 恢复后 %s（同参数下）" % (base, recovered_area))

    # ---- 7 关闭后无孤儿进程 ----
    pid2 = worker_pid(eng)
    eng.shutdown()
    time.sleep(0.5)
    alive = False
    if pid2:
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid2],
                             capture_output=True, text=True,
                             encoding="utf-8", errors="replace")
        alive = str(pid2) in (out.stdout or "")
    step(7, "关闭后不留孤儿内核进程", not alive, "残留=%s" % alive)

    ok_all = all(x["ok"] for x in results)
    print("\n结论：%d/%d 通过 → %s"
          % (sum(1 for x in results if x["ok"]), len(results),
             "通过" if ok_all else "存在失败项"))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
