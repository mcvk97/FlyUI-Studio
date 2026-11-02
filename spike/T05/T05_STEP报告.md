# T05 STEP 导出质量报告（R12-TV-05）

**执行日期**：2026-11-02
**方法**：直接解析 ISO-10303-21 文件结构（不依赖 CAD）+ 两种导出模式对比 + 单位后处理验证
**工具**：`spike/T05/t05_inspect.py`

---

## 1. 结论先行

| 项 | 结果 |
|---|---|
| 文件能否生成 | **能**，0.55 MB（6 部件）/ 82.4 MB（737 全机） |
| 文件本身是否合法 | **合法**：头尾完整、0 处悬空引用、schema = `CONFIG_CONTROL_DESIGN` |
| 导出耗时 | 0.06–0.08 s（6 部件）/ 4.9 s（737 全机） |
| **几何形态** | ⚠️ **曲面片集合，不是实体** |
| **长度单位** | ⚠️ 固定声明 `FOOT`，米制模型会被缩小 3.28 倍（可后处理修复） |
| `EXPORT_STEP_STRUCTURE` 模式 | ❌ 不可用：需要 FEA 结构，普通模型报 `No FEA Structure Found` |
| 需 CAD 侧确认的部分 | 能否缝合为实体、缝合后的破面情况 |

**判定：CONDITIONAL（有条件通过）** —— 可以导出、可以交付，但交付物是"可缝合的曲面片"，不是"开箱即用的实体"。需求 FR-EXP-02 的措辞需要相应调整。

---

## 2. 结构自检明细（六部件样机）

| 实体类型 | 数量 | 说明 |
|---|---|---|
| `CARTESIAN_POINT` | 7 633 | 曲面控制点 |
| **`B_SPLINE_SURFACE_WITH_KNOTS`** | **60** | 全部几何都是 B 样条曲面片 |
| `GEOMETRIC_SET` | 9 | 按部件分组，名字内嵌部件名（如 `'XEJBENADGB, wing, 0'`） |
| `GEOMETRICALLY_BOUNDED_SURFACE_SHAPE_REPRESENTATION` | 9 | 每组对应一个表示 |
| `MANIFOLD_SOLID_BREP` | **0** | ❌ 无实体 |
| `CLOSED_SHELL` | **0** | ❌ 无封闭壳 |
| `ADVANCED_FACE` | **0** | ❌ 无拓扑面 |

**判断**：OpenVSP 的 STEP 导出器本质上是在写"一组独立的 B 样条曲面"，没有做缝合（sew）、没有建拓扑（`ADVANCED_FACE`/`EDGE`/`VERTEX`），因此不是 B-rep 实体。

---

## 3. 单位问题

导出器的长度单位实体是固定的：

```
#7=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(304.8),#6);   ← 304.8 mm = 1 ft
#9=( CONVERSION_BASED_UNIT('FOOT',#7) LENGTH_UNIT() NAMED_UNIT(#8) );
```

而坐标值**不做换算**，直接写模型内部数值。

- 模型按英尺建（如 737 样例）：数值 129.03 + 声明 FOOT → CAD 显示 129.03 ft = **39.3 m**，**正确**；
- 模型按米建（FlyUI 的目标方式）：数值 38.06 + 声明 FOOT → CAD 显示 38.06 ft = **11.6 m**，**缩小 3.28 倍**。

**修复**：`spike/T05`/`step_unit_fix.py` 做字节级替换（`CONVERSION_BASED_UNIT('FOOT',#7)` → `SI_UNIT($,.METRE.)`），改动 14 字节，行尾与结尾均完好，实体数与引用关系不变。

---

## 4. 三种导出模式对比

| 模式 | 结果 |
|---|---|
| `EXPORT_STEP`（STP） | ✅ 可用，输出曲面片集合 |
| `EXPORT_STEP_STRUCTURE` | ❌ `No FEA Structure Found`（需要模型带 FEA 结构） |
| `EXPORT_IGES` | ✅ 可用（IGES 本身也是曲面片语义，问题相同） |

---

## 5. 对下游与需求的影响

| 影响面 | 说明 |
|---|---|
| 下游 CAD 导入 | 会得到"曲面/面组"，多数 CAD 需手动「缝合/Knit」才能成实体 |
| 布尔运算/体积计算 | 缝合前不可用 |
| 与 STL 的分工 | STL 开箱即用但只有三角网格精度；STEP 精确但需缝合 |
| FR-EXP-02 | 需把"实体"改为"曲面片集合（下游需缝合）"，或引入 OpenCASCADE |
| NFR-10 体积 | 737 级模型 STEP 达 82 MB，若逐次导出需考虑磁盘与传输 |

---

## 6. 建议

1. **短期（首版）**：STEP 定为 P1 交付，随包附「下游缝合步骤」说明；报告与界面上明确写"曲面片"而非"实体"，避免用户预期错位。
2. **同时主推 STL**：STL 是开箱可用的，适合快速交接与渲染；STEP 作为"需要精确曲面时的高级导出"。
3. **中期评估**：若确有客户要求实体 STEP，再评估 OpenCASCADE 缝合管线（新增依赖，需按需求 §8.2 走变更流程）。
4. **单位后处理必须固化为管线步骤**，不能依赖用户手工处理。

---

## 7. 仍需 CAD 侧确认（无法在本机完成）

- 曲面片在 FreeCAD / SolidWorks / CATIA 中的实际导入表现；
- 缝合成功率与容差；
- 部件分组是否被正确识别为独立对象。

对应 `validation/VALIDATION_B4.md` 的判定表。
