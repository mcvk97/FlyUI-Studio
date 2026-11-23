"""FlyUI Studio v1.0 一键安装程序。

为什么不用 Inno Setup / NSIS：本机没有这两套工具，而"能重现构建"比
"用最标准的安装器"更重要。这个安装器只用 Python 标准库 + Windows 自带
能力（PowerShell 建快捷方式、winreg 写卸载项），几十行就能跑通，
并且能被 PyInstaller 打成单文件 exe。

用法：
    FlyUI_Studio_v1.0_Setup.exe                 交互安装（默认目录，一步到位）
    FlyUI_Studio_v1.0_Setup.exe --silent <目录>  静默安装（自动化/批量部署）
    uninstall.exe                               卸载（安装时复制到安装目录）
    uninstall.exe --silent                      静默卸载

安装位置：%LOCALAPPDATA%\\Programs\\FlyUI Studio
  —— 选用户目录而不是 Program Files，是为了不需要管理员权限：
     双击就能装完，也不会因为 UAC 卡住新手。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import winreg
import zipfile

APP_NAME = "FlyUI Studio"
APP_VER = "1.0.0"
APP_ID = "FlyUIStudio"                 # 注册表键名
PUBLISHER = "FlyUI"

REG_UNINST = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\%s" % APP_ID
REG_APP = r"Software\%s" % APP_ID


# ---------------------------------------------------------------- 路径

def install_dir():
    base = (os.environ.get("LOCALAPPDATA")
            or os.path.join(os.path.expanduser("~"), "AppData", "Local"))
    return os.path.join(base, "Programs", APP_NAME)


def payload_dir():
    """payload.zip 的位置：打包后在 sys._MEIPASS，源码运行时在本目录。"""
    meipass = getattr(sys, "_MEIPASS", "")
    for d in (meipass, os.path.dirname(os.path.abspath(__file__))):
        if d and os.path.exists(os.path.join(d, "payload.zip")):
            return d
    return ""


def is_uninstall_mode():
    name = os.path.basename(sys.executable).lower()
    return "uninstall" in name or "--uninstall" in sys.argv


def _silent_target():
    """--silent [目录]：给了目录就装到那里（自动化测试用）。"""
    if "--silent" in sys.argv:
        i = sys.argv.index("--silent")
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
        return install_dir()
    return None


# ---------------------------------------------------------------- 系统交互

def msg(text, title=APP_NAME, flags=0x40):
    """0x40 = 信息图标，0x10 = 错误。无 GUI 会话下静默返回。"""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, flags)
    except Exception:                      # noqa: BLE001
        print("[%s] %s" % (title, text))


def ask_yes_no(text, title=APP_NAME):
    try:
        import ctypes
        r = ctypes.windll.user32.MessageBoxW(
            None, text, title, 0x04 | 0x40)     # MB_YESNO | MB_ICONINFORMATION
        return r == 6                            # IDYES
    except Exception:                      # noqa: BLE001
        return True


def make_shortcut(lnk_path, target, workdir, icon=None, desc=""):
    """用 PowerShell 的 WScript.Shell 建 .lnk（避免引入 pywin32）。"""
    lnk = lnk_path.replace("'", "''")
    tgt = target.replace("'", "''")
    wd = workdir.replace("'", "''")
    ic = (icon or "").replace("'", "''")
    ps = (
        "$s=(New-Object -COM WScript.Shell).CreateShortcut('%s');"
        "$s.TargetPath='%s';$s.WorkingDirectory='%s';$s.Description='%s';%s$s.Save()"
        % (lnk, tgt, wd, desc, ("$s.IconLocation='%s';" % ic) if ic else "")
    )
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                        "-ExecutionPolicy", "Bypass", "-Command", ps],
                       capture_output=True, timeout=60)
        return os.path.exists(lnk_path)
    except Exception:                      # noqa: BLE001
        return False


def desktop_dir():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion"
                            r"\Explorer\User Shell Folders") as k:
            v, _ = winreg.QueryValueEx(k, "Desktop")
        return os.path.expandvars(v)
    except OSError:
        return os.path.join(os.path.expanduser("~"), "Desktop")


def start_menu_dir():
    base = (os.environ.get("APPDATA")
            or os.path.join(os.path.expanduser("~"), "AppData", "Roaming"))
    return os.path.join(base, "Microsoft", "Windows", "Start Menu", "Programs")


# ---------------------------------------------------------------- 安装 / 卸载

def _extract(zip_path, target):
    tmp = target + ".__new"
    if os.path.isdir(tmp):
        shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp, exist_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(tmp)
    return tmp


def _swap_in(tmp, target):
    """先把包装到临时目录再换上去：中途失败不会留下半个安装。"""
    if os.path.isdir(target):
        old = target + ".__old"
        shutil.rmtree(old, ignore_errors=True)
        os.rename(target, old)
        os.rename(tmp, target)
        shutil.rmtree(old, ignore_errors=True)
    else:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        os.rename(tmp, target)


def _write_uninstall_reg(target):
    exe = os.path.join(target, "uninstall.exe")
    ico = os.path.join(target, "app", "assets", "flyui.ico")
    size = 0
    for dp, _dn, fn in os.walk(target):
        for f in fn:
            try:
                size += os.path.getsize(os.path.join(dp, f))
            except OSError:
                pass
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_UNINST) as k:
            winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
            winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, APP_VER)
            winreg.SetValueEx(k, "Publisher", 0, winreg.REG_SZ, PUBLISHER)
            winreg.SetValueEx(k, "DisplayIcon", 0, winreg.REG_SZ,
                              ico if os.path.exists(ico) else exe)
            winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, target)
            winreg.SetValueEx(k, "UninstallString", 0, winreg.REG_SZ,
                              '"%s"' % exe)
            winreg.SetValueEx(k, "QuietUninstallString", 0, winreg.REG_SZ,
                              '"%s" --silent' % exe)
            winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(k, "EstimatedSize", 0, winreg.REG_DWORD,
                              int(size // 1024))
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_APP) as k:
            winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, target)
            winreg.SetValueEx(k, "Version", 0, winreg.REG_SZ, APP_VER)
    except OSError:
        pass


def install(target=None, silent=False):
    target = os.path.normpath(target or install_dir())
    src = payload_dir()
    if not src:
        msg("安装包损坏：找不到 payload.zip。\n\n请重新下载安装程序。",
            flags=0x10)
        return 2
    if not silent and os.path.isdir(target) and \
            os.path.exists(os.path.join(target, "FlyUI Studio.exe")):
        if not ask_yes_no("%s 已安装在：\n%s\n\n要重新安装（覆盖）吗？"
                          % (APP_NAME, target), "已安装"):
            return 1
    if not silent and not ask_yes_no(
            "将安装 %s %s 到：\n%s\n\n（约需 300 MB 磁盘空间）\n\n继续吗？"
            % (APP_NAME, APP_VER, target), "安装"):
        return 1

    try:
        tmp = _extract(os.path.join(src, "payload.zip"), target)
    except Exception as e:                 # noqa: BLE001
        msg("解压失败：%s\n\n目标目录：%s" % (e, target), flags=0x10)
        return 2

    # 卸载程序 = 本安装器自身（复制过去，运行时靠文件名判断模式）
    try:
        me = os.path.abspath(sys.executable)
        if os.path.basename(me).lower().startswith("python"):
            me = ""                        # 源码调试运行时不复制
        if me:
            shutil.copy2(me, os.path.join(tmp, "uninstall.exe"))
    except Exception:                      # noqa: BLE001
        pass

    try:
        _swap_in(tmp, target)
    except Exception as e:                 # noqa: BLE001
        msg("安装失败（可能文件被占用）：%s\n\n目标目录：%s" % (e, target),
            flags=0x10)
        shutil.rmtree(tmp, ignore_errors=True)
        return 2

    exe = os.path.join(target, "FlyUI Studio.exe")
    ico = os.path.join(target, "app", "assets", "flyui.ico")
    make_shortcut(os.path.join(desktop_dir(), "%s.lnk" % APP_NAME),
                  exe, target, ico, "飞行器构型设计工作台")
    sm = os.path.join(start_menu_dir(), APP_NAME)
    os.makedirs(sm, exist_ok=True)
    make_shortcut(os.path.join(sm, "%s.lnk" % APP_NAME), exe, target, ico,
                  "飞行器构型设计工作台")
    _write_uninstall_reg(target)

    if silent:
        return 0
    if ask_yes_no("%s %s 安装完成。\n\n位置：%s\n\n现在启动吗？"
                  % (APP_NAME, APP_VER, target), "安装完成"):
        try:
            subprocess.Popen([exe], cwd=target)
        except OSError:
            pass
    return 0


def _rm(path):
    try:
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        elif os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def uninstall(silent=False):
    target = install_dir()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_APP) as k:
            target = winreg.QueryValueEx(k, "InstallLocation")[0] or target
    except OSError:
        pass
    if not silent and not ask_yes_no(
            "确定卸载 %s 吗？\n\n安装目录：%s\n\n"
            "（你自己另存的算例文件不会被删除）" % (APP_NAME, target), "卸载"):
        return 1
    _rm(os.path.join(desktop_dir(), "%s.lnk" % APP_NAME))
    _rm(os.path.join(start_menu_dir(), APP_NAME))
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, REG_UNINST)
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, REG_APP)
    except OSError:
        pass
    # 自己正在运行：把删除动作交给一个延迟进程，否则删不掉当前 exe
    here = os.path.abspath(sys.executable)
    if os.path.normpath(here).lower().startswith(os.path.normpath(target).lower()):
        ps = ("Start-Sleep -Milliseconds 700;"
              "Remove-Item -LiteralPath '%s' -Recurse -Force -ErrorAction SilentlyContinue"
              % target.replace("'", "''"))
        try:
            subprocess.Popen(["powershell", "-NoProfile", "-Command", ps],
                             creationflags=0x08000000)   # CREATE_NO_WINDOW
        except OSError:
            pass
    else:
        _rm(target)
    if not silent:
        msg("%s 已卸载。" % APP_NAME, "卸载完成")
    return 0


def main():
    silent = "--silent" in sys.argv
    if is_uninstall_mode():
        return uninstall(silent=silent)
    target = _silent_target()
    return install(target=target, silent=bool(target or silent))


if __name__ == "__main__":
    sys.exit(main())
