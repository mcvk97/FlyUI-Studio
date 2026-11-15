# -*- coding: utf-8 -*-
"""探测：反解后的参数模型能否重建出原模型的包络。

原模型包络取 .vsp3 里 <Vehicle><BBox> 的值（同一单位），
重建包络取 OpenVSP 内核 CompGeom 出来的包络。两者都含全部件，
所以"件被丢弃"会立刻体现在偏差上。

跑法：D:\\FlyUI\\runtime\\python39\\python.exe tools\\probe_tpl_build.py <文件...>
"""
from __future__ import annotations

import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.engine import Engine  # noqa: E402


def src_bbox(path):
    txt = open(path, "r", encoding="utf-8", errors="ignore").read(4000)
    out = {}
    for k in ("X_Len", "Y_Len", "Z_Len"):
        m = re.search(r"<%s Value=\"([^\"]+)\"" % k, txt)
        if m:
            out[k] = float(m.group(1))
    return out


def main():
    eng = Engine()
    rows = []
    try:
        for f in sys.argv[1:]:
            name = os.path.basename(f)
            r = eng.call("import.vsp3", {"path": f})
            if not r["ok"]:
                rows.append({"file": name, "error": r["error"]})
                print("[FAIL] %s" % name)
                continue
            res = r["result"]
            b = eng.build_sync(180)
            if not b["ok"]:
                rows.append({"file": name, "error": (b.get("task") or {}).get("error"),
                             "mapped": res.get("mapped")})
                print("[BUILD FAIL] %s %s" % (name, (b.get("task") or {}).get("error")))
                continue
            env = (b["task"]["result"].get("stats") or {}).get("envelope") or {}
            sb = src_bbox(f)
            row = {"file": name, "mapped": res.get("mapped"),
                   "dropped": len(res.get("dropped") or []),
                   "src": sb, "rebuilt": env,
                   "mass_kg": (b["task"]["result"].get("mass") or {}).get("total_mass_kg")}
            for a, bb, label in (("length", "X_Len", "length"),
                                 ("span", "Y_Len", "span"), ("height", "Z_Len", "height")):
                if sb.get(bb) and env.get(a):
                    row.setdefault("delta_pct", {})[label] = round(
                        (env[a] - sb[bb]) / sb[bb] * 100.0, 2)
            rows.append(row)
            print("%-52s mapped=%-3s drop=%-3s 原=%s 重建=%s Δ=%s" % (
                name, row["mapped"], row["dropped"],
                {k: round(v, 2) for k, v in sb.items()},
                {k: round(v, 2) for k, v in env.items()},
                row.get("delta_pct")))
    finally:
        try:
            eng.shutdown()
        except Exception:                     # noqa: BLE001
            pass
    dst = os.path.join(ROOT, "tools", "probe_tpl_build_result.json")
    with open(dst, "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=1)
    print("→ %s" % dst)


if __name__ == "__main__":
    main()
