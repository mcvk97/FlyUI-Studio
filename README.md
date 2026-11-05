# FlyUI Studio

中文界面的飞行器构型设计工作台：按参数搭出机身 / 机翼 / 尾翼 / 短舱，实时重建三维外形，
算湿面积、体积、质量属性与重心，最后生成中文技术报告。几何内核接 OpenVSP 3.42.3（独立进程）。

> 当前版本 **v0.2.0**，处于 M2（参数化）已交付、M3（几何校验）待启动的阶段。
> 首版不收费、不限制功能；授权体系只留骨架。

---

## 快速开始（Windows，免安装）

双击根目录下的脚本即可，用的是 `runtime\python39` 里自带的 Python 3.9 + PySide6 + VTK：

| 文件 | 用途 |
|---|---|
| `启动 FlyUI Studio（v0.2）.bat` | 打开软件（3D 全功能） |
| `启动 FlyUI Studio（无 3D）.bat` | 远程桌面 / 无可用显卡时 |
| `自检（不开界面）.bat` | 跑 33 项自检，窗口停住看结果 |

源码改动后**不需要重新打包**，双击拿到的就是最新代码。

命令行方式：

```bat
cd src\v0.2\flyui
..\..\..\runtime\python39\python.exe main.py            :: 界面（解析预览）
..\..\..\runtime\python39\python.exe main.py --backend openvsp   :: 界面 + 真内核
```

没有 runtime 时（纯源码环境）：`pip install -r runtime/requirements-lock.txt` 后
`python main.py` 亦可，但内核模式需要绑定 `python39.dll` 的 OpenVSP 包。

**运行依赖去哪拿**：项目网盘「FlyUI-Studio」目录下有两个压缩包 +
`依赖包说明.md`（含 SHA-256 与恢复步骤）：`FlyUI_runtime_python39.zip`（205.7 MB）
与 `OpenVSP-3.42.3-win64.zip`（57.4 MB）。

---

## 验收与自检

| 命令 | 覆盖 |
|---|---|
| `python tools/accept_m2.py` | M2 十五步：参数元信息、质量属性、联动、穿模、撤销、授权 |
| `python tools/accept.py` | M1 七步：主链路、存档往返、错误可控、降级运行 |
| `python tools/accept_kernel.py` | 内核七项：建模、CompGeom、强杀自愈（需 runtime + OpenVSP） |
| `python main.py --headless-demo` | 无界面主链路 11 步 |
| `python main.py --selftest` | 界面环境 33 项自检 |
| `python tools/ui_check.py` | 界面行为 12 项（真窗口；`FLYUI_UI_REAL=1` 连 3D） |

当前结果：M2 **15/15**、M1 **7/7**、内核 **7/7**、demo **11/11**、自检 **33/33**、界面 **12/12**。

---

## 目录结构

```
src/v0.2/flyui/          应用源码（v0.1.1 已冻结，不再改动）
  core/                  领域层：算例模型、参数元信息、质量属性、干涉粗判（零 IO）
  app/                   应用层：命令注册表、分发器、异步任务、撤销栈
  infra/                 基础设施：存档、网格、许可、OpenVSP 内核客户端
  host/                  宿主层：Qt 主窗、3D 视口、参数面板、数据面板
  tools/                 验收脚本、无界面 demo、界面检查、截图
  docs/                  阶段交付记录
runtime/                 Python 3.9 + PySide6 + VTK（不进版本库）
spike/                   M0 技术验证产物
validation/              几何对照样本（CAD 文件不进版本库）
需求规格书_v1.3_正式版.md   需求基线
项目任务规划台.html        项目进度台（单文件，双击即开）
```

架构是五层：宿主 / 应用 / 领域 / 基础设施 / 内核。授权判定只允许出现在
`app/dispatch.py` 一处；`core` 与 `infra` 的业务代码不读许可文件。

---

## 已知限制

- 几何后端默认解析预览（外形包络近似），工程数值需 `--backend openvsp`。
- 内核后端暂未映射翼型参数，选 NACA 4412 只在解析预览生效。
- 穿模为包围盒粗判，大后掠 / 大上反的翼面会误报（M3 换表面采样）。
- 默认模板尾翼力臂与机长不匹配，平尾伸出机尾 0.22 m、垂尾 0.57 m。
- 授权仅有骨架：无 Ed25519 验签、无设备指纹、无宽限期。

详细口径见 `src/v0.2/docs/` 下的阶段记录。
