# 运行时目录说明（runtime）

本目录是 FlyUI 的**自包含 Python 运行时**，不是系统 Python，也不是 VibeFlow 的运行时。

## 1. 来源与构成

| 项 | 内容 |
|---|---|
| 基础解释器 | CPython **3.9.13** x64（MSC v.1929），从本机 `D:\VibeFlowStudio\bin` 复制派生 |
| 复制内容 | `python.exe`、`python3.dll`、`python39.dll`、`vcruntime140*.dll`、`DLLs\`、`Lib\`（排除 VibeFlow 私有包 vtk/paraview/adaptor） |
| 为什么是 3.9 | OpenVSP 3.42.3 的 `_vsp.pyd` 只认 `python39.dll`，无法升级 |
| 当前体积 | **约 672 MB**（含 Qt + VTK） |
| 许可证 | `py_LICENSE.txt`（PSF）、`numpy_LICENSE.txt`（BSD-3） |

## 2. 已安装的包（见 `requirements-lock.txt`）

| 包 | 版本 | 必需性 | 用途 |
|---|---|---|---|
| numpy | 1.26.4 | **必需** | OpenVSP 的 `degen_geom` / `utilities` 依赖；数值处理 |
| PySide6_Essentials | 6.10.3 | **必需** | Qt 6.10 的 Python 绑定（GUI 层） |
| shiboken6 | 6.10.3 | **必需** | PySide6 的绑定层 |
| vtk | 9.6.2 | **必需** | 三维视图渲染 |
| matplotlib | 3.9.4 | 可选（VTK 间接带入） | 验证期未直接使用，**可裁** |
| pillow | 11.3.0 | 可选（VTK 间接带入） | 同上，**可裁** |
| fonttools | 4.60.2 | 可选（matplotlib 带入） | 同上，**可裁** |
| contourpy / cycler / kiwisolver / pyparsing / python-dateutil / six / tzdata / zipp / importlib_resources / packaging | — | 可选（间接依赖） | 随上面三个一起裁 |

> 裁剪预估：去掉 matplotlib + pillow + fontTools 及其间接依赖，约可减 **50 MB**。

## 3. 如何重建（在没有本目录时）

```bash
# 1) 从任意 CPython 3.9.13 x64 复制出干净运行时（或安装官方 3.9.13）
# 2) 安装依赖
python -m pip install -r requirements-lock.txt -i https://mirrors.aliyun.com/pypi/simple/
# 3) 验证
python -c "import sys; sys.path.insert(0, r'D:\OpenVSP-3.42.3-win64\python\openvsp'); \
           sys.path.insert(0, r'D:\OpenVSP-3.42.3-win64\python\openvsp_config'); \
           import openvsp_config; openvsp_config._IGNORE_IMPORTS=True; \
           import openvsp; print(openvsp.GetVSPVersion())"
```

## 4. 注意事项

1. **不要升级 Python 版本**——`_vsp.pyd` 绑定 `python39.dll`，3.10+ 会 `DLL load failed`。
2. **不要用 `pip install` 装 OpenVSP**——官方 `setup.py` 会拖入 scipy + matplotlib，且版本不受控；只复制 `openvsp` + `openvsp_config` 两个包目录即可（导入前设 `_IGNORE_IMPORTS=True`）。
3. **本目录可整体复制到其他位置**（已实测可重定位），但 `sys.prefix` 会跟随新路径。
4. `Scripts\` 目录未保留（安装时被清理），如需 CLI 工具（如 `pyside6-uic`）需重新生成。
5. 本运行时**不含** TeX——TeX 由 MiKTeX 单独安装（`C:\Program Files\MiKTeX`），部署方式待定（见技术验证结论汇总 §6）。
