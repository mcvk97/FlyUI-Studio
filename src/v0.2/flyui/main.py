"""FlyUI Studio 入口。

角色分流（架构 §11）：
  （无参数）        GUI
  --selftest       产物自检（打包后必跑）
  --headless-demo  无界面跑一遍主链路并打印报告（CI / 验收用）
  --acceptance     跑 M1 七步验收（架构 §17）
  --no-3d          禁用 3D 视图（无显卡/远程桌面降级）

Windows 相关的三处加固（v0.1-windows）：
  1) 打包成无控制台程序后 sys.stdout/stderr 为 None，先接管到日志文件，
     否则第一条 print 就炸；
  2) 启动失败时不能"闪一下就没了"——写崩溃日志 + 弹窗告诉用户日志在哪；
  3) 运行期未捕获异常同样落盘，避免界面卡死后无从查起。
"""

from __future__ import annotations

import os
import sys
import traceback

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def log_dir():
    """日志目录：优先 %LOCALAPPDATA%，程序目录只读（Program Files）时也能写。"""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_STATE_HOME")
    if not base:
        base = os.path.join(os.path.expanduser("~"), ".local", "state")
    d = os.path.join(base, "FlyUI Studio", "logs")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        d = os.path.join(os.path.expanduser("~"), "FlyUI Studio-logs")
        os.makedirs(d, exist_ok=True)
    return d


def _adopt_streams():
    """无控制台运行时把 stdout/stderr 接到日志文件；有控制台时统一成 UTF-8。

    Windows 控制台默认 GBK，中文报告与对勾符号会直接抛 UnicodeEncodeError，
    自检还没跑完就先崩了。errors="replace" 兜底：再糟也只是显示成问号，
    不会让程序倒在打印这一行。
    """
    if sys.stdout is None or sys.stderr is None:
        path = os.path.join(log_dir(), "flyui.log")
        f = open(path, "a", encoding="utf-8", buffering=1)   # noqa: SIM115
        if sys.stdout is None:
            sys.stdout = f
        if sys.stderr is None:
            sys.stderr = f
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                    # noqa: BLE001
            pass


def _log_exception(exc_text, tag="应用异常"):
    """写崩溃日志。**必须带时间和版本**：用户报"闪退"时，光有堆栈没法定位
    是哪一次、哪个版本（2026-11-15 加）。"""
    path = os.path.join(log_dir(), "crash.log")
    import datetime
    try:
        from core.model.case import APP_VERSION
    except Exception:                                    # noqa: BLE001
        APP_VERSION = "?"
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n" + "=" * 70 + "\n")
            f.write("[%s] %s · FlyUI %s\n"
                    % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                       tag, APP_VERSION))
            f.write(exc_text)
    except OSError:
        return None
    return path


def _hide_console():
    """隐藏当前进程的控制台窗口（没有控制台时什么都不做）。

    pythonw.exe 不存在时启动脚本只能用 python.exe，它会带一个控制台窗口。
    用户不会用它，留在任务栏里既占位又容易被误关（关掉就等于杀掉程序）。
    """
    try:
        import ctypes
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)      # SW_HIDE
    except Exception:            # noqa: BLE001  非 Windows / 无控制台都不影响启动
        pass


def _report_fatal(exc_text, title="FlyUI Studio 启动失败"):
    """把致命错误讲清楚：黑窗口一闪而过是最糟的失败方式。"""
    path = _log_exception(exc_text)
    hint = f"\n\n日志已保存到：\n{path}" if path else ""
    print(exc_text)
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        app = QApplication.instance() or QApplication(sys.argv)
        box = QMessageBox()
        box.setIcon(QMessageBox.Critical)
        box.setWindowTitle(title)
        box.setText("程序没能正常启动。")
        box.setInformativeText(
            "最常见的原因是显卡驱动或 3D 组件不可用。\n"
            "可以先用「无 3D 模式」打开：双击 start_flyui_no3d.bat" + hint)
        box.setDetailedText(exc_text)
        box.exec()
        del app
    except Exception:                                        # noqa: BLE001
        pass


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    args = [a for a in argv[1:] if not a.startswith("-")]
    flags = {a for a in argv[1:] if a.startswith("-")}

    # 缺省走 OpenVSP 内核（唯一几何来源）；--backend analytic 才用解析预览兜底（CI 用）
    backend = None
    if "--backend" in argv:
        i = argv.index("--backend")
        if i + 1 < len(argv):
            backend = argv[i + 1]
            if backend in args:
                args.remove(backend)

    _adopt_streams()

    if "--headless-demo" in flags:
        from tools.headless_demo import run
        return run()

    if "--acceptance" in flags:
        from tools.accept import run_all
        return run_all()

    if "--selftest" in flags:
        from host.selftest import run_selftest
        return run_selftest()

    try:
        from core.errors import CommandError  # noqa: F401  提前暴露导入错误
        from app.engine import Engine  # noqa: F401
        from host.theme import init_app
        from host.main_window import MainWindow
        from PySide6.QtCore import QTimer

        app = init_app(argv)

        def _hook(exc_type, exc, tb):
            _log_exception("".join(traceback.format_exception(exc_type, exc, tb)))

        sys.excepthook = _hook

        engine = Engine(backend=backend)
        win = MainWindow(engine, enable_3d="--no-3d" not in flags)
        # 窗口最小化问题（2026-11-21 定论）：
        #   启动脚本用 `start /min` 跑控制台 → 子进程的 STARTUPINFO.wShowWindow
        #   是 SW_SHOWMINIMIZED；而 **Windows 会忽略进程第一次 ShowWindow 的参数**，
        #   强制按 STARTUPINFO 来。所以单独调用 showNormal() 是无效的——它成了
        #   "第一次"，照样被强制最小化（上一版就栽在这，用户反馈仍是最小化）。
        #   正确做法：先 show() 把这一次"被吞掉的调用"用掉，再 showNormal()
        #   才真正生效；随后 raise/activate 把窗口提到前台。
        win.show()
        win.showNormal()
        win.raise_()
        win.activateWindow()
        # 兜一道：个别外壳（远程桌面、任务栏"总是最小化"策略）会在显示后再压一次
        QTimer.singleShot(0, lambda: (win.showNormal(), win.raise_(),
                                      win.activateWindow()))
        # 控制台窗口收起来（2026-11-21）：启动脚本用 python.exe 跑，会带一个
        # 黑色控制台窗口。原来靠 `start /min` 把它塞进任务栏——用户看到的就是
        # "程序在任务栏里是黑框"。现在窗口已经正常显示了，直接把它隐藏：
        # 日志照旧写 %LOCALAPPDATA%\FlyUI Studio\logs，要现场看输出加 --console。
        if "--console" not in flags:
            _hide_console()
        if hasattr(win, "viewport"):
            win.viewport.start()
        if args:
            # 允许命令行直接打开算例：FlyUI-Studio.exe D:\我的设计\方案A
            target = args[0]
            if os.path.exists(target):
                res = engine.call("case.open", {"path": target})
                if res["ok"]:
                    win._refresh_all()
                    win._build()
        return app.exec()
    except SystemExit:
        raise
    except BaseException:                                    # noqa: BLE001
        _report_fatal(traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())
