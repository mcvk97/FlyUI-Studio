"""导出功能验收（T7–T11，14 步）。

覆盖：
- FR-EXP-01 整机 STL（二进制 / ASCII，结构自检）
- FR-EXP-05 / FR-VIEW-10a 三视图：四张单图 + A4 拼版 PNG(300 dpi) + PDF
- FR-EXP-06 参数表 CSV（UTF-8 BOM、含逐截面行）
- FR-EXP-07 导出前置检查（改参数后提示重建，导出后回到就绪）
- 三视图比例一致：前视与俯视里同一段翼展必须等长

运行：
    cd D:\\FlyUI\\src\\v0.2\\flyui
    QT_QPA_PLATFORM=windows FLYUI_NO_MODAL=1 \\
        D:\\FlyUI\\runtime\\python39\\python.exe tools\\verify_export.py
"""

from __future__ import annotations

import json
import os
import struct
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
os.environ.setdefault("FLYUI_NO_MODAL", "1")

from PySide6.QtGui import QImage                     # noqa: E402
from PySide6.QtWidgets import QApplication           # noqa: E402

from app.engine import Engine                        # noqa: E402
from host.views_export import A4_300, export_views   # noqa: E402


def _ink_box(img, tol=246):
    """非白像素的包围盒，用来验证"画出来了"与"比例一致"。"""
    w, h = img.width(), img.height()
    x0, y0, x1, y1 = w, h, -1, -1
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            c = img.pixelColor(x, y)
            if c.red() < tol or c.green() < tol or c.blue() < tol:
                x0 = min(x0, x)
                x1 = max(x1, x)
                y0 = min(y0, y)
                y1 = max(y1, y)
    if x1 < 0:
        return None
    return (x0, y0, x1, y1)


def run_all():
    tmp = tempfile.mkdtemp(prefix="flyui-exp-")
    results = []

    def step(no, title, ok, detail="", evidence=None):
        results.append({"no": no, "title": title, "ok": bool(ok),
                        "detail": detail, "evidence": evidence or {}})
        print(f"  {'√' if ok else '×'} 第{no}步 {title}  {detail}")

    print("导出功能验收（T7–T11）")
    app = QApplication.instance() or QApplication([])
    eng = Engine(workdir=os.path.join(tmp, "work"))
    if eng.geometry.name != "openvsp":
        print("  跳过：当前几何后端为 %s，本组验收需要 OpenVSP" % eng.geometry.name)
        eng.shutdown()
        return results
    try:
        case_dir = os.path.join(tmp, "导出 算例")
        eng.call("case.new", {"name": "导出 算例", "template": "ga", "path": case_dir})

        # ---- 1 前置检查：新建即就绪
        r = eng.call("export.ready")
        res = r.get("result") or {}
        step(1, "新建算例后导出就绪", res.get("can_export") is True
             and (res.get("geometry") or {}).get("fresh") is True,
             res.get("message") or "")

        # ---- 2 参数表 CSV
        r = eng.call("export.params", {})
        res = r.get("result") or {}
        csv_path = res.get("path") or ""
        raw = open(csv_path, "rb").read() if os.path.isfile(csv_path) else b""
        step(2, "参数表 CSV 落盘于 CAD/params.csv",
             os.path.isfile(csv_path) and os.path.basename(csv_path) == "params.csv",
             "%s · %s 行" % (os.path.basename(csv_path), res.get("rows")))

        # ---- 3 CSV 带 BOM（Excel 打开不乱码）
        step(3, "CSV 为 UTF-8 BOM", raw[:3] == b"\xef\xbb\xbf",
             repr(raw[:3]))

        # ---- 4 CSV 含逐截面行与质量口径
        text = raw.decode("utf-8-sig") if raw else ""
        has_sec = "sec2_" in text
        has_mass = "密度" in text
        step(4, "CSV 含逐截面参数与质量口径", has_sec and has_mass,
             "逐截面=%s 质量=%s 行数=%d" % (has_sec, has_mass, text.count("\r\n") - 1))

        # ---- 5 二进制 STL：结构 + 面数
        r = eng.call("export.stl", {"binary": True})
        tid = (r.get("result") or {}).get("task_id")
        st = {}
        for _ in range(1200):
            st = eng.call("task.status", {"task_id": tid})["result"]
            if st["state"] in ("succeeded", "failed", "canceled", "rejected"):
                break
            time.sleep(0.05)
        info = st.get("result") or {}
        stl_bin = info.get("path") or os.path.join(case_dir, "CAD", "model.stl")
        blob = open(stl_bin, "rb").read() if os.path.isfile(stl_bin) else b""
        n = struct.unpack("<I", blob[80:84])[0] if len(blob) > 84 else -1
        step(5, "二进制 STL 结构自检", st["state"] == "succeeded"
             and len(blob) == 84 + 50 * n and n > 100,
             "%d 面 / %d 字节" % (n, len(blob)))

        # ---- 6 面法向是单位向量
        ok_norm = True
        for k in range(0, min(n, 20)):
            off = 84 + 50 * k
            fx, fy, fz = struct.unpack("<3f", blob[off:off + 12])
            ln = (fx * fx + fy * fy + fz * fz) ** 0.5
            if ln > 0 and abs(ln - 1.0) > 1e-3:
                ok_norm = False
                break
        step(6, "STL 面法向已单位化", ok_norm, "抽样 20 面")

        # ---- 7 ASCII STL 可读且面数一致
        r = eng.call("export.stl", {"binary": False, "path": os.path.join(tmp, "ascii.stl")})
        tid = (r.get("result") or {}).get("task_id")
        for _ in range(1200):
            st = eng.call("task.status", {"task_id": tid})["result"]
            if st["state"] in ("succeeded", "failed", "canceled", "rejected"):
                break
            time.sleep(0.05)
        ainfo = st.get("result") or {}
        apath = ainfo.get("path") or ""
        head = open(apath, "r", encoding="ascii").readline().strip() if os.path.isfile(apath) else ""
        step(7, "ASCII STL 格式正确且面数一致",
             head == "solid flyui" and ainfo.get("triangles") == n,
             "%s · %s 面" % (head, ainfo.get("triangles")))

        # ---- 8 三视图导出
        built = eng.build_sync()
        fres = ((built.get("task") or {}).get("result")) or {}
        groups = [{"group": "comp_%d" % i, "name": c.get("name") or "",
                   "role": c.get("role") or ""}
                  for i, c in enumerate(fres.get("components") or [])]
        views_dir = os.path.join(case_dir, "CAD", "views")
        vinfo = export_views(fres["mesh_path"], groups, views_dir,
                             "导出 算例 — 三视图", "前视 / 俯视 / 侧视 / 等轴测",
                             "单位：m。PDF 为 300 dpi 位图版。")
        files = {os.path.basename(f["path"]): f for f in vinfo.get("files") or []}
        step(8, "三视图产出四张单图 + 拼版",
             all(k in files for k in ("front.png", "top.png", "side.png",
                                      "iso.png", "three_view.png",
                                      "three_view.pdf")),
             "共 %d 个文件" % len(files))

        # ---- 9 A4 尺寸与 PDF 非空
        sheet = QImage(os.path.join(views_dir, "three_view.png"))
        pdf = os.path.join(views_dir, "three_view.pdf")
        step(9, "拼版 PNG 为 A4 300 dpi，PDF 非空",
             (sheet.width(), sheet.height()) == A4_300
             and os.path.getsize(pdf) > 10000,
             "%dx%d · PDF %d 字节" % (sheet.width(), sheet.height(),
                                     os.path.getsize(pdf)))

        # ---- 10 四个视图都真的画了东西
        boxes = {}
        for k in ("front", "top", "side", "iso"):
            im = QImage(os.path.join(views_dir, k + ".png"))
            boxes[k] = _ink_box(im)
        step(10, "四个视图均有内容", all(boxes[k] for k in boxes),
             " / ".join("%s %s" % (k, "有" if boxes[k] else "空") for k in boxes))

        # ---- 11 比例一致：前视的横向内容宽 == 俯视的横向内容宽（都是翼展）
        wf = boxes["front"][2] - boxes["front"][0]
        wt = boxes["top"][2] - boxes["top"][0]
        step(11, "前视与俯视同比例（翼展等长）", abs(wf - wt) <= 6,
             "前视 %d px / 俯视 %d px" % (wf, wt))

        # ---- 12 前视与侧视同比例（机身长度在侧视里应等于俯视里的纵向长度）
        hs = boxes["side"][3] - boxes["side"][1]
        ht = boxes["top"][3] - boxes["top"][1]
        step(12, "侧视与俯视同比例（机长等长）", abs(hs - ht) <= 6,
             "侧视 %d px / 俯视 %d px" % (hs, ht))

        # ---- 13 改参数后提示需要重建
        wing = next(c for c in eng.case.components if c.role == "main_wing")
        eng.call("model.setParam", {"id": wing.id, "key": "span",
                                    "value": float(wing.params["span"]) + 0.6})
        r = eng.call("export.ready")
        res = r.get("result") or {}
        step(13, "参数改动后提示将重建", res.get("needs_rebuild") is True,
             res.get("message") or "")

        # ---- 14 保存后再检查即回到就绪
        eng.call("case.save", {})
        r = eng.call("export.ready")
        res = r.get("result") or {}
        step(14, "保存后又回到就绪", (res.get("geometry") or {}).get("fresh") is True,
             res.get("message") or "")
    finally:
        eng.shutdown()

    ok = sum(1 for x in results if x["ok"])
    print(f"\n结果：{ok}/{len(results)} 通过")
    out = os.path.join(ROOT, "tools", "verify_export_result.json")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"passed": ok, "total": len(results), "steps": results},
                  f, ensure_ascii=False, indent=2)
    print("明细：%s" % out)
    return results


if __name__ == "__main__":
    rs = run_all()
    sys.exit(0 if all(x["ok"] for x in rs) else 1)
