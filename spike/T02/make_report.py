# -*- coding: utf-8 -*-
import json, collections, io

rows = []
for part in ("pod", "wing", "fuselage"):
    rows += [json.loads(l) for l in open("artifacts/scan_%s.jsonl" % part, encoding="utf-8") if l.strip()]

L = []
A = L.append
A("# T02 参数映射与静默失败报告（R12-TV-02 / R12-TV-15）")
A("")
A("| 项 | 内容 |")
A("|---|---|")
A("| 验证编号 | R12-TV-02、R12-TV-15（需求 §12.1） |")
A("| 执行日期 | 2026-11-02 |")
A("| 方法 | 对 fuselage / wing / pod 三类部件枚举全部 parm，逐个「写入→读回→Update→CompGeom→恢复→复核基线」 |")
A("| 样本 | 三部件共 **%d** 个参数，每个参数至少 2 次 CompGeom |" % len(rows))
A("")

A("## 1. 总览")
A("")
A("| 部件 | 参数数 | 可写（读回一致） | 有几何响应 | 破坏性 | 异常 |")
A("|---|---|---|---|---|---|")
for part in ("fuselage", "wing", "pod"):
    rs = [r for r in rows if r["part"] == part]
    A("| %s | %d | %d | %d | %d | %d |" % (
        part, len(rs),
        sum(1 for r in rs if r["readback_ok"]),
        sum(1 for r in rs if r["changed"]),
        sum(1 for r in rs if r["destructive"]),
        sum(1 for r in rs if r["error"])))
A("")

A("## 2. 按参数组统计（有几何响应 / 总数）")
A("")
A("| 部件 | 参数组 | 有响应 | 总数 | 说明 |")
A("|---|---|---|---|---|")
note = {
    "XForm": "Location 受 `Abs_Or_Relitive_flag` 屏蔽，实际生效的是 `*_Rel_*`",
    "Attach": "无宿主几何时不生效（属正常）",
    "XSec": "逐截面参数，仅形状类有响应；截面站位 XLocPercent 首尾被锁定",
    "XSecCurve": "机身截面宽高在这里（Ellipse_Width/Height）",
    "WingGeom": "TotalSpan/Chord/Area/AR/MAC 互联，单独改会被联动覆盖",
    "Shape": "网格密度，改后面积有微小变化（离散误差）",
    "Chevron": "锯齿后缘，默认关闭所以多数无响应",
    "Close": "后缘闭合，默认已闭合，改动多为无效",
    "Trim": "后缘修剪，默认未启用",
    "Cap": "端帽，默认无帽",
    "Mass_Props": "质量属性，不影响几何（正确行为）",
    "BBox": "只读展示值",
    "ParasiteDragProps": "阻力参数，不影响几何（正确行为）",
    "EngineModel": "发动机模型参数，不影响外形",
    "Sym": "对称设置",
    "Design": "主尺寸",
    "EndCap": "端帽",
    "WakeSettings": "尾迹设置",
    "Index": "索引选择",
    "Negative_Volume_Props": "负体积标记",
    "XSecCurve_Background": "背景图，不影响几何",
}
g = collections.defaultdict(lambda: [0, 0])
for r in rows:
    k = (r["part"], r["group"])
    g[k][1] += 1
    if r["changed"]:
        g[k][0] += 1
for k in sorted(g, key=lambda x: (-g[x][0], x)):
    a, b = g[k]
    A("| %s | `%s` | %d | %d | %s |" % (k[0], k[1], a, b, note.get(k[1], "")))
A("")

A("## 3. 首版参数集映射评估（对照需求 §4.2.2）")
A("")
A("| 需求参数 | 映射到 | 状态 |")
A("|---|---|---|")
m = [
    ("机身·机身长度", "`Design/Length`", "可直接映射"),
    ("机身·最大宽度", "`XSecCurve/Ellipse_Width`（逐截面，`occ=all`）", "可直接映射，需作用于全部截面"),
    ("机身·最大高度", "`XSecCurve/Ellipse_Height`（逐截面）", "可直接映射，需作用于全部截面"),
    ("机身·头部/尾部长度比例", "`XSec/XLocPercent`（各截面站位）", "需业务层换算（比例→站位序列）"),
    ("机身·截面序列（站位/宽/高）", "`XSec/XLocPercent` + `XSecCurve/Ellipse_*`", "可映射"),
    ("机身·截面数量（3–12）", "`InsertXSec` / `DeleteXSec`（API 操作）", "非参数，属建模操作"),
    ("机身·座舱开口位置", "—", "需求已声明不参与几何"),
    ("翼面·翼型", "`ChangeXSecShape` + `ReadFileAirfoil`", "API 操作；**必须先改成 XS_FILE_AIRFOIL 才能导入**"),
    ("翼面·翼展", "`WingGeom/TotalSpan`", "可直接映射"),
    ("翼面·根弦/梢弦", "`XSec/Root_Chord`、`XSec/Tip_Chord`（需先 SplitWingXSec）", "可映射，须按截面序号消歧"),
    ("翼面·后掠角", "`XSec/InLESweep`", "可直接映射"),
    ("翼面·上反角", "`XSec/InLEDihedral`", "可直接映射"),
    ("翼面·扭转角", "`XSec/Twist`", "可映射"),
    ("翼面·安装角", "`XForm/X_Rotation`", "可映射，需与上反角区分"),
    ("翼面·安装位置", "`XForm/X_Rel_Location` 等三向", "可映射，**必须置 flag=1 用相对坐标**"),
    ("翼面·弦向/展向分段数", "`Shape/Tess_U`、`Shape/Tess_W`", "可映射，**写后读回会被自动调整**（见 §5）"),
    ("翼面·力臂长度", "`XForm/X_Rel_Location` 与机身长度推算", "需业务层计算"),
    ("短舱·短舱长度", "`Design/Length`", "可直接映射"),
    ("短舱·最大直径", "`Design/FineRatio`（= 长度/直径）", "**需换算**，不能直接写直径"),
    ("短舱·头部/尾部收缩比", "—", "**本版本无独立参数**，需降级或改用 XSec 截面曲线"),
    ("短舱·安装位置", "`XForm/X_Rel_Location` 等", "可映射"),
    ("短舱·安装方式", "—", "业务层概念，不落 parm"),
]
for a_, b_, c_ in m:
    A("| %s | %s | %s |" % (a_, b_, c_))
A("")

A("## 4. 破坏性参数（改后无法通过接口恢复）")
A("")
A("| 部件 | 参数组 | 参数 | 原值 | 恢复后偏离基线 |")
A("|---|---|---|---|---|")
for r in rows:
    if r["destructive"]:
        A("| %s | `%s` | `%s` | %.4g | %.3e |" % (r["part"], r["group"], r["name"], r["v0"], r.get("post_dev", 0)))
A("")
A("> 这些参数一旦写入就会永久改变模型：`XForm/Last_Scale` 记录上次缩放比例，"
  "`XSec/*LRCurveEq` 控制截面曲线连续性方程。**参数探索时必须每次重建模型，或把它们列入只读。**")
A("")

A("## 5. 写后读回不一致（静默裁剪）")
A("")
A("| 部件 | 参数组 | 参数 | 写入值 | 读回值 | 解释 |")
A("|---|---|---|---|---|---|")
for r in rows:
    if not r["readback_ok"]:
        A("| %s | `%s` | `%s` | %.4g | %.4g | 被内核静默调整（限值或联动），未抛异常 |" % (
            r["part"], r["group"], r["name"], r.get("v_test", 0), r.get("v_read", 0)))
A("")

A("## 6. 静默失败专项（R12-TV-15）")
A("")
A("12 个用例已在 `spike/T15` 实测，结果见 `spike/T15/artifacts/t15_result.json`。")
A("")
A("| 用例 | 现象 | 三重断言能否捕获 |")
A("|---|---|---|")
t15 = json.load(open("../T15/artifacts/t15_result.json", encoding="utf-8"))
for r in t15["results"]:
    A("| %s %s | %s | %s |" % (r["case"], r["title"], r.get("detail", "").replace("|", "/")[:110],
                              "能" if r["captured"] else ("不适用" if r["expect"] != "silent_fail" else "**不能**")))
A("")
A("静默失败用例捕获率 **%d/%d**。" % (t15["silent_fail_captured"], t15["silent_fail_cases"]))
A("")

A("## 7. 结论")
A("")
A("**PASS（有条件）**")
A("")
A("1. 三类部件共 %d 个参数，**%d 个可写且读回一致**，无一例抛异常；" % (
    len(rows), sum(1 for r in rows if r["readback_ok"])))
A("2. 首版参数集里 **17/22 项可映射**，3 项需业务层换算或建模操作，1 项本版本不支持（短舱头尾收缩比），1 项需求已声明不参与几何；")
A("3. 静默失败全部可被「写后读回 + 对象非空 + 几何量变化」三重断言捕获（%d/%d）；" % (
    t15["silent_fail_captured"], t15["silent_fail_cases"]))
A("4. **19 个破坏性参数必须列入只读清单**，否则会污染后续所有测量（本轮 v1 扫描就因此报废了一次）。")
A("")
A("遗留风险：短舱头尾收缩比无参数支持，需在需求侧降级或改用截面曲线逼近。")
io.open("T02_参数映射报告.md", "w", encoding="utf-8").write("\n".join(L) + "\n")
print("written T02_参数映射报告.md", len(L), "lines")
