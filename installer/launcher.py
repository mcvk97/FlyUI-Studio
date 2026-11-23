"""FlyUI Studio 启动器（装进安装目录的 FlyUI Studio.exe）。

为什么需要它而不是让快捷方式直接指向 pythonw.exe：
- pythonw.exe 的任务栏图标、进程名都是 Python，用户看不出这是哪个软件；
- 快捷方式要带一长串参数（app/main.py），用户自己找不到主程序；
- 启动器还能在缺文件时给出明确提示，而不是"双击没反应"。

它**只做一件事**：用随包分发的 runtime 拉起 app/main.py，随后立即退出，
不占常驻内存，也不接管子进程的生命周期。
"""

from __future__ import annotations

import os
import sys
import subprocess


def _root():
    """安装目录 = 本 exe 所在目录。"""
    return os.path.dirname(os.path.abspath(sys.executable))


def _fail(msg):
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, msg, "FlyUI Studio", 0x10)
    except Exception:                       # noqa: BLE001
        print(msg)
    sys.exit(2)


def main():
    root = _root()
    # 用 python.exe + CREATE_NO_WINDOW，而不是 pythonw.exe：
    # 随包的 runtime 只带了 python.exe（裁剪版没打 pythonw），
    # 而 CREATE_NO_WINDOW 同样能让控制台窗口不出现。
    py = os.path.join(root, "runtime", "python39", "python.exe")
    app_dir = os.path.join(root, "app")
    main_py = os.path.join(app_dir, "main.py")
    for path, what in ((py, "内置 Python 运行时"),
                       (main_py, "程序主体")):
        if not os.path.exists(path):
            _fail("安装不完整：找不到%s。\n\n期望路径：\n%s\n\n"
                  "请重新运行安装程序修复。" % (what, path))
    CREATE_NO_WINDOW = 0x08000000
    try:
        subprocess.Popen([py, main_py] + sys.argv[1:], cwd=app_dir,
                         close_fds=True, creationflags=CREATE_NO_WINDOW)
    except OSError as e:
        _fail("启动失败：%s\n\n路径：%s" % (e, py))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
