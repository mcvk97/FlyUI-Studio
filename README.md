# FlyUI Studio

中文界面的飞行器构型设计工作台：按参数搭出机身 / 机翼 / 尾翼 / 短舱，实时重建三维外形，
算湿面积、体积、质量属性与重心，最后生成中文技术报告。

**定位**：OpenVSP 的中文参数前端 + 合理性校验 + 报告生成器。几何、质量、间距一律由
OpenVSP 3.42.3（独立进程）计算，本项目不自研几何算法。

> 当前版本 **v0.2.0**，M2（参数化）与 M3 包 1+2（几何校验）已交付，
> **M3.5（映射对齐）进行中**。首版不收费、不限制功能；授权体系只留骨架。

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
`依赖包说明.md`（含 SHA-256 与恢复步骤）：`FlyUI_runtime_python39.zip`（205.7 MB）
与 `OpenVSP-3.42.3-win64.zip`（57.4 MB）。本地已解压，压缩档不入库。

---

## 验收与自检

| 命令 | 覆盖 |
|---|---|
| `python tools/accept.py` | M1 七步：主链路、存档往返、错误可控、降级运行 |
| `python tools/accept_m2.py` | M2 十五步：参数元信息、质量属性、联动、穿模、撤销、授权 |
| `python tools/accept_m3.py` | M3 十八步：几何量、采样间距、规则库、报告落盘与过期标记 |
| `python tools/accept_m3.py --kernel` | 追加 MassProp 对照（需 runtime + OpenVSP） |
| `python tools/accept_kernel.py` | 内核七项：建模、CompGeom、强杀自愈 |
| `python main.py --headless-demo` | 无界面主链路 11 步 |
| `python main.py --selftest` | 界面环境 33 项自检 |
| `python tools/ui_check.py` | 界面行为 12 项（真窗口；`FLYUI_UI_REAL=1` 连 3D） |

当前结果：M1 **7/7**、M2 **15/15**、M3 **18/18**（含内核 19/20，唯一失败项为惯量口径）、
内核 **7/7**、demo **11/11**、自检 **33/33**、界面 **12/12**。

---

## 逆向与探测工具

OpenVSP 有近半数参数是派生量（写进去会被 `Update()` 算回），加映射前先探可写性：

| 工具 | 用途 |
|---|---|
| `python tools/dump_openvsp.py` | 抄出 OpenVSP 全部几何类型 / 参数 / 分析类型，产出能力总表 |
| `python tools/probe_xsec.py --geom WING` | 读原值 → 写 ×1.1 → Update → 再读，判定可写还是派生 |

产出：`docs/OpenVSP能力总表_20261105.md`（人读）+ `tools/openvsp_capabilities.json`（机读）。

---

## 目录结构

```
src/v0.2/flyui/          应用源码
  core/                  领域层：算例模型、参数元信息、几何量、规则库、校验编排（零 IO）
  app/                   应用层：命令注册表、分发器、异步任务、撤销栈
  infra/                 基础设施：存档、OpenVSP 内核客户端、规则与报告落盘、许可
  host/                  宿主层：Qt 主窗、3D 视口、参数面板、数据面板
  tools/                 验收脚本、无界面 demo、界面检查、OpenVSP 探测
  docs/                  阶段交付记录
runtime/                 Python 3.9 + PySide6 + VTK（663 MB，不进版本库）
spike/                   M0 技术验证产物（本地留档，不进版本库）
validation/              几何对照样本（只保留说明，二进制不进版本库）
FlyUI_Studio_v0.1.1_Windows/  冻结的旧版本成品（不进版本库）
需求规格书_v1.3_正式版.md   需求基线
项目任务规划台.html        项目进度台（单文件，双击即开）
```

架构是五层：宿主 / 应用 / 领域 / 基础设施 / 内核。授权判定只允许出现在
`app/dispatch.py` 一处；`core` 与 `infra` 的业务代码不读许可文件。

---

## 已知限制

- **垂尾面积 / 体积是应有值的 2 倍**：垂尾靠"整翼转 90°"实现，几何高度正确，但
  OpenVSP 的 `TotalArea` 按全展 3.2 m 算。质量属性接 MassProp 时一并修。
- **短舱位置偏出翼外**：pod 的 Y 位置尚未与翼展联动。
- 机身截面只映射了形状（椭圆 / 圆 / 圆角矩形 / 超椭圆）+ 宽高，站位分布未开放。
- 翼型只支持 NACA 四位参数化，未接翼型文件（`XS_FILE_AIRFOIL`）。
- 授权仅有骨架：无 Ed25519 验签、无设备指纹、无宽限期。

详细口径见 `src/v0.2/docs/` 下的阶段记录。
