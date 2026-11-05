"""FlyUI Studio — Windows 打包脚本（可重现构建）。

为什么不用 `--collect-submodules core`：
    `core` 这个名字与 numpy 的内部包同名，PyInstaller 会把它解析成
    numpy.core 的一堆子模块，我们自己的 core.ports 反而漏掉。
    所以这里从 host.selftest 的 REQUIRED_MODULES 取"我们自己的模块清单"，
    逐个 --hidden-import，清单只有一处维护，打包漏文件会立刻被自检抓到。

用法（在项目根目录）：
    .venv\\Scripts\\python.exe build_tools\\build_exe.py

产物：dist_win/FlyUI Studio/FlyUI Studio.exe（+ _internal）
"""

from __future__ import annotations

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FLYUI = os.path.join(ROOT, "flyui")

sys.path.insert(0, FLYUI)

NAME = "FlyUI Studio"
# 允许用环境变量改输出目录（重复打包时避免与旧产物冲突）
DIST = os.environ.get("FLYUI_DIST") or os.path.join(ROOT, "dist_win")
WORK = os.environ.get("FLYUI_WORK") or os.path.join(ROOT, "build_win")

# 运行时用到的第一方模块（与 selftest 共用同一份清单）
EXTRA_MODULES = [
    "core.ports",
    "tools.headless_demo",
    "tools.accept",
]

# VTK 子模块按需引入（体积红线：不 import vtkmodules.all）
VTK_MODULES = [
    "vtkmodules.qt.QVTKRenderWindowInteractor",
    "vtkmodules.vtkRenderingOpenGL2",
    "vtkmodules.vtkRenderingFreeType",
    "vtkmodules.vtkFiltersModeling",
    "vtkmodules.vtkInteractionStyle",
    "vtkmodules.vtkFiltersCore",
    "vtkmodules.vtkCommonCore",
    "vtkmodules.vtkCommonDataModel",
    "vtkmodules.vtkRenderingCore",
    "vtkmodules.vtkIOImage",
    "vtkmodules.vtkIOGeometry",
]


def module_list():
    sys.path.insert(0, FLYUI)
    from host.selftest import REQUIRED_MODULES
    mods = list(dict.fromkeys(list(REQUIRED_MODULES) + EXTRA_MODULES))
    return mods


def main():
    if not os.path.exists(os.path.join(FLYUI, "main.py")):
        print("找不到 flyui/main.py，请在项目根目录运行")
        return 2

    mods = module_list()
    icon = os.path.join(FLYUI, "assets", "flyui.ico")

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--windowed", "--clean",
        "--name", NAME,
        "--distpath", DIST,
        "--workpath", WORK,
        "--paths", FLYUI,
        "--add-data", f"{os.path.join(FLYUI, 'VERSION')};flyui",
        "--add-data", f"{os.path.join(FLYUI, 'assets')};flyui/assets",
    ]
    if os.path.exists(icon):
        cmd += ["--icon", icon]
    for m in mods + VTK_MODULES:
        cmd += ["--hidden-import", m]
    cmd.append(os.path.join(FLYUI, "main.py"))

    print(f"打包 {NAME}")
    print(f"  第一方模块 {len(mods)} 个 / VTK 模块 {len(VTK_MODULES)} 个")
    rc = subprocess.call(cmd)
    if rc != 0:
        print("打包失败")
        return rc
    out = os.path.join(DIST, NAME, f"{NAME}.exe")
    print("\n完成：", out)
    print("大小：", _dir_size(os.path.join(DIST, NAME)) // (1024 * 1024), "MB")
    return 0


def _dir_size(path):
    total = 0
    for dp, _dn, fn in os.walk(path):
        for f in fn:
            try:
                total += os.path.getsize(os.path.join(dp, f))
            except OSError:
                pass
    return total


if __name__ == "__main__":
    sys.exit(main())
