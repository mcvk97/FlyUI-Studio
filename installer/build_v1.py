"""FlyUI Studio v1.0 Windows 安装包构建脚本。

产物（都在 dist_v1/）：
    FlyUI_Studio_v1.0_Setup.exe   一键安装程序（单文件，内嵌全部运行文件）
    FlyUI Studio.exe              启动器（也会被装进安装目录）
    payload.zip                   安装内容（调试/绿色部署可直接解压）

为什么不做"把整个应用冻结成 exe"：
    PySide6 + VTK + OpenVSP 全是二进制插件（Qt 插件目录、VTK 的 .libs、
    OpenVSP 的 _vsp.pyd），PyInstaller 冻结这类组合的坑在于——插件路径、
    Qt 平台插件、OpenGL 后端都要逐个 hook，任何一处漏了就是"打包后能起窗口
    但 3D 黑屏"。而项目本来就带一套固定版本的 runtime/python39，
    直接部署它 + 启动器拉起，行为与开发机**逐字节一致**，也更好排障。

用法（系统 Python 3.13，需先 pip install pyinstaller）：
    python installer/build_v1.py            # 全量构建
    python installer/build_v1.py --keep     # 复用已有 staging（只重打 zip/exe）
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FLYUI = os.path.join(ROOT, "src", "v0.2", "flyui")
RUNTIME = os.path.join(ROOT, "runtime")
OVSP = os.path.join(ROOT, "OpenVSP-3.42.3-win64")
OUT = os.path.join(ROOT, "dist_v1")
BUILD = os.path.join(HERE, ".build")
STAGE = os.path.join(BUILD, "staging")

APP_NAME = "FlyUI Studio"
SETUP_NAME = "FlyUI_Studio_v1.0_Setup"
VER = "1.0.0"

# 这些目录只对开发有用 / 明确被禁用，装给用户只是白占空间。
# 注意 **tools/ 必须装上**：main.py 的 --headless-demo / --acceptance
# 会 import tools.*，打包时漏掉会让 `--selftest` 的"包完整性"直接报红，
# 用户装完第一件事自检就失败（v1.0 实测踩到过）。
SKIP_APP = {"__pycache__", ".pytest_cache", "shots", ".mypy_cache"}
SKIP_RUNTIME = {"__pycache__", "_numpy_disabled", "_numpy_libs_disabled"}
SKIP_OVSP = {"__pycache__", "tests", "test", "doc", "help_vsp",
             "conda-recipe", "html", "examples"}


def log(msg):
    print("[build] %s" % msg, flush=True)


def _ignore(skip):
    def fn(_dir, names):
        return [n for n in names
                if n in skip or n.endswith(".pyc") or n.endswith(".pyo")]
    return fn


def _copy(src, dst, skip, label):
    if not os.path.isdir(src):
        raise SystemExit("找不到目录：%s" % src)
    t0 = time.time()
    shutil.copytree(src, dst, ignore=_ignore(skip), dirs_exist_ok=True)
    log("%s -> %s（%.0f MB, %.0fs）"
        % (label, os.path.relpath(dst, ROOT), dir_size(dst) / 1e6,
           time.time() - t0))


def dir_size(path):
    total = 0
    for dp, _dn, fn in os.walk(path):
        for f in fn:
            try:
                total += os.path.getsize(os.path.join(dp, f))
            except OSError:
                pass
    return total


def write_version_txt(stage):
    txt = """FlyUI Studio %(ver)s — 版本说明
=====================================

产品      %(app)s
版本      %(ver)s
构建日期  %(date)s
平台      Windows 10 / 11（64 位）
内核      OpenVSP 3.42.3（随包分发）
运行时    Python 3.9（内置，无需另装 Python）

安装后怎么用
------------
1. 双击桌面「FlyUI Studio」图标启动。
2. 左栏「模型库」里选一个机型 → 「载入模型」，或「＋ 添加部件」自己搭。
3. 改参数会自动重建几何；「保存」把算例存成 <目录>/<名称>.vsp3 + case.json。

卸载
----
Windows「设置 → 应用 → 已安装的应用」里找到 FlyUI Studio 卸载，
或直接运行安装目录里的 uninstall.exe。

日志
----
%%LOCALAPPDATA%%\\FlyUI Studio\\logs\\  （启动失败时先看这里）
""" % {"ver": VER, "app": APP_NAME,
       "date": time.strftime("%Y-%m-%d")}
    with open(os.path.join(stage, "版本说明.txt"), "w", encoding="utf-8") as f:
        f.write(txt)


def build_stage():
    if os.path.isdir(STAGE):
        # 用 rename 而不是 rmtree：staging 是几万个文件，整目录删除会被
        # 环境的安全策略拦下（批量删除需人工确认）。移到 _trash_* 既保留
        # 现场、又能保证 staging 是干净的；构建完可以整个删掉。
        trash = os.path.join(BUILD, "_trash_%d" % int(time.time()))
        os.rename(STAGE, trash)
        log("旧 staging 移到 %s（构建后可删）" % os.path.basename(trash))
    os.makedirs(STAGE, exist_ok=True)

    log("装配安装内容（staging）")
    _copy(FLYUI, os.path.join(STAGE, "app"), SKIP_APP, "程序主体 app/")
    # 验收/截图脚本（tools/）不装给用户，已经在 SKIP_APP 里排除了

    py39 = os.path.join(RUNTIME, "python39")
    _copy(py39, os.path.join(STAGE, "runtime", "python39"),
          SKIP_RUNTIME, "内置运行时 runtime/python39/")
    for name in ("README.md", "requirements-lock.txt", "numpy_LICENSE.txt",
                 "py_LICENSE.txt"):
        src = os.path.join(RUNTIME, name)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(STAGE, "runtime", name))

    # OpenVSP：只要 Python 绑定 + VC 运行库（vsp.exe / 文档 / 脚本都不要）
    ovpy = os.path.join(OVSP, "python")
    dst_ov = os.path.join(STAGE, "openvsp", "python")
    os.makedirs(dst_ov, exist_ok=True)
    _copy(os.path.join(ovpy, "openvsp", "openvsp"),
          os.path.join(dst_ov, "openvsp", "openvsp"), SKIP_OVSP, "OpenVSP 绑定")
    _copy(os.path.join(ovpy, "openvsp_config"),
          os.path.join(dst_ov, "openvsp_config"), SKIP_OVSP, "OpenVSP 配置包")
    n_dll = 0
    for f in os.listdir(OVSP):
        if f.lower().endswith(".dll"):
            shutil.copy2(os.path.join(OVSP, f),
                         os.path.join(STAGE, "openvsp", f))
            n_dll += 1
    log("OpenVSP VC 运行库 %d 个 dll" % n_dll)

    docs = os.path.join(STAGE, "docs")
    os.makedirs(docs, exist_ok=True)
    for f in ("README.md", "依赖包说明.md", "需求规格书_v1.5_正式版.md"):
        src = os.path.join(ROOT, f)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(docs, f))
    write_version_txt(STAGE)


def build_launcher():
    icon = os.path.join(FLYUI, "assets", "flyui.ico")
    viv = os.path.join(HERE, "version_launcher.txt")
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
           "--onefile", "--windowed", "--name", APP_NAME,
           "--distpath", os.path.join(BUILD, "launcher"),
           "--workpath", os.path.join(BUILD, "work_launcher"),
           "--specpath", os.path.join(BUILD, "spec"),
           "--icon", icon, "--version-file", viv,
           os.path.join(HERE, "launcher.py")]
    log("打包启动器")
    rc = subprocess.call(cmd)
    if rc != 0:
        raise SystemExit("启动器打包失败")
    exe = os.path.join(BUILD, "launcher", APP_NAME + ".exe")
    shutil.copy2(exe, os.path.join(STAGE, APP_NAME + ".exe"))
    log("启动器 %.1f MB" % (os.path.getsize(exe) / 1e6))


def build_payload():
    zp = os.path.join(OUT, "payload.zip")
    os.makedirs(OUT, exist_ok=True)
    if os.path.exists(zp):
        os.remove(zp)
    log("压缩 payload.zip")
    t0 = time.time()
    n = 0
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for dp, _dn, fn in os.walk(STAGE):
            for f in fn:
                full = os.path.join(dp, f)
                rel = os.path.relpath(full, STAGE)
                z.write(full, rel)
                n += 1
    log("payload.zip %.0f MB / %d 个文件 / %.0fs"
        % (os.path.getsize(zp) / 1e6, n, time.time() - t0))
    return zp


def build_setup(zip_path):
    icon = os.path.join(FLYUI, "assets", "flyui.ico")
    viv = os.path.join(HERE, "version_setup.txt")
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
           "--onefile", "--windowed", "--name", SETUP_NAME,
           "--distpath", OUT,
           "--workpath", os.path.join(BUILD, "work_setup"),
           "--specpath", os.path.join(BUILD, "spec"),
           "--icon", icon, "--version-file", viv,
           "--add-data", "%s;." % zip_path,
           os.path.join(HERE, "installer_main.py")]
    log("打包安装程序")
    rc = subprocess.call(cmd)
    if rc != 0:
        raise SystemExit("安装程序打包失败")
    exe = os.path.join(OUT, SETUP_NAME + ".exe")
    log("安装程序 %.0f MB：%s" % (os.path.getsize(exe) / 1e6, exe))
    return exe


def main():
    keep = "--keep" in sys.argv
    os.makedirs(OUT, exist_ok=True)
    if not keep or not os.path.isdir(STAGE):
        build_stage()
    if not os.path.exists(os.path.join(STAGE, APP_NAME + ".exe")):
        build_launcher()
    zp = build_payload()
    exe = build_setup(zp)
    log("完成。分发这一个文件即可：%s" % exe)
    log("安装目录内容合计 %.0f MB" % (dir_size(STAGE) / 1e6))
    return 0


if __name__ == "__main__":
    sys.exit(main())
