# FlyUI Studio

中文界面的飞行器构型设计工作台：按参数搭出机身 / 机翼 / 尾翼 / 短舱，实时重建三维外形，
算湿面积、体积、质量属性与重心，最后生成中文技术报告。

**定位**：**OpenVSP 做底层几何计算内核，FlyUI Studio 提供上层专业设计能力。**
几何、质量、间距一律由 OpenVSP 3.42.3（独立进程）计算，本项目不自研几何算法。

五项核心功能：

| 核心功能 | 状态 |
|---|---|
| 中文参数化设计 | **已交付**（M2/M3.5，映射回归 21/21） |
| 自然语言驱动建模 | **特色功能，暂缓开发**；已留 `NlPort` 接口（FR-NL 8 条） |
| 模块化参数优化与自动调整 | **暂缓**；已留 `OptimizerPort` 接口（FR-OPT 8 条） |
| 自动生成工程分析报告 | 未开始（M4，FR-RPT 11 条） |
| 模型导出及下游 CAD 交付 | 未开始（FR-EXP 6 条） |

专业资产层（模型库含模板库、参数数据库）同样**暂缓**：只留了目录与 `AssetPort` 接口，
模型库后续按已有 `.vsp3` 文件导入的方式开发。企业版定制不排期。

> 当前版本 **v0.3.0**：M0/M1/M2 已交付，M3 包 1+2 已交付（界面待做），
> **M3.5（映射对齐）10/10 完成**。首版不收费、不限制功能；授权体系只留骨架。

---

## 快速开始（Windows，免安装）

双击根目录的 **`启动 FlyUI Studio.bat`** 即可。用的是 `runtime\python39` 里自带的
Python 3.9 + PySide6 + VTK，源码改动后**不需要重新打包**。

启动时会拉起 OpenVSP 内核（约 1–2 秒），状态栏显示内核版本。

命令行方式（其它模式都在 Python 里，不再单独做 .bat）：

```bat
cd src\v0.2\flyui
..\..\..\runtime\python39\python.exe main.py                     :: 界面（默认 OpenVSP 内核）
..\..\..\runtime\python39\python.exe main.py --backend analytic  :: 界面（解析预览兜底，CI 用）
..\..\..\runtime\python39\python.exe main.py --no-3d             :: 无 3D 视口（远程桌面）
..\..\..\runtime\python39\python.exe main.py --selftest          :: 界面环境自检
```

没有 runtime 时（纯源码环境）：`pip install -r runtime/requirements-lock.txt` 后
`python main.py` 亦可，但内核模式需要绑定 `python39.dll` 的 OpenVSP 包。

**运行依赖去哪拿**：项目网盘「FlyUI-Studio」目录下有两个压缩包 +
`依赖包说明.md`（含 SHA-256、裁剪说明与恢复步骤）：`FlyUI_runtime_python39.zip`
（205.7 MB，解压 663 MB）与 `OpenVSP-3.42.3-win64.zip`（57.4 MB）。

本地 runtime 已裁剪到 **350 MB**（只保留实际加载的 VTK / Qt 模块，脚本见
`tools/trim_deps.py`），删完跑过全量回归。要恢复完整依赖就重新解压原始 zip。

---

## 验收与自检

| 命令 | 覆盖 |
|---|---|
| `python tools/accept.py` | M1 七步：主链路、存档往返、错误可控、降级运行 |
| `python tools/accept_m2.py` | M2 十五步：参数元信息、质量属性、联动、穿模、撤销、授权 |
| `python tools/accept_m3.py` | M3 十八步：几何量、采样间距、规则库、报告落盘与过期标记 |
| `python tools/accept_m3.py --kernel` | 追加质量属性自洽（需 runtime + OpenVSP） |
| `python tools/verify_mapping.py` | **映射回归表 21 项**：每个参数建出来量一遍，判据 ≤0.5% |
| `python tools/accept_kernel.py` | 内核七项：建模、CompGeom、强杀自愈 |
| `python main.py --headless-demo` | 无界面主链路 11 步 |
| `python main.py --selftest` | 界面环境 33 项自检 |
| `python tools/ui_check.py` | 界面行为 12 项（真窗口；`FLYUI_UI_REAL=1` 连 3D） |

当前结果：映射表 **21/21**、M1 **7/7**、M2 **15/15**、M3 **18/18**（含内核 **20/20**）、
内核 **7/7**、demo **11 步**、自检 **33/33**、界面 **12/12**。

---

## 逆向与探测工具

OpenVSP 有近半数参数是派生量（写进去会被 `Update()` 算回），加映射前先探可写性：

| 工具 | 用途 |
|---|---|
| `python tools/dump_openvsp.py` | 抄出 OpenVSP 全部几何类型 / 参数 / 分析类型，产出能力总表 |
| `python tools/probe_xsec.py --geom WING` | 读原值 → 写 ×1.1 → Update → 再读，判定可写还是派生 |
| `python tools/trim_deps.py` | 依赖裁剪：按 PE 导入表算闭包，列出可删的 VTK / Qt 模块 |

产出：`docs/OpenVSP能力总表_20261105.md`（人读）+ `tools/openvsp_capabilities.json`（机读）。

---

## 目录结构

```
src/v0.2/flyui/          应用源码
  core/                  领域层：算例模型、参数元信息、几何量、规则库、校验编排（零 IO）
  app/                   应用层：命令注册表、分发器、异步任务、撤销栈
  infra/                 基础设施：存档、OpenVSP 内核客户端、规则与报告落盘、许可
  assets/                内置规则库（专业资产层的收费内容另放加密资产包）
  host/                  宿主层：Qt 主窗、3D 视口、参数面板、数据面板
  tools/                 验收脚本、无界面 demo、界面检查、OpenVSP 探测
  docs/                  阶段交付记录
runtime/                 Python 3.9 + PySide6 + VTK（663 MB，不进版本库）
spike/                   M0 技术验证产物（本地留档，不进版本库）
validation/              几何对照样本（只保留说明，二进制不进版本库）
FlyUI_Studio_v0.1.1_Windows/  冻结的旧版本成品（不进版本库）
需求规格书_v1.4_正式版.md   需求基线
项目任务规划台.html        项目进度台（单文件，双击即开）
```

### 架构：四层产品视图 + 五层代码实现

两个视图，不是两套代码（详见 `docs/产品架构_v0.4_20261106.md`）：

| 产品四层 | 职责 | 对应代码 |
|---|---|---|
| ① 软件界面层 | 3D 视口、参数面板、数据面板（PySide6 + VTK） | `host/` |
| ② 软件功能层 | OpenVSP 接口、参数映射、建模控制、设计检查、报告生成、优化算法、自然语言驱动 | `app/` + `core/` + `infra/` |
| ③ 专业资产层 | 模型库、参数数据库、模板库（加密资产包） | `assets/` + 算例资产子目录 |
| ④ 授权管理层 | 用户许可、功能权限、设备绑定、数据解密 | `infra/license/` + `app/dispatch.py` |

**分层铁律**：授权判定只允许出现在 `app/dispatch.py` 一处；`core` 与 `infra` 的业务代码
不读许可文件；界面层直接调内核是被禁止的，只能走命令。
专业资产层受授权门控——功能权限（能不能点）→ 数据解密（读不读得出）→ 设备绑定（拷走能不能用）。

---

## 已知限制

- **全机重心拿不到**：OpenVSP 3.42.3 的 MassProp 有 `Total_CG` 键但结果为空，
  报告里该项留空（不用 `[0,0,0]` 冒充）。
- **短舱位置偏出翼外**：pod 的 Y 位置尚未与翼展联动，实测离机身 2.2 m。
- 机身站位由 OpenVSP 均分（`XLocPercent` 是派生量），只能改截面数；逐截面的形状与尺寸已开放。
- 圆截面只有一个直径，宽高会取平均（1.15×1.55 → 1.35×1.35），这是形状约束。
- 翼型只支持 NACA 四位参数化，未接翼型文件（`XS_FILE_AIRFOIL`）。
- 自研 `build.py` / `massprop.py` / `spacing.py` / `analytic_backend.py` 仍在，只服务
  `--backend analytic` 兜底路径；是否彻底删除待定（删后无 OpenVSP 打不开软件）。
- 授权仅有骨架：无 Ed25519 验签、无设备指纹、无宽限期。

详细口径见 `src/v0.2/docs/` 下的阶段记录。
