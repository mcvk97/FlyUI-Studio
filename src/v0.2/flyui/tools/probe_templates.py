# -*- coding: utf-8 -*-
"""探测：把用户模型库里的 vsp3 反解成参数模型，逐件打印结果。

跑法（必须 runtime 的 python39，OpenVSP 后端）：
    D:\\FlyUI\\runtime\\python39\\python.exe tools\\probe_templates.py <目录或文件...>
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.engine import Engine  # noqa: E402
from core.model.case import param_spec  # noqa: E402


def collect(paths):
    out = []
    for p in paths:
        if os.path.isdir(p):
            for fn in sorted(os.listdir(p)):
                if fn.lower().endswith(".vsp3"):
                    out.append(os.path.join(p, fn))
        else:
            out.append(p)
    return out


def main():
    files = collect(sys.argv[1:])
    eng = Engine()
    report = []
    try:
        for f in files:
            r = eng.call("import.vsp3", {"path": f})
            row = {"file": os.path.basename(f)}
            if not r["ok"]:
                row["error"] = r["error"]
                report.append(row)
                print("[FAIL] %s %s" % (row["file"], r["error"]))
                continue
            res = r["result"]
            row.update({"mapped": res.get("mapped"), "dropped": res.get("dropped"),
                        "notes": res.get("notes")})
            st = eng.call("model.state")["result"]
            comps = []
            for c in st["components"]:
                comps.append({"name": c["name"], "role": c["role"],
                              "parent": c.get("parent"), "visible": c.get("visible"),
                              "params": c["params"]})
            row["components"] = comps
            report.append(row)

            print("=" * 100)
            print("%s  mapped=%s" % (row["file"], row["mapped"]))
            for d in row["dropped"] or []:
                print("   DROP  %s" % d)
            for c in comps:
                print("   [%s] %s  parent=%s" % (c["role"], c["name"], c["parent"]))
                keys = sorted(c["params"])
                line = []
                for k in keys:
                    v = c["params"][k]
                    if isinstance(v, float):
                        v = round(v, 3)
                    line.append("%s=%s" % (k, v))
                for i in range(0, len(line), 6):
                    print("        " + "  ".join(line[i:i + 6]))
            for n in row["notes"] or []:
                print("   NOTE  %s" % n)
    finally:
        try:
            eng.shutdown()
        except Exception:                     # noqa: BLE001
            pass
    dst = os.path.join(ROOT, "tools", "probe_templates_result.json")
    with open(dst, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=1)
    print("\n结果已写入 %s" % dst)


if __name__ == "__main__":
    main()
