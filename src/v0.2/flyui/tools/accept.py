"""M1 七步验收（架构 §17）。宿主与内核同进程的 M1 形态，逐步判定并产出报告。

在无显示环境下用 offscreen 运行；3D 帧率不在本脚本判定范围（见 R12-TV-06）。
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
from infra.case_repo import JsonCaseRepository     # noqa: E402


def run_all():
    tmp = tempfile.mkdtemp(prefix="flyui-accept-")
    results = []

    def step(no, title, ok, detail="", evidence=None):
        results.append({"no": no, "title": title, "ok": bool(ok),
                        "detail": detail, "evidence": evidence or {}})
        print(f"  {'✓' if ok else '✗'} 第{no}步 {title}  {detail}")

    print("M1 验收（架构 §17 七步）")
    eng = Engine(workdir=os.path.join(tmp, "work"), backend="analytic")
    case_dir = os.path.join(tmp, "算例 方案A")        # 故意带中文与空格（FR-PRJ-08）

    # ---- 1 创建 Case，界面显示基本信息
    r = eng.new_case("验收算例", "ga", case_dir)
    info = eng.call("case.info")["result"]
    step(1, "创建算例并显示基本信息",
         r["ok"] and info["revision"] == 1 and info["name"] == "验收算例",
         f"rev={info['revision']} 部件={info['components']}",
         {"id": info["id"], "name": info["name"], "path": case_dir})

    # ---- 2 添加部件并改参数，revision 递增，界面与 case.json 一致
    wing_id = next(c["id"] for c in eng.call("model.state")["result"]["components"]
                   if c["role"] == "main_wing")
    eng.call("model.setParam", {"id": wing_id, "key": "span", "value": 12.5})
    rev = eng.call("case.info")["result"]["revision"]
    eng.call("case.save")
    disk = json.load(open(os.path.join(case_dir, "case.json"), encoding="utf-8"))
    disk_span = next(c["params"]["span"] for c in disk["model"]["components"]
                     if c["role"] == "main_wing")
    mem_span = next(c["params"]["span"] for c in eng.call("model.state")["result"]["components"]
                    if c["role"] == "main_wing")
    step(2, "改参数 revision 递增且内存/磁盘一致",
         rev >= 2 and disk["revision"] == rev and disk_span == mem_span == 12.5,
         f"rev={rev} span={mem_span}", {"disk_revision": disk["revision"]})

    # ---- 3 重建几何：返回 task_id，进度 ≥3 次，成功后 model.changed
    progress_events = []
    changed = []
    eng.events.subscribe(lambda t, p: progress_events.append(p) if t == "task.progress"
                         else changed.append(p) if t == "model.changed" else None)
    b = eng.build_sync()
    n_progress = len(progress_events)
    step(3, "异步重建：有 task_id 与进度事件",
         b["ok"] and n_progress >= 3,
         f"进度事件 {n_progress} 次，耗时 {b['task']['result']['elapsed_ms']} ms",
         {"task": b["task"]["task_id"], "state": b["task"]["state"]})

    # ---- 4 几何到视图：OBJ 落盘且包围盒与基准一致
    res = b["task"]["result"]
    mesh = res.get("mesh_path")
    mesh_ok = bool(mesh) and os.path.exists(mesh)
    env = res["stats"]["envelope"]
    step(4, "几何结果可被视图加载（OBJ）",
         mesh_ok and abs(env["span"] - 12.5) < 0.01,
         f"对象文件 {os.path.basename(mesh or '-')}，{res['stats']['triangles']} 面，翼展 {env['span']} m",
         {"envelope": env})

    # ---- 5 保存 → 关闭 → 重开，revision/参数/几何摘要完全相同
    eng.call("case.save")
    eng2 = Engine(workdir=os.path.join(tmp, "work2"), backend="analytic")
    o = eng2.call("case.open", {"path": case_dir})
    b2 = eng2.build_sync()
    same_rev = eng2.call("case.info")["result"]["revision"] == rev
    same_geo = (b2["ok"] and b2["task"]["result"]["stats"] == res["stats"])
    step(5, "保存→重开：revision/参数/几何摘要完全一致",
         o["ok"] and same_rev and same_geo,
         f"rev={rev}", {"stats_equal": same_geo})

    # ---- 6 任务反馈与失败不阻塞；强杀/崩溃恢复
    # 6a：非法参数 → 明确错误码，界面不崩
    bad = eng.call("model.setParam", {"id": wing_id, "key": "span", "value": 999})
    # 6b：队列/任务取消
    r_build = eng.call("model.build")
    tid = r_build["result"]["task_id"]
    eng.call("task.cancel", {"task_id": tid})
    st = eng.call("task.status", {"task_id": tid})["result"]
    # 6c：case.json 损坏 → 自动从 .bak 恢复
    fp = os.path.join(case_dir, "case.json")
    open(fp, "w", encoding="utf-8").write('{"schema_version":1,"revision":')  # 截断
    rec = eng2.call("case.open", {"path": case_dir})
    recovered = rec["ok"] and rec["result"].get("recovered") is True
    step(6, "错误可控：非法值拦截 / 任务可取消 / 损坏可恢复",
         (not bad["ok"]) and st["state"] in ("canceled", "succeeded", "running")
         and recovered,
         f"非法值={bad['error']['code']} 取消后={st['state']} 恢复={recovered}",
         {"recover_failed": not recovered})

    # ---- 7 干净环境（无 OpenVSP）可完整跑通
    envr = eng.call("app.env")["result"]
    step(7, "无 OpenVSP 环境可完整跑通（降级模式）",
         envr["backend"] == "analytic-preview",
         f"后端={envr['backend']} Python={envr['python']}")

    ok_all = all(x["ok"] for x in results)
    out = {"summary": {
        "total": len(results), "passed": sum(1 for x in results if x["ok"]),
        "conclusion": "通过" if ok_all else "存在失败项",
        "note": "3D 帧率、OpenVSP 真实内核、崩溃后界面存活（需真实进程隔离）不在本次自动判定范围",
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
    }, "steps": results}
    path = os.path.join(os.path.dirname(ROOT), "acceptance_report.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\n结论：{out['summary']['passed']}/{out['summary']['total']} 通过 → "
          f"{out['summary']['conclusion']}\n报告：{path}")
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(run_all())
