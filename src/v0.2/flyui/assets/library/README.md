# 模型库（含模板库）

**当前状态（2026-11-11）：外部 vsp3 素材库已实现**，但形态与下面的"复制入库"不同——
先做的是**索引式**：扫描用户指定的目录，素材留在原处，不复制、不改名。

- 实现：`infra/library/local.py`（`LocalModelLibrary`，AssetPort 实现）
- 命令：`library.dirs / addDir / removeDir / list / inspect / newCase`
- 界面：「模型」功能区（`host/panels/library_panel.py`）
- 配置与索引缓存：`%APPDATA%\FlyUI Studio\library.json`（`FLYUI_LIBRARY` 可覆盖）
- 验收：`tools/verify_library.py`（12 步）

索引式的取舍：素材改了立刻反映，不用维护第二份副本；代价是文件被搬走后条目失效。
**下面的目录形状仍然是"入库式"资产的约定**，等做加密分发与资产包时按它来。

用户 2026-11-06 明确：

- **模型库和模板库是同一个意思**，合并为一类资产，不再分开做。
- 内容**大部分是已有的 `.vsp3` 文件**，后续由用户指挥开发，不凭空编造。

---

## 约定好的目录形状（实现时按这个来）

```
assets/library/
├── index.json                 # 资产索引（AssetItem 列表）
└── <item_id>/
    ├── model.vsp3             # OpenVSP 原生文件（主资产）
    ├── case.json              # 算例包（参数 + 材料 + 结构连接），可选
    ├── meta.json              # 来源、编制依据、版本、标签（FR-AST-10）
    └── thumb.png              # 缩略图，可选
```

## index.json 的条目形状

对应 `core/ports.py` 的 `AssetItem`：

```json
{
  "id": "ga-single-prop",
  "name": "单发螺旋桨通用飞机",
  "kind": "model",
  "path": "ga-single-prop",
  "summary": "四座、上单翼、固定起落架",
  "tags": ["通用飞机", "上单翼"],
  "version": "1.0",
  "source": "（必须填：来源与编制依据，空的不许入库）"
}
```

## 为什么用 vsp3 而不是自建格式

`.vsp3` 是 OpenVSP 的原生工程文件，几何、参数、分析设置全在里面，
用它可以：

1. 在 OpenVSP 图形界面里直接打开核对，不依赖本软件；
2. 避免"我们的模型格式"和"OpenVSP 的模型"两份数据不一致。

导入时读 `.vsp3` 映射回本软件的参数模型；映射不上的参数在元数据里标注，
不要静默丢弃。

## 实现时的约束（来自需求书 §4.12）

- 读取必须过授权门（`LicensePort.check("professional")`），界面层不得直接访问本目录。
- 资产包加密与解密密钥由许可派生（FR-AST-03），`index.json` 里不放任何密钥。
- 许可到期后，用本库建的算例仍要能打开、查看、导出（FR-AST-09）。
- **没有来源的资产不许入库**（FR-AST-10）。

## 现在能做什么

外部素材库可用（见文首）。入库式资产包（复制到 `assets/library/<item_id>/`、加密、
版本与来源校验）仍未开发，目录先留空。
