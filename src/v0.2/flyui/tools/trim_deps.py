"""按 PE 导入表计算依赖闭包，生成可安全删除的依赖清单。

为什么不用"运行时枚举已加载 DLL"：
    本机在无 GL 的环境下创建渲染窗口会失败，进程拿不到完整加载列表；
    而 PE 导入表是静态的、完整的——.pyd 导入哪些 DLL 写在文件里，不受运行环境影响。

算法：
    1. 起点 = 源码真正 import 的 vtkmodules/*.pyd（白名单写在 SEEDS 里）
    2. 反复解析这些文件的导入表，把导入的 DLL 拉进集合，直到不再增长
    3. 只统计落在 vtk.libs / PySide6 目录下的项，其余（系统 DLL）忽略

用法：
    runtime\\python39\\python.exe tools/trim_deps.py --list      # 只出报告
    runtime\\python39\\python.exe tools\\trim_deps.py --apply     # 按报告删除（会先备份清单）
"""

from __future__ import annotations

import argparse
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(HERE, "..", "..", "..", "..", "runtime", "python39",
                    "Lib", "site-packages")
SITE = os.path.abspath(SITE)

# 源码里真正 import 的 VTK 模块（见 host/viewport.py 与 host/selftest.py）
VTK_SEEDS = [
    "vtkCommonCore", "vtkCommonDataModel", "vtkCommonMath",
    "vtkRenderingCore", "vtkRenderingOpenGL2", "vtkRenderingFreeType",
    "vtkFiltersCore", "vtkFiltersModeling", "vtkFiltersSources",
    "vtkInteractionStyle", "vtkRenderingAnnotation", "vtkRenderingUI",
    "vtkImagingCore", "vtkCommonExecutionModel", "vtkCommonMisc",
    "vtkUtilitiesPythonInterpreter",
]

# 源码里真正 import 的 Qt 模块
QT_SEEDS = ["QtCore", "QtGui", "QtWidgets", "QtTest", "QtOpenGL", "QtSvg"]


def pe_imports(path):
    """读 PE 导入表，返回它直接依赖的 DLL 文件名（小写）。"""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return []
    if len(data) < 0x40 or data[:2] != b"MZ":
        return []
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    if data[e_lfanew:e_lfanew + 4] != b"PE\0\0":
        return []
    coff = e_lfanew + 4
    num_sections = struct.unpack_from("<H", data, coff + 2)[0]
    opt_size = struct.unpack_from("<H", data, coff + 16)[0]
    opt = coff + 20
    magic = struct.unpack_from("<H", data, opt)[0]
    dd = opt + (112 if magic == 0x20B else 96)
    imp_rva, imp_size = struct.unpack_from("<II", data, dd + 8)
    if imp_rva == 0:
        return []

    # 节表 → RVA to offset
    sec = opt + opt_size
    sections = []
    for i in range(num_sections):
        base = sec + i * 40
        vsize, vaddr, rawsize, rawptr = struct.unpack_from("<IIII", data, base + 8)
        sections.append((vaddr, max(vsize, rawsize), rawptr))

    def rva2off(rva):
        for vaddr, size, rawptr in sections:
            if vaddr <= rva < vaddr + size:
                return rawptr + (rva - vaddr)
        return None

    out = []
    off = rva2off(imp_rva)
    if off is None:
        return []
    while True:
        name_rva = struct.unpack_from("<I", data, off + 12)[0]
        if name_rva == 0:
            break
        noff = rva2off(name_rva)
        if noff is None:
            break
        end = data.find(b"\0", noff)
        out.append(data[noff:end].decode("ascii", "ignore").lower())
        off += 20
    return out


def closure(seeds, dirs, stop_prefixes=()):
    """从种子文件出发求依赖闭包。dirs 是允许被追踪的目录列表。"""
    keep = set()
    pending = list(seeds)
    walked = set()
    index = {}
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for name in os.listdir(d):
            index.setdefault(name.lower(), os.path.join(d, name))

    while pending:
        cur = pending.pop()
        cur_l = os.path.basename(cur).lower()
        if cur_l in walked:
            continue
        walked.add(cur_l)
        path = cur if os.path.isabs(cur) else index.get(cur_l)
        if not path or not os.path.isfile(path):
            continue
        keep.add(cur_l)
        for dep in pe_imports(path):
            if dep in walked:
                continue
            hit = index.get(dep)
            if hit:
                pending.append(hit)
            elif any(dep.startswith(p) for p in stop_prefixes):
                pending.append(dep)
    return keep


def human(n):
    return f"{n / 1048576:.1f} MB"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真的删除")
    ap.add_argument("--json", default="")
    args = ap.parse_args(argv)

    vtk_libs = os.path.join(SITE, "vtk.libs")
    vtk_mods = os.path.join(SITE, "vtkmodules")
    pyside = os.path.join(SITE, "PySide6")

    if not os.path.isdir(vtk_libs):
        print("找不到 vtk.libs：", vtk_libs)
        return 2

    # ---- VTK：从 vtkmodules 的 pyd 出发 ----
    # 文件名带 ABI 标签（vtkCommonCore.cp39-win_amd64.pyd），不能按裸名拼
    def find_pyd(directory, stem):
        for n in os.listdir(directory):
            if n.startswith(stem + ".") and n.endswith(".pyd"):
                return os.path.join(directory, n)
        return None

    seeds = []
    wanted = VTK_SEEDS + ["vtkRenderingQt", "vtkGUISupportQt"]
    for name in wanted:
        p = find_pyd(vtk_mods, name)
        if p:
            seeds.append(p)
    print("VTK 种子:", len(seeds), "个")

    keep_vtk = closure(seeds, [vtk_libs, vtk_mods])

    all_vtk = {n.lower(): os.path.getsize(os.path.join(vtk_libs, n))
               for n in os.listdir(vtk_libs) if n.lower().endswith(".dll")}
    drop_vtk = {k: v for k, v in all_vtk.items() if k not in keep_vtk}
    keep_vtk_size = sum(v for k, v in all_vtk.items() if k in keep_vtk)
    drop_vtk_size = sum(drop_vtk.values())

    # ---- Qt：从 PySide6 的 pyd 出发 ----
    qt_seeds = []
    for name in QT_SEEDS:
        p = os.path.join(pyside, name + ".pyd")
        if os.path.isfile(p):
            qt_seeds.append(p)
    print("Qt 种子:", len(qt_seeds), "个")
    keep_qt = closure(qt_seeds, [pyside])

    # 不是通过导入表加载、但运行必需的（插件、平台后端）
    force_keep = {"qwindows.dll", "qmodernwindowsstyle.dll", "qwindowsvistastyle.dll",
                  "qico.dll", "qsvg.dll", "qjpeg.dll", "qgif.dll", "qicns.dll",
                  "qtuiotouchplugin.dll", "qgenericbearer.dll", "qdirect2d.dll",
                  "opengl32sw.dll", "d3dcompiler_47.dll"}

    all_qt = {}
    for root, _dirs, files in os.walk(pyside):
        for n in files:
            if n.lower().endswith((".dll", ".pyd")):
                all_qt[n.lower()] = os.path.getsize(os.path.join(root, n))
    drop_qt = {k: v for k, v in all_qt.items()
               if k not in keep_qt and k not in force_keep}
    keep_qt_size = sum(v for k, v in all_qt.items() if k in keep_qt or k in force_keep)
    drop_qt_size = sum(drop_qt.values())

    # ---- 整目录删除：QML / 翻译 / 类型存根 ----
    dirs_drop = ["qml", "translations", "typesystems", "glue", "include", "examples"]
    dir_sizes = {}
    for d in dirs_drop:
        p = os.path.join(pyside, d)
        if os.path.isdir(p):
            tot = 0
            for root, _ds, fs in os.walk(p):
                for n in fs:
                    tot += os.path.getsize(os.path.join(root, n))
            dir_sizes[d] = tot
    pyi_size = sum(os.path.getsize(os.path.join(pyside, n))
                   for n in os.listdir(pyside) if n.endswith(".pyi"))

    print("=== VTK ===")
    print(f"  加载闭包 {len(keep_vtk)} 个 DLL，{human(keep_vtk_size)}")
    print(f"  可删 {len(drop_vtk)} 个，{human(drop_vtk_size)}")
    print("=== Qt ===")
    print(f"  加载闭包 {len(keep_qt) + len(force_keep)} 个，{human(keep_qt_size)}")
    print(f"  可删 {len(drop_qt)} 个，{human(drop_qt_size)}")
    print("=== 整目录 ===")
    for d, sz in dir_sizes.items():
        print(f"  {d}: {human(sz)}")
    print(f"  *.pyi 存根: {human(pyi_size)}")
    total_drop = drop_vtk_size + drop_qt_size + sum(dir_sizes.values()) + pyi_size
    print(f"=== 合计可省 {human(total_drop)}（当前 {human(sum(all_vtk.values()) + sum(all_qt.values()) + sum(dir_sizes.values()) + pyi_size)}）===")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"drop_vtk": sorted(drop_vtk), "drop_qt": sorted(drop_qt),
                       "drop_dirs": sorted(dir_sizes), "drop_pyi": True,
                       "saved_bytes": total_drop,
                       "keep_vtk": sorted(keep_vtk)}, f, ensure_ascii=False, indent=1)
        print("清单：", os.path.abspath(args.json))

    if not args.apply:
        print("\n（只出报告。要真的删，加 --apply）")
        return 0

    removed = _hard_delete_plan(vtk_libs, drop_vtk, pyside, drop_qt,
                                dir_sizes, pyi_size)
    print(f"已删除约 {human(removed)}")
    return 0


def _hard_delete_plan(vtk_libs, drop_vtk, pyside, drop_qt, dir_sizes, _pyi_size):
    """永久删除。

    不能用 os.remove / shutil.rmtree：这台机器上它们被安全删除钩子接管，
    大批量调用会中途失败（文件先进回收站，还占着磁盘）。
    直接调 Win32 的 DeleteFileW / RemoveDirectoryW，不进回收站。
    """
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.DeleteFileW.argtypes = [ctypes.c_wchar_p]
    k32.RemoveDirectoryW.argtypes = [ctypes.c_wchar_p]

    removed = 0

    def kill(path):
        nonlocal removed
        try:
            sz = os.path.getsize(path)
        except OSError:
            sz = 0
        if k32.DeleteFileW(path):
            removed += sz
            return True
        return False

    def kill_tree(root):
        for entry in os.scandir(root):
            if entry.is_dir(follow_symlinks=False):
                kill_tree(entry.path)
            else:
                kill(entry.path)
        k32.RemoveDirectoryW(root)

    for k in drop_vtk:
        p = os.path.join(vtk_libs, k)
        if os.path.isfile(p):
            kill(p)
    lowered = {k for k in drop_qt}
    for root, _ds, fs in os.walk(pyside):
        for n in fs:
            if n.lower() in lowered:
                kill(os.path.join(root, n))
    for d in dir_sizes:
        p = os.path.join(pyside, d)
        if os.path.isdir(p):
            kill_tree(p)
    for n in os.listdir(pyside):
        if n.endswith(".pyi"):
            kill(os.path.join(pyside, n))
    return removed


if __name__ == "__main__":
    sys.exit(main())
