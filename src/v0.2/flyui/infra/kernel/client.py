"""内核客户端与监管者（基础设施层）。

两件事：
    KernelClient    —— 管一个子进程：启动、发请求、读响应、超时、杀掉。
    KernelSupervisor—— 在外面包一层：崩了自动重启，把「重启了几次、为什么」记下来。

硬约束：
    内核是 CPython 3.9，宿主是 3.13。两边只能走管道字节流，
    所以这里所有 I/O 都按 UTF-8 手工编解码，不能依赖默认编码（Windows 上是 GBK）。

超时的实现：Windows 的管道不支持 select，所以读操作放在守护线程里，
主线程在队列上等。超时就把进程杀掉——一个卡住的内核比一个死掉的内核更麻烦。
"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time

from infra.kernel import protocol as P

DEFAULT_TIMEOUT = 30.0          # 单次调用上限；M0 实测一次建模 0.5 s，30 s 已很宽
BOOT_TIMEOUT = 40.0             # 冷启动：3.9 + OpenVSP 导入约 0.2~1.5 s，留足余量


def _note_kernel_event(text):
    """内核进程异常时往 crash.log 记一行。

    用户说的"闪退"有时候不是界面崩了、而是**内核进程死了**（OpenVSP 的
    C++ 层 segfault）。那种情况 Python 异常钩子抓不到，只能在这里落盘，
    否则事后完全无从查起（2026-11-15）。
    """
    import datetime
    import os
    base = os.environ.get("LOCALAPPDATA") or os.path.join(
        os.path.expanduser("~"), ".local", "state")
    d = os.path.join(base, "FlyUI Studio", "logs")
    try:
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "crash.log"), "a", encoding="utf-8") as f:
            f.write("\n" + "=" * 70 + "\n")
            f.write("[%s] 内核事件：%s\n"
                    % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                       text))
    except OSError:
        pass


class KernelError(Exception):
    def __init__(self, code, message, fix="", detail=None):
        self.code = code
        self.message = message
        self.fix = fix
        self.detail = detail or {}
        super().__init__(message)

    def to_dict(self):
        return {"code": self.code, "message": self.message,
                "fix": self.fix, "detail": self.detail, "retriable": True}


def resolve_python():
    """找出该用哪个解释器跑内核。

    优先级：
        1. 环境变量 FLYUI_KERNEL_PYTHON（现场排障用）
        2. 项目自带 runtime/python39（开发态）
        3. 打包目录里的 _internal/kernel_py
        4. 兜底：当前解释器（多半会失败，但错误信息会指出来）
    """
    env = os.environ.get("FLYUI_KERNEL_PYTHON")
    if env and os.path.isfile(env):
        return env

    here = os.path.dirname(os.path.abspath(__file__))
    roots = []
    # 开发态：.../src/v0.2/flyui/infra/kernel → 上溯到项目根
    p = here
    for _ in range(6):
        p = os.path.dirname(p)
        roots.append(p)
    for r in roots:
        for rel in (os.path.join("runtime", "python39", "python.exe"),
                    os.path.join("_internal", "kernel_py", "python.exe"),
                    os.path.join("kernel_py", "python.exe")):
            cand = os.path.join(r, rel)
            if os.path.isfile(cand):
                return cand
    return sys.executable


def resolve_worker():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py")


class KernelClient:
    """一个内核子进程的生命周期。线程安全：所有调用串行化在一把锁里。"""

    def __init__(self, python_exe=None, worker_path=None, timeout=DEFAULT_TIMEOUT,
                 log=None):
        self.python_exe = python_exe or resolve_python()
        self.worker_path = worker_path or resolve_worker()
        self.timeout = timeout
        self._log = log or (lambda *a, **k: None)
        self._proc = None
        self._q = None
        self._reader = None
        self._lock = threading.RLock()
        self._seq = 0
        self.boot_info = {}
        self.call_count = 0
        self.last_elapsed_ms = 0.0

    # ---------- 进程 ----------

    @property
    def alive(self):
        return self._proc is not None and self._proc.poll() is None

    def start(self):
        """启动并等握手。失败抛 KernelError（不抛裸异常，上层要能给出中文提示）。"""
        with self._lock:
            if self.alive:
                return True
            if not os.path.isfile(self.worker_path):
                raise KernelError(P.E_BACKEND_UNAVAILABLE,
                                  "找不到内核工作进程：%s" % self.worker_path,
                                  "安装包不完整，请重新安装")
            if not os.path.isfile(self.python_exe):
                raise KernelError(P.E_BACKEND_UNAVAILABLE,
                                  "找不到内核解释器：%s" % self.python_exe,
                                  "确认 OpenVSP 运行时已随包安装，或设置 FLYUI_KERNEL_PYTHON")

            env = dict(os.environ)
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUTF8"] = "1"
            flags = 0
            if os.name == "nt":
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

            try:
                self._proc = subprocess.Popen(
                    [self.python_exe, self.worker_path],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,   # 内核噪声在这里，不占用协议通道
                    env=env, bufsize=0, creationflags=flags)
            except OSError as e:
                raise KernelError(P.E_BACKEND_UNAVAILABLE,
                                  "内核进程启动失败：%s" % e,
                                  "检查解释器路径与权限")

            self._q = queue.Queue()
            self._reader = threading.Thread(target=self._read_loop, args=(self._q,),
                                            daemon=True, name="flyui-kernel-reader")
            self._reader.start()

            try:
                hello = self._q.get(timeout=BOOT_TIMEOUT)
            except queue.Empty:
                self.kill()
                raise KernelError(P.E_KERNEL_TIMEOUT,
                                  "内核启动超时（%.0f 秒）" % BOOT_TIMEOUT,
                                  "机器负载过高，或 OpenVSP 安装损坏")

            if hello is None or not hello.get("ok"):
                err = (hello or {}).get("error") or {}
                self.kill()
                raise KernelError(err.get("code", P.E_BACKEND_UNAVAILABLE),
                                  err.get("message", "内核启动失败"),
                                  err.get("fix", ""), err.get("detail"))

            self.boot_info = hello.get("result") or {}
            self._log("info", "内核已就绪：OpenVSP %s / Python %s" % (
                self.boot_info.get("version", "?"), self.boot_info.get("python", "?")))
            return True

    def _read_loop(self, q):
        proc = self._proc
        try:
            while True:
                line = proc.stdout.readline()
                if not line:
                    q.put(None)          # 进程关掉了输出
                    return
                obj = P.loads(line)
                if obj is None:
                    continue             # 非协议行（理论上不会出现在这条管道上）
                q.put(obj)
        except Exception:                # noqa: BLE001
            q.put(None)

    def kill(self):
        with self._lock:
            proc, self._proc = self._proc, None
            if proc is None:
                return
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:            # noqa: BLE001
                pass
            try:
                proc.wait(timeout=5)
            except Exception:            # noqa: BLE001
                pass

    def stop(self):
        """正常关闭：先礼后兵。"""
        with self._lock:
            if self.alive:
                try:
                    self._send({"v": P.PROTO_VERSION, "id": 0, "cmd": P.CMD_SHUTDOWN})
                    self._proc.wait(timeout=3)
                except Exception:        # noqa: BLE001
                    pass
            self.kill()

    # ---------- 调用 ----------

    def _send(self, msg):
        data = (P.dumps(msg))
        self._proc.stdin.write(data)
        self._proc.stdin.flush()

    def call(self, cmd, timeout=None, **payload):
        """发一条请求并等对应的响应。失败一律抛 KernelError。"""
        with self._lock:
            if not self.alive:
                raise KernelError(P.E_KERNEL_CRASH, "内核进程未运行", "正在尝试重启")

            self._seq += 1
            rid = self._seq
            req = P.request(rid, cmd, **payload)
            t0 = time.time()
            try:
                self._send(req)
            except (BrokenPipeError, OSError):
                self.kill()
                _note_kernel_event("发送请求时管道断开（cmd=%s）" % cmd)
                raise KernelError(P.E_KERNEL_CRASH, "内核进程已断开", "正在尝试重启")

            limit = timeout or self.timeout
            while True:
                remain = limit - (time.time() - t0)
                if remain <= 0:
                    self.kill()
                    raise KernelError(P.E_KERNEL_TIMEOUT,
                                      "内核响应超时（%.0f 秒）" % limit,
                                      "已强制重启内核，请重试本次操作")
                try:
                    resp = self._q.get(timeout=remain)
                except queue.Empty:
                    continue

                if resp is None:
                    self.kill()
                    _note_kernel_event("内核进程意外退出（cmd=%s）" % cmd)
                    raise KernelError(P.E_KERNEL_CRASH,
                                      "内核进程意外退出",
                                      "已自动重启内核，可从上次状态继续")

                if resp.get("id") != rid:
                    continue             # 迟到的响应（上一轮的），丢掉

                self.call_count += 1
                self.last_elapsed_ms = (time.time() - t0) * 1000.0
                if not resp.get("ok"):
                    err = resp.get("error") or {}
                    raise KernelError(err.get("code", P.E_KERNEL_GEOM),
                                      err.get("message", "内核返回失败"),
                                      err.get("fix", ""), err.get("detail"))
                return resp.get("result") or {}

    def ping(self):
        return self.call(P.CMD_PING, timeout=5)


class KernelSupervisor:
    """在 Client 外面加一层：崩了就重启，重启次数与原因留痕。

    上层（几何后端）只管调 build()，不需要写 if crash 分支。
    """

    def __init__(self, client=None, max_restarts=3, on_event=None):
        self.client = client or KernelClient()
        self.max_restarts = max_restarts
        self._on_event = on_event or (lambda *a, **k: None)
        self.restarts = 0
        self.last_error = None
        self._booted_once = False

    @property
    def alive(self):
        return self.client.alive

    def ensure(self):
        if self.client.alive:
            return
        if self.restarts >= self.max_restarts:
            raise KernelError(P.E_KERNEL_CRASH,
                              "内核重启次数已达上限（%d 次）" % self.max_restarts,
                              "请重启软件；若反复出现，导出诊断包联系技术支持")
        self._on_event("kernel.starting", {"attempt": self.restarts + 1})
        self.client.start()
        if self._booted_once:
            self.restarts += 1          # 首次启动不算重启，崩过之后才算
            self._on_event("kernel.restarted", {"count": self.restarts})
        self._booted_once = True

    def build(self, case_dict, densities=None, timeout=None, quality=None):
        """densities: {component_id: {role, density, areal}}，给了就顺带跑 MassProp。

        quality: 网格密度档位（draft/standard/fine）。它同时影响预览面数与
        CompGeom/MassProp 的离散精度（实测机身默认档体积偏小 2.6%），
        所以属于**分析参数**而不是纯显示参数，默认 standard = 不动 Tess。
        """
        last = None
        for attempt in range(2):        # 一次重试足够：崩溃通常由单次异常输入触发
            try:
                self.ensure()
                return self.client.call(P.CMD_BUILD, timeout=timeout,
                                        case=case_dict, densities=densities,
                                        quality=quality)
            except KernelError as e:
                last = e
                self.last_error = e
                if e.code in (P.E_KERNEL_CRASH, P.E_KERNEL_TIMEOUT) and attempt == 0:
                    self.restarts += 1
                    self._on_event("kernel.restarting", {"reason": e.message})
                    continue
                raise
        raise last

    def clearance(self, case_dict, pairs, timeout=None):
        """逐对最小间距。pairs 是 [(idA, idB)]，返回与 build 相同的重试策略。"""
        last = None
        for attempt in range(2):
            try:
                self.ensure()
                return self.client.call(P.CMD_CLEARANCE, timeout=timeout,
                                        case=case_dict, pairs=[list(p) for p in pairs])
            except KernelError as e:
                last = e
                self.last_error = e
                if e.code in (P.E_KERNEL_CRASH, P.E_KERNEL_TIMEOUT) and attempt == 0:
                    self.restarts += 1
                    self._on_event("kernel.restarting", {"reason": e.message})
                    continue
                raise
        raise last

    def mass_props(self, case_dict, densities, timeout=None):
        """MassProp 对照通道（ACC-01 数值侧）。重试策略与 build 一致。"""
        last = None
        for attempt in range(2):
            try:
                self.ensure()
                return self.client.call(P.CMD_MASSPROP, timeout=timeout,
                                        case=case_dict, densities=densities)
            except KernelError as e:
                last = e
                self.last_error = e
                if e.code in (P.E_KERNEL_CRASH, P.E_KERNEL_TIMEOUT) and attempt == 0:
                    self.restarts += 1
                    self._on_event("kernel.restarting", {"reason": e.message})
                    continue
                raise
        raise last

    def export_vsp(self, case_dict, path, densities=None, timeout=None):
        """整机 → .vsp3。重试策略与 build 一致（崩了重启再写一次）。"""
        last = None
        for attempt in range(2):
            try:
                self.ensure()
                return self.client.call(P.CMD_EXPORT, timeout=timeout,
                                        case=case_dict, path=path,
                                        densities=densities)
            except KernelError as e:
                last = e
                self.last_error = e
                if e.code in (P.E_KERNEL_CRASH, P.E_KERNEL_TIMEOUT) and attempt == 0:
                    self.restarts += 1
                    self._on_event("kernel.restarting", {"reason": e.message})
                    continue
                raise
        raise last

    def import_vsp(self, path, timeout=None):
        """读 .vsp3 → 中性几何描述。只读文件，不改算例。"""
        last = None
        for attempt in range(2):
            try:
                self.ensure()
                return self.client.call(P.CMD_IMPORT, timeout=timeout, path=path)
            except KernelError as e:
                last = e
                self.last_error = e
                if e.code in (P.E_KERNEL_CRASH, P.E_KERNEL_TIMEOUT) and attempt == 0:
                    self.restarts += 1
                    self._on_event("kernel.restarting", {"reason": e.message})
                    continue
                raise
        raise last

    def measure_vsp(self, path, keep=None, timeout=None):
        """读 .vsp3 → 逐件体积（原模型口径）。

        反解只能"按参数模型再建一遍"，要判断建得像不像，就得先拿到
        **原文件自己的**逐件体积作基准；这个量只能在内核里跑 CompGeom 得到。
        `keep` 只量列出的件（模板保留清单），其余先隐藏。
        """
        last = None
        for attempt in range(2):
            try:
                self.ensure()
                return self.client.call(P.CMD_MEASURE, timeout=timeout, path=path,
                                        keep=list(keep or []))
            except KernelError as e:
                last = e
                self.last_error = e
                if e.code in (P.E_KERNEL_CRASH, P.E_KERNEL_TIMEOUT) and attempt == 0:
                    self.restarts += 1
                    self._on_event("kernel.restarting", {"reason": e.message})
                    continue
                raise
        raise last

    def stop(self):
        self.client.stop()
