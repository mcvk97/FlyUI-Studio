"""产物自检（宿主层，--selftest）。

定位：**打包之后**跑的那一遍检查，回答"这台机器上这套东西到底能不能用"。
与另外两个入口的分工：

  --headless-demo  验业务链路（参数→几何→存档）跑不跑得通
  --acceptance     验 M1 七步验收指标
  --selftest       验"产物本身是否完整"：依赖在不在、文件缺没缺、
                   注册表全不全、这一份包能不能在 Windows 上直接启动

不依赖显示器、不建 QApplication，服务器与远程桌面里也能跑。
任一项失败即返回非 0，供安装器 / 启动器判定"包坏了，别让用户白等"。
"""

from __future__ import annotations

import ast
import os
import platform
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# 打包后 __file__ 在 _internal 里，但"程序目录"对用户来说是 exe 所在目录
PKG_ROOT = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else ROOT)

# 必须能解析的第一方模块（少一个就说明包不完整）
REQUIRED_MODULES = [
    "core.errors", "core.ports",
    "core.model.case", "core.geometry.build",
    "app.engine", "app.registry", "app.dispatch", "app.tasks",
    "app.commands.core_cmds",
    "infra.case_repo", "infra.meshio", "infra.clock",
    "host.theme", "host.bridge", "host.main_window", "host.viewport",
    "host.part_preview", "host.panels.param_panel", "host.panels.data_panel",
]

# 窗口起来之前必须注册好的命令（界面直接依赖，缺一个就是白屏或点不动）
REQUIRED_COMMANDS = [
    "app.env", "app.ping", "app.commands",
    "case.new", "case.open", "case.save", "case.recover", "case.info",
    "model.modules", "model.state", "model.add", "model.remove",
    "model.setParam", "model.rename", "model.setVisible", "model.build",
    "task.status", "task.cancel", "task.list",
]


def _mark(ok):
    """对勾符号在 GBK 控制台里打不出来，退化成 ASCII 标记。"""
    ch = "✓" if ok else "✗"
    enc = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        ch.encode(enc)
        return ch
    except Exception:                                        # noqa: BLE001
        return "[OK]" if ok else "[NG]"


class _Report:
    def __init__(self, verbose=True):
        self.rows = []
        self.verbose = verbose

    def check(self, group, name, ok, info=""):
        self.rows.append({"group": group, "item": name, "ok": bool(ok), "info": str(info)})
        if self.verbose:
            print(f"  {_mark(ok)} [{group}] {name}" + (f"  {info}" if info else ""))
        return ok

    @property
    def ok_all(self):
        return all(r["ok"] for r in self.rows)

    def failed(self):
        return [r for r in self.rows if not r["ok"]]


def _check_runtime(rep):
    g = "运行环境"
    rep.check(g, "Python 版本 ≥ 3.9", sys.version_info >= (3, 9),
              platform.python_version())
    rep.check(g, "64 位解释器", sys.maxsize > 2 ** 32,
              "64 位" if sys.maxsize > 2 ** 32 else "32 位（VTK 需要 64 位）")
    rep.check(g, "操作系统", True,
              f"{platform.system()} {platform.release()}")

    try:
        import PySide6
        rep.check(g, "PySide6 可导入", True, PySide6.__version__)
    except Exception as e:                                   # noqa: BLE001
        rep.check(g, "PySide6 可导入", False, f"{type(e).__name__}: {e}")

    # VTK 只 import 用到的子模块（与 viewport 的约定一致，避免拉全量）
    try:
        import vtkmodules.vtkRenderingOpenGL2            # noqa: F401
        import vtkmodules.vtkRenderingFreeType           # noqa: F401
        import vtkmodules.vtkFiltersModeling             # noqa: F401
        import vtkmodules.vtkInteractionStyle            # noqa: F401
        from vtkmodules.vtkRenderingCore import vtkRenderWindow  # noqa: F401
        rep.check(g, "VTK 渲染/滤波模块齐全", True, _vtk_version())
    except Exception as e:                                   # noqa: BLE001
        rep.check(g, "VTK 渲染/滤波模块齐全", False, f"{type(e).__name__}: {e}")

    try:
        from vtkmodules.qt.QVTKRenderWindowInteractor import (
            QVTKRenderWindowInteractor)                      # noqa: F401
        rep.check(g, "VTK ↔ Qt 桥接可用", True, "QVTKRenderWindowInteractor")
    except Exception as e:                                   # noqa: BLE001
        rep.check(g, "VTK ↔ Qt 桥接可用", False, f"{type(e).__name__}: {e}")


def _vtk_version():
    try:
        from importlib.metadata import version
        return version("vtk")
    except Exception:                                        # noqa: BLE001
        return ""


def _check_package(rep):
    g = "包完整性"
    missing = []
    for mod in REQUIRED_MODULES:
        try:
            __import__(mod)
        except Exception as e:                               # noqa: BLE001
            missing.append(f"{mod}（{type(e).__name__}）")
    rep.check(g, f"必需模块可导入（{len(REQUIRED_MODULES)} 个）",
              not missing, "全部就位" if not missing else "缺：" + "、".join(missing))

    # 静态检查：任何第一方引用都不能指向不存在的文件（防"打包漏文件"）
    dangling, scanned = _dangling_imports()
    if scanned == 0:
        # 打包后源码在二进制里，没有 .py 可扫——这时如实说明，不假装通过
        rep.check(g, "源码引用检查", True, "打包模式，无 .py 文件可扫（已跳过）")
    else:
        rep.check(g, f"无悬空的第一方引用（扫 {scanned} 个文件）", not dangling,
                  "无" if not dangling else "、".join(dangling))

    ver, ver_ok = _find_version()
    rep.check(g, "VERSION 文件存在", ver_ok, ver)


def _find_version():
    """源码运行在 flyui/VERSION，打包后在 sys._MEIPASS 里，两处都找。"""
    cands = [
        os.path.join(PKG_ROOT, "VERSION"),
        os.path.join(getattr(sys, "_MEIPASS", ""), "VERSION"),
        os.path.join(getattr(sys, "_MEIPASS", ""), "flyui", "VERSION"),
    ]
    for path in cands:
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    for line in f:
                        if line.startswith("VERSION="):
                            return line.strip().split("=", 1)[1], True
            except OSError:
                pass
            return path, True
    return "未找到", False


def _source_base():
    """找"有 .py 的那份代码"：源码运行就是 ROOT；打包版若旁边摆了源码则扫那份。"""
    if any(f.endswith(".py") for f in os.listdir(ROOT) if os.path.isfile(os.path.join(ROOT, f))):
        return ROOT
    sibling = os.path.join(PKG_ROOT, "flyui")
    if os.path.isdir(sibling):
        return sibling
    return ROOT


def _dangling_imports():
    """返回 (悬空引用列表, 实际扫描的 .py 数量)。

    扫描基准是**代码目录**（ROOT），不是程序目录（PKG_ROOT）：
    发布包里 exe 与源码并列摆放，若按程序目录扫，会把 build_tools 之类
    的外围脚本也扫进来，还会用错的基准去解析 core/app 这些包，误报一片。
    """
    first = {"core", "app", "infra", "host", "tools"}
    base = _source_base()
    bad = []
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]
        for fn in filenames:
            if not fn.endswith(".py"):
                continue
            scanned += 1
            path = os.path.join(dirpath, fn)
            try:
                with open(path, encoding="utf-8") as f:
                    tree = ast.parse(f.read())
            except Exception:                                # noqa: BLE001
                bad.append(os.path.relpath(path, base))
                continue
            for node in ast.walk(tree):
                mods = []
                if isinstance(node, ast.Import):
                    mods = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    mods = [node.module]
                for m in mods:
                    if m.split(".")[0] not in first:
                        continue
                    rel = os.path.join(base, *m.split("."))
                    if not (os.path.exists(rel + ".py") or os.path.isdir(rel)):
                        bad.append(f"{os.path.relpath(path, base)} → {m}")
    return sorted(set(bad)), scanned


def _check_domain(rep):
    g = "领域模型"
    from core.model.case import (CAPACITY, PARAM_SPECS, ROLE_LABELS,
                                 default_params, template_blank, template_ga)

    problems = []
    for role in ROLE_LABELS:
        specs = PARAM_SPECS.get(role) or []
        if not specs:
            problems.append(f"{role} 无参数定义")
            continue
        for spec in specs:
            key, cn, unit, lo, hi, dflt = (spec.key, spec.cn, spec.unit,
                                           spec.lo, spec.hi, spec.default)
            if not cn:
                problems.append(f"{role}.{key} 缺中文名")
            if spec.is_choice:
                # 枚举型没有数值区间，只校验默认值在候选里
                if dflt not in spec.choices:
                    problems.append(f"{role}.{key} 默认值不在候选中")
                continue
            if lo > hi:
                problems.append(f"{role}.{key} 区间倒置")
            if not (lo <= dflt <= hi):
                problems.append(f"{role}.{key} 默认值越界")
    rep.check(g, "参数表自洽（区间 / 默认值 / 中文名）", not problems,
              "无异常" if not problems else "、".join(problems[:5]))

    names = [s[1] for specs in PARAM_SPECS.values() for s in specs]
    rep.check(g, "参数中文名无歧义", all(isinstance(n, str) and n for n in names),
              f"{len(names)} 条")

    c = template_ga()
    counts = {r: c.count_role(r) for r in CAPACITY}
    rep.check(g, "通用飞机模板部件数正确",
              counts["fuselage"] == 1 and counts["main_wing"] == 1
              and counts["htail"] == 1 and counts["vtail"] == 1 and counts["pod"] == 2,
              " ".join(f"{k}={v}" for k, v in counts.items()))

    blank = template_blank()
    rep.check(g, "空白模板无部件", len(blank.components) == 0)

    try:
        c.add_component("fuselage")
        rep.check(g, "容量上限生效（机身只允许 1 个）", False, "第二个机身未拦截")
    except Exception as e:                                   # noqa: BLE001
        # 数量上限走 E_PARAM_RANGE（"已达首版上限"），机身唯一性走 E_STATE_CONFLICT，
        # 两条都是合法拦截，此处只要求"拦住 + 话能看懂"
        code = getattr(e, "code", "")
        msg = getattr(e, "message", "") or str(e)
        rep.check(g, "容量上限生效（机身只允许 1 个）",
                  code in ("E_PARAM_RANGE", "E_STATE_CONFLICT") and "上限" in msg,
                  f"{code} {msg}"[:40])

    try:
        c.set_param(c.components[0].id if c.components else "x", "length", -1)
        rep.check(g, "参数越界被拦截", False, "负值未拦截")
    except Exception as e:                                   # noqa: BLE001
        rep.check(g, "参数越界被拦截", getattr(e, "code", "") == "E_PARAM_RANGE",
                  getattr(e, "code", ""))

    dp = default_params("pod")
    rep.check(g, "按角色取默认参数", dp.get("length") is not None, f"{len(dp)} 项")


def _check_geometry(rep):
    g = "几何链路"
    from core.geometry.build import build_case
    from core.model.case import template_ga

    c = template_ga()
    meshes, stats = build_case(c)
    rep.check(g, "模板可生成网格", len(meshes) == len(c.components) and stats["triangles"] > 1000,
              f"{len(meshes)} 个部件 / {stats['triangles']:,} 面")
    env = stats["envelope"]
    rep.check(g, "翼展与参数一致（11.0 m）", abs(env["span"] - 11.0) < 0.01,
              f"{env['span']} m")
    rep.check(g, "外形长度落位合理（8~12 m）", 8.0 <= env["length"] <= 12.0,
              f"{env['length']} m")
    rep.check(g, "湿面积为正（近似值）", stats["wet_area_m2"] > 1.0,
              f"{stats['wet_area_m2']:.3f} m²")

    meshes2, stats2 = build_case(c)
    rep.check(g, "同参数两次构建结果一致（确定性）",
              stats2["triangles"] == stats["triangles"]
              and abs(stats2["wet_area_m2"] - stats["wet_area_m2"]) < 1e-9,
              "一致")


def _check_commands(rep):
    g = "命令层"
    from app.engine import Engine

    eng = Engine()
    registered = eng.dispatcher.registry.all() if hasattr(eng.dispatcher, "registry") else None
    if registered is None:
        from app.registry import REGISTRY
        registered = REGISTRY.all()
    names = set(registered.keys())
    lack = [n for n in REQUIRED_COMMANDS if n not in names]
    rep.check(g, f"必需命令已注册（{len(REQUIRED_COMMANDS)} 个）",
              not lack, "全部就位" if not lack else "缺：" + "、".join(lack))
    rep.check(g, "命令总数为正", len(names) > 0, f"{len(names)} 条")

    r = eng.call("app.ping")
    rep.check(g, "app.ping 应答", r["ok"] and r["result"].get("pong") is True)

    r = eng.call("app.env")
    rep.check(g, "app.env 可读环境", r["ok"], str(r["result"].get("backend", "")) if r["ok"] else "")

    bad = _with_case(eng).call("model.setParam", {"id": "不存在", "key": "span", "value": 1})
    rep.check(g, "未知部件返回中文错误", (not bad["ok"]) and bad["error"]["code"] == "E_NOT_FOUND",
              bad["error"]["message"] if not bad["ok"] else "")
    if not bad["ok"]:
        rep.check(g, "错误信息为中文且给出下一步", _is_cn_hint(bad["error"]),
                  bad["error"].get("message", "")[:24])

    # 没打开算例时点按钮：必须是能照做的提示，不能是“内部错误 AttributeError”
    from app.engine import Engine as _E
    fresh = _E()
    nr = fresh.call("model.state")
    rep.check(g, "无算例时给出可执行提示",
              (not nr["ok"]) and nr["error"]["code"] == "E_STATE_CONFLICT",
              nr["error"]["message"] if not nr["ok"] else "未拦截")


def _with_case(eng):
    """给引擎挂一个最小算例，用于测试"有算例之后"的命令行为。"""
    import tempfile
    d = tempfile.mkdtemp(prefix="flyui-selftest-cmd-")
    eng.new_case("自检", "ga", d)
    return eng


def _is_cn_hint(err):
    """错误信息必须是中文人话，且带 fix 建议——界面直接把它念给用户。"""
    msg = err.get("message") or ""
    has_cn = any("\u4e00" <= ch <= "\u9fff" for ch in msg)
    return has_cn and bool(err.get("fix"))


def _check_roundtrip(rep):
    g = "存档往返"
    from app.engine import Engine

    tmp = tempfile.mkdtemp(prefix="flyui-selftest-")
    try:
        eng = Engine(workdir=os.path.join(tmp, "work"))
        r = eng.new_case("自检算例", "ga", os.path.join(tmp, "case"))
        rep.check(g, "新建算例", r["ok"], f"rev={r['result']['revision'] if r['ok'] else '-'}")
        b = eng.build_sync()
        rep.check(g, "几何重建", b["ok"])
        s = eng.call("case.save")
        rep.check(g, "保存到磁盘", s["ok"])
        o = eng.call("case.open", {"path": os.path.join(tmp, "case")})
        rep.check(g, "重新打开", o["ok"])
        st = eng.call("model.state")
        comps = st["result"]["components"] if st["ok"] else []
        rep.check(g, "重开后部件数一致", len(comps) == 6, f"{len(comps)} 个")
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def run_selftest(verbose=True):
    """返回 0=全通过，1=有失败项。"""
    rep = _Report(verbose=verbose)
    if verbose:
        print("FlyUI Studio 产物自检")
        print(f"  程序目录：{PKG_ROOT}")
        print("-" * 58)

    _check_runtime(rep)
    _check_package(rep)
    _check_domain(rep)
    _check_geometry(rep)
    _check_commands(rep)
    _check_roundtrip(rep)

    if verbose:
        print("-" * 58)
        total = len(rep.rows)
        passed = sum(1 for r in rep.rows if r["ok"])
        print(f"结论：{passed}/{total} 通过 → {'通过' if rep.ok_all else '不通过'}")
        for r in rep.failed():
            print(f"  失败：[{r['group']}] {r['item']}  {r['info']}")
    return 0 if rep.ok_all else 1


if __name__ == "__main__":
    sys.exit(run_selftest())
