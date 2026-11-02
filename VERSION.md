# 版本说明 · v0.1（M0 技术验证冻结）

| 项 | 内容 |
|---|---|
| 版本号 | **v0.1** |
| 冻结日期 | 2026-11-03 |
| 阶段 | M0 技术验证（T0 阶段） |
| 性质 | **验证成果冻结**，不含产品功能实现 |
| 版本管理 | Git tag `v0.1` |
| 上游依赖 | OpenVSP 3.42.3（`D:\OpenVSP-3.42.3-win64`）、CPython 3.9.13（`runtime\python39`）、MiKTeX 25.12 |

---

## 1. 这一版包含什么

### 1.1 文档

| 文件 | 作用 |
|---|---|
| `技术验证计划.md` | 验证方案的完整设计（v0.3，含执行进度） |
| `spike/技术验证结论汇总.md` | **本阶段主交付**：16 项验证的结论、数据、对需求的影响 |
| `spike/T01/T01_环境报告.md` | R12-TV-01 详细报告 |
| `spike/T02/T02_参数映射报告.md` | R12-TV-02/15 详细报告（1501 个参数全表） |
| `spike/T05/T05_STEP报告.md` | R12-TV-05 详细报告（曲面片结论） |
| `spike/L1/L1_license.md` | 许可合规清单（NOSA 1.3 逐条核对） |
| `validation/VALIDATION_B4.md` | STEP 手动验证包的使用说明 |
| `需求规格书_并入R12-TV-13~15_待确认.md` | 需求改动稿（**未上传项目盘，待确认**） |

### 1.2 代码（`spike/`）

**内核封装层**（M1 可直接复用）
- `T01/vspcore.py` — 8 条硬规则的代码化 + v2 加固层（破坏性参数黑名单、安全翼型导入、清场分析、计数替代）

**验证脚本**（13 个，全部可重跑）
- `T01/` 内核可用性（t01_run / t01_worker / t01_negative）
- `T02/` 参数扫描（t02_scan + make_report）
- `T03/` 性能与口径（t03_precision）
- `T04/` 回读 / 质量属性 / 翼型（t04_11_12）
- `T05/` STEP 结构自检 + 单位后处理（t05_inspect / step_unit_fix / build_demo_step / b737_step）
- `T06/` Qt+VTK 帧率与延迟（t06_fps / t06_qvtk）
- `T08/` 中文 TeX（t08_tex）
- `T10/` 进程隔离与污染治理（t10_t14）
- `T15/` 静默失败专项（t15_silent）
- `E2E/` 端到端主链路（e2e_pipeline）

### 1.3 数据

- `spike/*/artifacts/*.json` — 全部原始实测数据
- `validation/` — 3 份 STEP + STL/IGES/OBJ/vsp3 样本（供 CAD 手动验证）

---

## 2. 这一版**不包含**什么

| 项 | 原因 | 如何获得 |
|---|---|---|
| `runtime/python39`（672 MB） | 体积过大，且可用 lock 重建 | `runtime/requirements-lock.txt` + `runtime/README.md` |
| 二进制几何产物（`.stp`/`.stl`/`.igs`/`.obj`/`.vsp3`） | 可由脚本重新生成 | 跑 `spike/T05/build_demo_step.py` |
| OpenVSP 安装目录（130 MB） | 第三方软件 | 官方发布包 |
| MiKTeX（481 MB） | 第三方软件 | 官方安装包 |

> **本仓库只有源码、文档与 JSON 数据，约 15 MB。** 完整可运行环境需按 `runtime/README.md` 重建。

---

## 3. 环境要求（复现验证结果的最低条件）

| 组件 | 版本 | 位置 |
|---|---|---|
| 操作系统 | Windows 11 build 22621（Win10 未验） | — |
| Python | **3.9.13 x64**（不可升级，`_vsp.pyd` 绑 python39.dll） | `runtime\python39` |
| OpenVSP | **3.42.3** | `D:\OpenVSP-3.42.3-win64` |
| PySide6 | 6.10.3（Qt 6.10） | pip |
| VTK | 9.6.2 | pip |
| numpy | 1.26.4 | pip |
| MiKTeX | 25.12 | `C:\Program Files\MiKTeX` |
| GPU | 支持 OpenGL 4.5（验证用 RTX 5070） | — |

一键安装 Python 依赖：
```bash
runtime\python39\python.exe -m pip install -r runtime\requirements-lock.txt -i https://mirrors.aliyun.com/pypi/simple/
```

---

## 4. 验证结论摘要

| 判定 | 数量 | 项目 |
|---|---|---|
| **PASS** | 13 | R12-TV-01/02/03/04/06/07/08/10/11/12/13/14/15 |
| **CONDITIONAL** | 1 | R12-TV-05（STEP 为曲面片集合，非实体） |
| **⚠ 需关注** | 1 | R12-TV-09（安装包 **1.28 GB**，距 1.5 GB 上限仅剩 220 MB） |
| **附加** | 2 | L1 许可合规、E2E 主链路贯通 |

**结论**：OpenVSP 3.42.3 + CPython 3.9 的技术路线成立，可以进入 M1。但有 **7 条行为陷阱**必须写进架构约束（详见汇总报告 §4），其中 4 条已在 `vspcore.py` 里代码化。

---

## 5. v0.1 冻结时仍存在的问题

### 5.1 阻塞 M1 的

| # | 问题 | 建议动作 |
|---|---|---|
| 1 | 安装包 1.28 GB 逼近上限 | 裁 matplotlib/pillow（−50 MB）、裁 MiKTeX 冗余（−40 MB） |

### 5.2 需要在 M1 中规避的

| # | 问题 | 规避方式 |
|---|---|---|
| 2 | 验证用的 Qt 6.10 非 LTS（需求规划 6.5/6.8） | M1 定版时确认；若换 6.5 需复测帧率 |
| 3 | MiKTeX 依赖 FNDB，不能复制目录部署 | 打包方案需专门设计或用 portable 版 |
| 4 | PySide6-Essentials 不含 QtCharts / QtDataVisualization | 若需图表，改装 PySide6 完整版 |
| 5 | STEP 是曲面片，非实体 | 需求 FR-EXP-02 措辞改为「可缝合曲面片」 |

### 5.3 待办

| # | 待办 | 状态 |
|---|---|---|
| 6 | 需求并入稿上传项目盘 | 等确认 |
| 7 | STEP 在 CAD 中的缝合表现 | 等回填 `validation/VALIDATION_B4.md` |
| 8 | 多机 / Win10 复现 | 未做 |
| 9 | TeX 报告级验证（长文+多图） | 未做，仅 2 页样例 |

---

## 6. 下一步（M1 准入）

1. 体积裁剪至 1.1 GB 以内
2. 需求侧确认 STEP 口径与短舱收缩比降级
3. 按 `vspcore.py` 的加固层搭产品骨架（进程隔离 + 参数映射 + 清场分析）
4. 补齐多机与 Win10 验证

---

*本文件随 v0.1 tag 一同冻结。后续变更请在新版本中记录，不要修改本文件。*
