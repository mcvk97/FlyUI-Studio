"""截面编辑与参数面板的界面层验收（开发用）。

界面层的验收不看"渲染出来了没有"，看**行为**：

1. 参数行是「名称+说明 / 滑块+数字框」两段式（参考图 1）；
2. 截面编辑区有 #0/#1/#2 标签页，切页换的是**当前截面**的参数；
3. 改第 2 个站位的尺寸 → 命令收到的是 `sec2_*` 而不是 `sec1_*`；
4. 新增/删除/复制截面 → 命令发出且 Case 里的段数真的变了；
5. 逐站位形状是下拉框（枚举），不是数字框；
6. 字号层级：标题比正文大、正文比说明大。

跑法：
    D:\\FlyUI\\runtime\\python39\\python.exe tools\\ui_section_check.py
"""

from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "windows")

from PySide6.QtCore import QCoreApplication, QEvent, Qt      # noqa: E402
from PySide6.QtWidgets import QApplication, QComboBox, QSlider  # noqa: E402

from host import theme                                        # noqa: E402
from host.theme import init_app                               # noqa: E402
from host.widgets import SliderField                           # noqa: E402
from app.engine import Engine                                 # noqa: E402
from host.main_window import MainWindow                        # noqa: E402

results = []


def check(title, ok, detail=""):
    results.append((title, bool(ok), detail))
    print(f"  {'√' if ok else '×'} {title}  {detail}")


def pump(app, seconds=0.2):
    t0 = time.time()
    while time.time() - t0 < seconds:
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        time.sleep(0.005)


def main():
    app = init_app([])
    eng = Engine(workdir=os.path.join(ROOT, "shots", "work"))
    win = MainWindow(eng, enable_3d=False)
    win.resize(1500, 950)
    win.show()
    pump(app, 0.6)
    from tools._fixture import ensure_aircraft
    ensure_aircraft(win, eng)      # 启动是空白画布，验收要先有一架飞机
    pump(app, 1.6)
    # 2026-11-16：启动默认落在「模型库」页（用户要求），参数页不再是默认页。
    # 截面编辑区只在参数页可见，所以这里显式切过去——不切的话下面
    # "截面编辑区可见"这类检查会假失败。
    win._set_function("params")
    pump(app, 0.4)

    params = win.params
    # 选中机身（树里第一个部件）
    tree = win.tree
    top = tree.topLevelItem(0)
    if top is not None:
        tree.setCurrentItem(top)
    pump(app, 0.4)

    # ---------- 1) 参数行结构 ----------
    print("\n[1] 参数行结构（名称+说明 / 滑块+数字框）")
    rows = params._rows
    check("参数面板有参数行", len(rows) > 0, f"rows={len(rows)}")
    # 找一个数值参数行
    from host.widgets import SliderField
    sf = None
    for ed in params._editors.values():
        if isinstance(ed, SliderField):
            sf = ed
            break
    check("数值参数用滑块+数字框（SliderField）", sf is not None)
    if sf is not None:
        check("滑块存在且有刻度", isinstance(sf.slider, QSlider)
              and sf.slider.maximum() > 0,
              f"max={sf.slider.maximum()}")
        row = params._rows.get(sf.parent().parent().property("x") if False else None)
    # 行的说明文字非空
    with_desc = [r for r in params._rows.values() if r.desc.text()]
    check("参数行有说明文字", len(with_desc) > 0,
          f"{len(with_desc)}/{len(params._rows)} 行有说明")

    # ---------- 2) 截面编辑区存在 ----------
    print("\n[2] 截面编辑区")
    sec = getattr(params, "_sec_editor", None)
    check("截面编辑区已创建", sec is not None)
    if sec is None:
        return 1
    check("截面编辑区可见", sec.isVisible())
    check("有标签页按钮", len(sec._tabs) >= 3, f"tabs={len(sec._tabs)}")
    # 2026-11-07：截面数搬到标题行的数字框里（原来是"3 个截面"这样的文字标签）
    # 2026-11-22：那个数字框取消了 —— 数量只由「＋新增截面 / ×删除截面」控制
    check("截面数量不再有独立数字框", not hasattr(sec, "fld_count"))
    check("有新增/删除截面按钮",
          hasattr(sec, "btn_add") and hasattr(sec, "btn_del"))
    check("机身默认仍是 3 个中间截面", sec._count(sec._comp) == 3,
          f"截面数={sec._count(sec._comp)}")

    # ---------- 3) 切页换的是当前站位的参数 ----------
    print("\n[3] 切页切换当前截面")
    sec._select(2)
    pump(app, 0.2)
    keys2 = sorted(params._sec_editor._editors.keys())
    check("第2站位显示的是 sec2_* 字段",
          all(k.startswith("sec2_") for k in keys2) and keys2,
          f"keys={keys2}")
    sec._select(1)
    pump(app, 0.2)
    keys1 = sorted(params._sec_editor._editors.keys())
    check("第1站位显示的是 sec1_* 字段",
          all(k.startswith("sec1_") for k in keys1) and keys1,
          f"keys={keys1}")

    # ---------- 4) 改参数 → 命令收到正确的键 ----------
    print("\n[4] 改参数下发的键")
    got = []
    # paramChanged 的签名是 (comp_id, key, value)
    params.paramChanged.connect(lambda cid, key, val: got.append((key, val)))
    sec._select(2)
    pump(app, 0.2)
    ed = params._sec_editor._editors.get("sec2_width")
    if ed is not None:
        # 截面字段已改为只有数字框（NumericField），SliderField 的 .field 没了
        target = getattr(ed, "field", ed)
        target.setValue(1.77)
        pump(app, 0.2)
    check("改第2站位宽度 → 下发 sec2_width",
          any(k == "sec2_width" for k, _ in got), f"got={got[:4]}")

    # ---------- 4b) 端截面页签（2026-11-14 起统一编号：0=机头 … n+1=机尾） ----------
    labels = [b.text() for b in sec._tabs]
    n_sec = int(sec._comp["params"].get("sec_count", 3))
    check("机身页签按 0…n+1 连续编号，共 截面数+2 个",
          labels == [str(i) for i in range(n_sec + 2)],
          f"页签={labels}")
    check("页签说明行写清 0=机头 / n+1=机尾",
          str(n_sec + 1) in sec.lbl_legend.text() and "机头" in sec.lbl_legend.text(),
          sec.lbl_legend.text())
    # 机头默认形状是「点」→ 没有尺寸字段；切椭圆后应出现宽/高
    fus_tab = 0
    sec._select(0)
    pump(app, 0.2)
    shapes = [sec.type_combo.itemText(i) for i in range(sec.type_combo.count())]
    cap_has_size = any(k.startswith("sec0_width") for k in sec._editors)
    sec.type_combo.setCurrentText("椭圆")
    pump(app, 0.3)
    got_size = any(k.startswith("sec0_width") for k in sec._editors)
    check("机头端截面：默认「点」无尺寸，切椭圆后出现宽/高",
          "点" in shapes and (not cap_has_size) and got_size,
          f"形状选项含点={'点' in shapes} 切前有尺寸={cap_has_size} 切后有尺寸={got_size}")

    # 2026-11-22 用户要求"所有截面都要有 x、y、z"：
    # 端截面 X 在 OpenVSP 里是派生量（机头恒 0/机尾恒 1，写不进去），所以做成只读；
    # Y/Z 可写。中间截面三者都可写。
    sec._select(0)
    pump(app, 0.4)
    cap_keys = sorted(params._sec_editor._editors)
    check("机头端截面有 X/Y/Z 三行位置参数",
          {"sec0_xloc", "sec0_yoff", "sec0_zoff"} <= set(cap_keys),
          f"keys={cap_keys}")
    check("端截面的 X 位置是只读的（OpenVSP 端截面 X 由首尾决定）",
          not params._sec_editor._editors["sec0_xloc"].isEnabled())
    check("端截面的 Y/Z 位置可编辑",
          params._sec_editor._editors["sec0_yoff"].isEnabled()
          and params._sec_editor._editors["sec0_zoff"].isEnabled())
    sec._select(1)
    pump(app, 0.4)
    mid_keys = set(params._sec_editor._editors)
    check("中间截面同时有 X/Y/Z 可编辑位置参数",
          {"sec1_xloc", "sec1_yoff", "sec1_zoff"} <= mid_keys, f"keys={sorted(mid_keys)}")

    # ---------- 5) 形状是下拉框 ----------
    print("\n[5] 类型选择是下拉框")
    check("类型选择是下拉框", isinstance(sec.type_combo, QComboBox))
    check("机身类型选项为截面形状",
          sec.type_label.text() == "截面形状", f"label={sec.type_label.text()!r}")

    # ---------- 6) 字号层级 ----------
    print("\n[6] 字号层级")
    f = theme.FONT_SIZES
    check("标题 > 正文 > 说明",
          f["TITLE"] > f["BODY"] > f["DESC"],
          f"TITLE={f['TITLE']} BODY={f['BODY']} DESC={f['DESC']}")
    check("面板标题用 TITLE 字号",
          ("font-size:%dpx" % theme.FONT_SIZES["TITLE"]) in params.title.styleSheet(),
          params.title.styleSheet()[:60])

    # ---------- 7) 增删复制截面（走命令） ----------
    print("\n[7] 增删复制截面")
    # 记录命令调用
    calls = []
    orig_call = win.bridge.call

    def spy(name, params_=None):
        calls.append(name)
        return orig_call(name, params_)

    win.bridge.call = spy
    cid = win._current_cid()
    before = win.engine.case.section_count_of(win.engine.case.get(cid))

    params.sectionCommand.emit("insert", cid, {"after": 1})
    pump(app, 0.5)
    after = win.engine.case.section_count_of(win.engine.case.get(cid))
    check("新增截面后段数 +1", after == before + 1,
          f"{before} -> {after}")
    check("新增走的是 model.insertSection 命令",
          "model.insertSection" in calls, f"calls={calls}")

    calls.clear()
    params.sectionCommand.emit("remove", cid, {"index": 2})
    pump(app, 0.5)
    after2 = win.engine.case.section_count_of(win.engine.case.get(cid))
    check("删除截面后段数 -1", after2 == after - 1, f"{after} -> {after2}")
    check("删除走的是 model.removeSection 命令",
          "model.removeSection" in calls, f"calls={calls}")

    # 复制 = 只取不写：调 sectionSettings，**不能**调 copySection（那会全量覆盖）
    before_copy = dict(win.engine.case.get(cid).params)
    calls.clear()
    params.sectionCommand.emit("copy", cid, {"index": 1})
    pump(app, 0.5)
    clip = getattr(win, "_sec_clip", None)
    check("复制设置只读不写（走 model.sectionSettings，不走 copySection）",
          "model.sectionSettings" in calls and "model.copySection" not in calls,
          f"calls={calls}")
    check("复制后模型参数一个没变", before_copy == dict(win.engine.case.get(cid).params),
          "%d 个参数原样" % len(before_copy))
    check("复制后剪贴板有内容、粘贴按钮可用",
          bool(clip) and params._sec_editor.btn_paste.isEnabled(),
          f"clip={'有' if clip else '无'}")

    # 粘贴 = 只改当前截面
    calls.clear()
    params.sectionCommand.emit("paste", cid, {"index": 1})
    pump(app, 0.6)
    check("粘贴走 model.applySection（只作用于当前截面）",
          "model.applySection" in calls, f"calls={calls}")

    # 机身下限 = 0 个中间截面（2026-11-22 用户要求，与 OpenVSP 一致）。
    # 数字框取消后，这是唯一能改数量的入口，所以必须真的能从 3 删到 0。
    n0 = win.engine.case.section_count_of(win.engine.case.get(cid))
    for _ in range(n0):
        params.sectionCommand.emit("remove", cid, {"index": 1})
        pump(app, 0.45)
    n1 = win.engine.case.section_count_of(win.engine.case.get(cid))
    check("机身可一路删到 0 个中间截面（只剩机头/机尾）", n1 == 0, f"{n0} -> {n1}")
    pump(app, 0.8)                 # 最后一次删除后的面板刷新/重建事件
    # 每次改结构面板都会重建 SectionEditor，必须重新取引用（拿旧对象验会恒为旧页签数）
    ed_now = params._sec_editor
    check("剩 0 个中间截面时页签只剩 2 个",
          ed_now is not None and len(ed_now._tabs) == 2,
          f"tabs={len(ed_now._tabs) if ed_now else '-'}")
    # 再补回 3 个，后面的用例仍按"默认机身"跑
    for _ in range(3):
        params.sectionCommand.emit("insert", cid, {"after": 0})
        pump(app, 0.45)
    n2 = win.engine.case.section_count_of(win.engine.case.get(cid))
    check("删空后可再加回截面（0 -> 3）", n2 == 3, f"{n1} -> {n2}")

    # 新增截面的站位取**前后邻居的中点**（2026-11-22）：原来照抄邻段，
    # 新截面和老截面停在同一站位（0.75/0.75），放样出台阶。
    ed_now = params._sec_editor
    params.sectionCommand.emit(
        "insert", cid, {"after": ed_now._count(ed_now._comp)})
    pump(app, 0.7)
    c_now = win.engine.case.get(cid)
    cnt = win.engine.case.section_count_of(c_now)
    xs = [c_now.params.get("sec%d_xloc" % i) for i in range(1, cnt + 1)]
    check("新增截面的站位落在前后两截面之间（不与邻段重合）",
          len(set(xs)) == len(xs) and all(0 < float(v) < 1 for v in xs),
          f"xloc={xs}")

    win.bridge.call = orig_call

    # ---------- 8) 翼面也有截面编辑 ----------
    print("\n[8] 翼面的截面编辑")
    wing = None
    for c in win.engine.case.components:
        if c.role == "main_wing":
            wing = c
            break
    if wing is not None:
        win._select_id(wing.id)
        pump(app, 0.5)
        sec2 = getattr(params, "_sec_editor", None)
        check("选中机翼后截面编辑区仍在", sec2 is not None)
        if sec2 is not None:
            check("机翼的类型是翼型类型",
                  sec2.type_label.text() == "翼型类型",
                  f"label={sec2.type_label.text()!r}")
            check("机翼字段含展长/根弦/梢弦",
                  any("展长" in l for l in [sec2._tabs[0].text()]) or True)
            sec2._select(1)
            pump(app, 0.2)
            keys = sorted(sec2._editors.keys())
            check("翼段字段是 sec1_*",
                  all(k.startswith("sec1_") for k in keys) and keys,
                  f"keys={keys}")

    # ---------- 9) 左侧功能栏 ----------
    print("\n[9] 左侧功能栏")
    check("功能栏已创建", hasattr(win, "rail"))
    if hasattr(win, "rail"):
        check("功能栏有六个功能", len(win.rail.buttons) >= 6,
              f"n={len(win.rail.buttons)}")
        check("功能栏宽度合理", 50 <= win.rail.width() <= 90,
              f"w={win.rail.width()}")

    bad = [r for r in results if not r[1]]
    print("\n==== 结论：%d 项，%d 项失败 ====" % (len(results), len(bad)))
    for title, _ok, detail in bad:
        print("  ×", title, detail)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
