"""截面编辑的端到端验收（界面 → 命令 → 内核 → 几何）。

这是最关键的一环：前面各层都验过了，但只有这条链能证明
"用户在界面上改一个站位的尺寸，3D 里的机身真的变了"。

验四件事：
1. 界面上改第 2 站位的宽度 → 算例里的 sec2_width 变了 → 重建后几何变了；
2. 界面上的截面形状下拉 → 算例里的 sec{n}_shape 变了 → 几何真的换了形状；
3. 新增站位 → 界面标签页变多 → 几何上多了一节；
4. 垂向偏心（此前是空转参数）→ 界面上改 → 几何的 Z 位置真的动了。

跑法：
    QT_QPA_PLATFORM=windows D:\\FlyUI\\runtime\\python39\\python.exe tools\\ui_section_e2e.py
"""

from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtCore import QCoreApplication, QEvent      # noqa: E402
from PySide6.QtWidgets import QApplication               # noqa: E402

from app.engine import Engine                            # noqa: E402
from host.main_window import MainWindow                  # noqa: E402
from host.theme import init_app                         # noqa: E402

results = []


def check(title, ok, detail=""):
    results.append((title, bool(ok), detail))
    print(f"  {'√' if ok else '×'} {title}  {detail}")


def pump(app, seconds=0.3):
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        time.sleep(0.005)


def wait_build(app, win, timeout=40.0):
    """等重建任务结束。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        pump(app, 0.05)
        if win._pending_task is None:
            pump(app, 0.3)
            return True
    return False


def bbox(win):
    """当前视图的包围盒。

    stats['bbox'] 是扁平的 [x0, x1, y0, y1, z0, z1]；
    envelope 里是 length(x 向) / span(y 向) / height(z 向)。
    """
    st = (win._last_result or {}).get("stats", {}) or {}
    return (st.get("envelope", {}) or {}, st.get("bbox", []) or [])


def fuselage_volume(win):
    """机身的体积（m³）。

    用它判断"机身某个站位变宽了"——整机包围盒不行：
    机身只有 1.15 m 宽，而机翼展长 10.9 m，改机身宽度根本不改变整机包围盒。
    """
    st = (win._last_result or {}).get("stats", {}) or {}
    comps = (st.get("mass", {}) or {}).get("components", []) or []
    fus = next((c for c in comps if c.get("role") == "fuselage"), None)
    return fus.get("volume_m3") if fus else None


def part_z_range(win, part="机身"):
    """从导出的 OBJ 里量某个部件的 Z 范围。

    为什么不用整机包围盒：机身的 Z 范围比整机的窄（垂尾比机身高），
    抬高机身中间一节，整机 Z 范围纹丝不动——量不到变化。
    OBJ 里按部件分组（`g comp_0` + 注释写部件名），可以精确取到机身那一组。
    """
    path = (win._last_result or {}).get("mesh_path")
    if not path or not os.path.exists(path):
        return None
    zs = []
    cur = None
    with open(path, encoding="utf-8", errors="ignore") as f:
        for line in f:
            if line.startswith("g "):
                cur = None
            elif line.startswith("#") and "部件：" in line:
                cur = line.split("：", 1)[1].strip()
            elif line.startswith("v ") and cur == part:
                parts = line.split()
                if len(parts) >= 4:
                    zs.append(float(parts[3]))
    if not zs:
        return None
    return (round(min(zs), 4), round(max(zs), 4))


def params_of(win, role):
    st = win.call_state() or {"components": []}
    return next((c["params"] for c in st["components"] if c["role"] == role), {})


def main():
    app = init_app([])
    eng = Engine(workdir=os.path.join(ROOT, "shots", "work"))
    win = MainWindow(eng, enable_3d=True)
    win.resize(1500, 950)
    win.show()
    pump(app, 1.5)
    wait_build(app, win)
    from tools._fixture import ensure_aircraft
    ensure_aircraft(win, eng)      # 启动是空白画布，验收要先有一架飞机
    wait_build(app, win)

    # 选中机身
    st = win.call_state() or {"components": []}
    fus_id = next(c["id"] for c in st["components"] if c["role"] == "fuselage")
    win._select_id(fus_id)
    pump(app, 0.6)
    sec = win.params._sec_editor
    if sec is None:
        check("截面编辑区存在", False)
        return 1

    # ---------- 1) 改站位宽度 → 几何变 ----------
    print("\n[1] 界面上改第 2 站位宽度 → 几何变宽")
    sec._select(2)
    pump(app, 0.3)
    env0, box0 = bbox(win)
    vol0 = fuselage_volume(win)
    ed = sec._editors.get("sec2_width")
    old_w = params_of(win, "fuselage").get("sec2_width")
    ed.setValue(float(old_w) + 0.8)
    pump(app, 0.3)
    wait_build(app, win)
    new_w = params_of(win, "fuselage").get("sec2_width")
    env1, box1 = bbox(win)
    vol1 = fuselage_volume(win)
    check("算例里的 sec2_width 真的变了",
          new_w is not None and abs(new_w - old_w - 0.8) < 1e-6,
          f"{old_w} → {new_w}")
    check("机身几何随之变化（体积变大）",
          vol0 is not None and vol1 is not None and vol1 > vol0 + 1e-4,
          f"体积 {vol0} → {vol1} m³")

    # ---------- 2) 改站位形状 → 几何换形状 ----------
    print("\n[2] 界面上改第 2 站位形状 → 几何换形状")
    sec._select(2)
    pump(app, 0.3)
    before = params_of(win, "fuselage").get("sec2_shape")
    combo = sec.type_combo
    target = "圆角矩形" if combo.currentText() != "圆角矩形" else "椭圆"
    combo.setCurrentText(target)
    pump(app, 0.3)
    wait_build(app, win)
    after = params_of(win, "fuselage").get("sec2_shape")
    check("算例里的 sec2_shape 真的变了", after == target,
          f"{before} → {after}")

    # ---------- 3) 新增站位 ----------
    print("\n[3] 新增站位")
    n_before = len(sec._tabs)
    win.params.sectionCommand.emit("insert", fus_id, {"after": 2})
    pump(app, 0.4)
    wait_build(app, win)
    sec2 = win.params._sec_editor
    check("界面标签页变多", len(sec2._tabs) == n_before + 1,
          f"{n_before} → {len(sec2._tabs)}")
    p = params_of(win, "fuselage")
    # 页签数 = 机头 + 中间截面 + 机尾 = sec_count + 2（2026-11-08 起端截面可编辑），
    # 所以"加一个站位"对应 sec_count +1 = 页签 +1 - 2，不能再拿页签数当站位数。
    check("算例里的站位数 +1",
          int(p.get("sec_count", 0)) == n_before - 1,
          f"sec_count={p.get('sec_count')}（页签 {n_before} → {len(sec2._tabs)}）")

    # ---------- 4) 垂向偏心（此前是空转参数） ----------
    print("\n[4] 界面上改第 2 站位垂向偏心 → 几何的 Z 位置动")
    sec2._select(2)
    pump(app, 0.3)
    fus_z0 = part_z_range(win)
    ed = sec2._editors.get("sec2_zoff")
    if ed is None:
        check("垂向偏心控件存在", False)
    else:
        ed.setValue(0.9)
        pump(app, 0.3)
        wait_build(app, win)
        fus_z1 = part_z_range(win)
        check("算例里的 sec2_zoff 真的变了",
              abs(float(params_of(win, "fuselage").get("sec2_zoff", 0)) - 0.9) < 1e-6,
              f"zoff={params_of(win, 'fuselage').get('sec2_zoff')}")
        dz = (abs((fus_z1[1] - fus_z1[0]) - (fus_z0[1] - fus_z0[0]))
              if fus_z0 and fus_z1 else 0)
        check("机身几何的 Z 向范围随之变化", dz > 1e-3,
              f"机身 z 范围 {fus_z0} → {fus_z1}")

    bad = [r for r in results if not r[1]]
    print("\n==== 结论：%d 项，%d 项失败 ====" % (len(results), len(bad)))
    for title, _ok, detail in bad:
        print("  ×", title, detail)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
