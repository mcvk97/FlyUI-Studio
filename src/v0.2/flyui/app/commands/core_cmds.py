"""用例编排：命令实现（应用层）。

纪律：
- 只通过 ctx 触碰外部世界（case / events / tasks / clock）
- 每个 mutation 命令末尾调 ctx.bump_revision()
- 不直接读写文件（走 infra 注入的 repo）
- 授权只在分发器判定，这里只声明 feature（FR-LIC-02）
"""

from __future__ import annotations

import os
import shutil
import time

from app.registry import Param, command
from core.errors import CommandError
from core.geometry.interference import check_all as check_interference_all
from core.geometry.massprop import mass_properties
from core.model.case import (APP_VERSION, CAPACITY, MATERIALS, ROLE_LABELS, TEMPLATES,
                             Case, param_table)

GEOM_ROLES = ("fuselage", "main_wing", "htail", "vtail", "pod")

# 算例目录结构（FR-PRJ-02）：缺目录时自动补建，避免下游产物无处可放
CASE_SUBDIRS = ("CAD", "Check", "Report", "log")

# ---------------------------------------------------------------- case.*

@command("case.new", summary="新建算例",
         params={
             "name": Param(str, required=False, default="未命名算例", desc="算例名称"),
             "template": Param(str, required=False, default="ga",
                               choices=["blank", "ga"], desc="模板"),
             "path": Param(str, required=False, default=None, desc="保存目录，留空则不落盘"),
         },
         returns={"id": str, "revision": int, "name": str, "path": str})
def cmd_case_new(ctx, name, template, path):
    case = TEMPLATES[template][1]()
    case.name = name or "未命名算例"
    case.created_at = ctx.clock.now_iso() if ctx.clock else ""
    case.updated_at = case.created_at
    ctx.case = case
    _undo(ctx).clear()               # 换算例后旧撤销栈无意义，留着会撤销到另一个算例
    ctx.bump_revision()
    if path:
        _save(ctx, os.path.abspath(path))
    ctx.emit("case.opened", case.summary())
    ctx.log("info", f"新建算例：{case.name}（模板：{TEMPLATES[template][0]}）")
    return {"id": case.id, "revision": case.revision, "name": case.name,
            "path": case.source_path}


def _repo(ctx):
    repo = (ctx.config or {}).get("repo")
    if repo is None:
        raise CommandError("文件服务未装配", code="E_INTERNAL",
                           fix="这是装配问题，请重启软件")
    return repo


def _undo(ctx):
    stack = (ctx.config or {}).get("undo")
    if stack is None:
        raise CommandError("撤销栈未装配", code="E_INTERNAL",
                           fix="这是装配问题，请重启软件")
    return stack


def _ensure_dirs(path):
    for sub in CASE_SUBDIRS:
        os.makedirs(os.path.join(path, sub), exist_ok=True)


def _save(ctx, path):
    repo = _repo(ctx)
    target = os.path.abspath(path)
    if not target.lower().endswith(".json"):
        _ensure_dirs(target)
    repo.save(ctx.case, path)
    ctx.case.saved_revision = ctx.case.revision
    ctx.case.source_path = path


@command("case.open", summary="打开算例",
         params={"path": Param(str, required=True, desc="case.json 路径或算例目录")},
         returns={"id": str, "revision": int, "components": int, "recovered": bool})
def cmd_case_open(ctx, path):
    repo = _repo(ctx)
    recovered = False
    try:
        case = repo.load(path)
    except CommandError as e:
        if e.code != "E_IO":
            raise
        case = repo.recover(path)
        recovered = True
        ctx.log("warn", "case.json 读取失败，已从备份恢复")
    ctx.case = case
    _undo(ctx).clear()
    ctx.emit("case.opened", case.summary())
    return {"id": case.id, "revision": case.revision,
            "components": len(case.components), "recovered": recovered}


@command("case.save", summary="保存算例",
         params={"path": Param(str, required=False, default=None, desc="另存目录")},
         returns={"path": str, "revision": int})
def cmd_case_save(ctx, path):
    _ensure_ctx(ctx)
    target = path or ctx.case.source_path
    if not target:
        raise CommandError("尚未指定保存位置", code="E_PARAM_MISSING",
                           fix="使用“另存为”选择一个目录")
    _save(ctx, os.path.abspath(target))
    ctx.log("info", f"已保存：{ctx.case.source_path}")
    return {"path": ctx.case.source_path, "revision": ctx.case.revision}


@command("case.saveAs", summary="另存为（复制算例目录）",
         params={"path": Param(str, required=True, desc="目标目录")},
         returns={"path": str, "revision": int, "copied": int})
def cmd_case_save_as(ctx, path):
    """另存为：新建目录 + 复制已有产物 + 写入当前算例。

    为什么连 CAD/Check/Report 一起复制：用户另存为通常是想留一个基线，
    下游产物（网格、校验、报告）如果留在旧目录，新算例一开就是"报告缺失"。
    """
    _ensure_ctx(ctx)
    target = os.path.abspath(path)
    src = ctx.case.source_path
    if src and os.path.abspath(src) == target:
        raise CommandError("目标目录与当前算例目录相同", code="E_PARAM_RANGE",
                           detail={"path": target}, fix="选择另一个目录")
    if src and target.startswith(os.path.abspath(src) + os.sep):
        raise CommandError("不能把算例另存到它自己的子目录", code="E_PARAM_RANGE",
                           detail={"path": target}, fix="选择算例目录之外的路径")
    os.makedirs(target, exist_ok=True)
    _ensure_dirs(target)
    copied = 0
    if src and os.path.isdir(src):
        for sub in CASE_SUBDIRS:
            s = os.path.join(src, sub)
            if not os.path.isdir(s):
                continue
            for name in os.listdir(s):
                sp = os.path.join(s, name)
                if os.path.isfile(sp):
                    shutil.copy2(sp, os.path.join(target, sub, name))
                    copied += 1
    _save(ctx, target)
    ctx.log("info", f"另存为：{target}（复制 {copied} 个产物）")
    return {"path": target, "revision": ctx.case.revision, "copied": copied}


@command("case.recover", summary="从备份恢复算例",
         params={"path": Param(str, required=True, desc="算例目录")},
         returns={"id": str, "revision": int})
def cmd_case_recover(ctx, path):
    case = _repo(ctx).recover(path)
    ctx.case = case
    _undo(ctx).clear()
    ctx.emit("case.opened", case.summary())
    return {"id": case.id, "revision": case.revision}


@command("case.info", summary="算例摘要",
         returns={"id": str, "name": str, "revision": int, "components": int})
def cmd_case_info(ctx):
    _ensure_ctx(ctx)
    return ctx.case.summary()


# ---------------------------------------------------------------- model.*

@command("model.modules", summary="可用部件原型与参数表",
         returns={"roles": list})
def cmd_model_modules(ctx):
    _ensure_ctx(ctx)
    roles = []
    for role, label in ROLE_LABELS.items():
        roles.append({
            "role": role,
            "label": label,
            "capacity": CAPACITY.get(role, 99),
            "params": param_table(role),
            "count": ctx.case.count_role(role),
        })
    return {"roles": roles}


@command("model.state", summary="整机状态（部件树、参数与质量属性）",
         returns={"components": list, "revision": int})
def cmd_model_state(ctx):
    _ensure_ctx(ctx)
    comps = []
    for c in ctx.case.components:
        comps.append({
            "id": c.id, "role": c.role, "module": c.module, "name": c.name,
            "label": ROLE_LABELS.get(c.role, c.role),
            "parent": c.parent, "visible": c.visible,
            "params": dict(c.params), "params_cn": param_table(c.role),
            "mass": ctx.case.mass_view(c),
        })
    return {"components": comps, "revision": ctx.case.revision,
            "connections": [dict(x) for x in ctx.case.connections]}


@command("model.add", summary="添加部件",
         params={
             "role": Param(str, required=True,
                           choices=["fuselage", "main_wing", "htail", "vtail", "pod"],
                           desc="部件类型"),
             "parent": Param(str, required=False, default=None, desc="父部件 id"),
             "name": Param(str, required=False, default=None, desc="部件名称"),
         },
         returns={"id": str, "revision": int},
         errors=["E_PARAM_RANGE", "E_STATE_CONFLICT", "E_NOT_FOUND"],
         feature="model_edit", mutates=True)
def cmd_model_add(ctx, role, parent, name):
    _ensure_ctx(ctx)
    case = ctx.case
    if parent:
        case.get(parent)                       # 父件不存在 → E_NOT_FOUND
    comp = case.add_component(role, parent=parent, name=name)
    ctx.bump_revision()
    ctx.emit("model.changed", {"reason": "add", "revision": ctx.revision,
                               "component": comp.to_dict()})
    ctx.log("info", f"添加部件：{comp.name}")
    return {"id": comp.id, "revision": ctx.revision}


@command("model.duplicate", summary="复制部件",
         params={"id": Param(str, required=True, desc="被复制的部件 id")},
         returns={"id": str, "revision": int},
         errors=["E_NOT_FOUND", "E_PARAM_RANGE", "E_STATE_CONFLICT"],
         feature="model_edit", mutates=True)
def cmd_model_duplicate(ctx, id):
    """FR-MDL-22：复制出来的部件参数独立，改副本不影响原件。"""
    _ensure_ctx(ctx)
    comp = ctx.case.duplicate(id)
    ctx.bump_revision()
    ctx.emit("model.changed", {"reason": "duplicate", "revision": ctx.revision,
                               "component": comp.to_dict()})
    ctx.log("info", f"复制部件：{comp.name}")
    return {"id": comp.id, "revision": ctx.revision}


@command("model.remove", summary="删除部件",
         params={"id": Param(str, required=True, desc="部件 id")},
         returns={"revision": int},
         errors=["E_NOT_FOUND", "E_STATE_CONFLICT"],
         feature="model_edit", mutates=True)
def cmd_model_remove(ctx, id):
    _ensure_ctx(ctx)
    comp = ctx.case.remove_component(id)
    ctx.bump_revision()
    ctx.emit("model.changed", {"reason": "remove", "revision": ctx.revision,
                               "component": comp.to_dict()})
    ctx.log("info", f"删除部件：{comp.name}")
    return {"revision": ctx.revision}


@command("model.setParam", summary="修改单个参数",
         params={
             "id": Param(str, required=True, desc="部件 id"),
             "key": Param(str, required=True, desc="参数内部名"),
             "value": Param(None, required=True, desc="数值或选项文本"),
         },
         returns={"id": str, "key": str, "old": float, "new": float,
                  "linked": list, "revision": int},
         errors=["E_NOT_FOUND", "E_PARAM_RANGE", "E_PARAM_TYPE", "E_PARAM_UNKNOWN"],
         feature="model_edit", mutates=True)
def cmd_model_set_param(ctx, id, key, value):
    _ensure_ctx(ctx)
    r = ctx.case.set_param(id, key, value)
    ctx.bump_revision()
    r["revision"] = ctx.revision
    ctx.emit("model.changed", {"reason": "param", "revision": ctx.revision,
                               "id": id, "key": key, "value": r["new"],
                               "linked": r.get("linked", [])})
    for ch in r.get("linked", []):
        ctx.log("info",
                f"联动：{ch['name']} {ch['cn']} {ch['old']} → {ch['new']}"
                + ("（已收进范围上限）" if ch.get("clamped") else ""))
    return r


@command("model.setMass", summary="设置质量属性（材料/密度/单位面积质量）",
         params={
             "id": Param(str, required=True, desc="部件 id"),
             "material": Param(str, required=False, default=None, desc="材料名，空串表示用默认"),
             "density": Param(float, required=False, default=None, desc="密度 kg/m³"),
             "clear_density": Param(bool, required=False, default=False, desc="清除密度覆盖"),
             "mass_mode": Param(str, required=False, default=None,
                                choices=["volume", "areal"], desc="质量口径"),
             "areal_mass": Param(float, required=False, default=None, desc="单位面积质量 kg/m²"),
             "clear_areal": Param(bool, required=False, default=False, desc="清除面积质量覆盖"),
         },
         returns={"id": str, "mass": dict, "revision": int},
         feature="model_edit", mutates=True)
def cmd_model_set_mass(ctx, id, material, density, clear_density, mass_mode,
                       areal_mass, clear_areal):
    _ensure_ctx(ctx)
    view = ctx.case.set_mass(id, material=material, density=density,
                             mass_mode=mass_mode, areal_mass=areal_mass,
                             clear_density=clear_density, clear_areal=clear_areal)
    ctx.bump_revision()
    ctx.emit("model.changed", {"reason": "mass", "revision": ctx.revision, "id": id})
    ctx.log("info", f"质量属性：{view['name']} 材料 {view['material_label']}"
                    f" · 密度 {view['density_effective']:.0f} kg/m³"
                    + ("（默认值）" if view["defaulted"] else ""))
    return {"id": id, "mass": view, "revision": ctx.revision}


@command("model.rename", summary="重命名部件",
         params={"id": Param(str, required=True, desc="部件 id"),
                 "name": Param(str, required=True, desc="新名称")},
         returns={"id": str, "name": str, "revision": int},
         feature="model_edit", mutates=True)
def cmd_model_rename(ctx, id, name):
    _ensure_ctx(ctx)
    comp = ctx.case.rename(id, name)
    ctx.bump_revision()
    ctx.emit("model.changed", {"reason": "rename", "revision": ctx.revision})
    return {"id": comp.id, "name": comp.name, "revision": ctx.revision}


@command("model.setVisible", summary="显示/隐藏部件",
         params={"id": Param(str, required=True, desc="部件 id"),
                 "visible": Param(bool, required=True, desc="是否可见")},
         returns={"id": str, "visible": bool, "revision": int},
         feature="model_edit", mutates=True)
def cmd_model_set_visible(ctx, id, visible):
    _ensure_ctx(ctx)
    comp = ctx.case.set_visible(id, visible)
    ctx.bump_revision()
    ctx.emit("model.changed", {"reason": "visible", "revision": ctx.revision,
                               "id": id, "visible": comp.visible})
    return {"id": comp.id, "visible": comp.visible, "revision": ctx.revision}


# ---------------------------------------------------------------- 结构连接（FR-CHK-C3）

@command("model.connections", summary="连接关系清单", returns={"connections": list})
def cmd_model_connections(ctx):
    _ensure_ctx(ctx)
    return {"connections": [dict(c) for c in ctx.case.connections]}


@command("model.addConnection", summary="声明结构连接",
         params={"a": Param(str, required=True, desc="部件 A"),
                 "b": Param(str, required=True, desc="部件 B")},
         returns={"connection": dict, "revision": int},
         errors=["E_NOT_FOUND", "E_STATE_CONFLICT"],
         feature="model_edit", mutates=True)
def cmd_model_add_connection(ctx, a, b):
    _ensure_ctx(ctx)
    rec = ctx.case.add_connection(a, b)
    ctx.bump_revision()
    ctx.log("info", f"声明结构连接：{rec['a_name']} — {rec['b_name']}")
    return {"connection": rec, "revision": ctx.revision}


@command("model.removeConnection", summary="取消结构连接",
         params={"a": Param(str, required=True, desc="部件 A"),
                 "b": Param(str, required=True, desc="部件 B")},
         returns={"removed": bool, "revision": int},
         errors=["E_NOT_FOUND"],
         feature="model_edit", mutates=True)
def cmd_model_remove_connection(ctx, a, b):
    _ensure_ctx(ctx)
    r = ctx.case.remove_connection(a, b)
    ctx.bump_revision()
    return {"removed": r["removed"], "revision": ctx.revision}


# ---------------------------------------------------------------- model.build（异步）

def _build_worker(ctx, progress):
    _ensure_ctx(ctx)
    """异步执行的几何构建。注意：在任务线程里跑，不得触碰 UI。"""
    t0 = time.time()
    progress(5, "读取参数")
    backend = (ctx.config or {}).get("geometry_backend")
    if backend is not None:
        progress(30, "生成网格（%s）" % backend.name)
        meshes, stats = backend.build(ctx.case)
    else:
        from core.geometry.build import build_case
        progress(30, "生成网格")
        meshes, stats = build_case(ctx.case)

    progress(70, "质量属性")
    comps = [c for c in ctx.case.components if c.role in GEOM_ROLES]
    pairs = list(zip(comps, meshes))
    # 内核（OpenVSP）在建模时就把 MassProp 算完了；只有解析预览后端没有这个能力。
    mass = (stats or {}).get("mass")
    if not mass:
        try:
            mass = mass_properties(ctx.case, pairs)
        except Exception as e:                   # 质量属性算不出来不能拖垮重建
            mass = {"error": f"{type(e).__name__}: {e}", "components": [],
                    "total_mass_kg": 0.0, "cg": [0, 0, 0]}
    progress(85, "穿模粗判")
    bboxes = {c.id: m.bbox() for c, m in pairs}
    interference = check_interference_all(ctx.case, bboxes)

    progress(90, "汇总几何")
    base_rev = getattr(ctx, "base_revision", ctx.case.revision)
    stale = base_rev != ctx.case.revision
    backend_name = getattr(backend, "name", "analytic-preview")
    warnings = []
    # 内核侧已映射 NACA 四位（弯度/弯度位置/相对厚度），其它翼型名称走默认翼型
    if backend_name.startswith("openvsp"):
        import re
        pat = re.compile(r"^NACA\s*\d{4}$")
        odd = [c.name for c in ctx.case.components
               if str(c.params.get("airfoil") or "").strip()
               and not pat.match(str(c.params.get("airfoil")).strip().upper())]
        if odd:
            warnings.append("非 NACA 四位翼型（%s）按默认翼型生成" % "、".join(odd))
    result = {
        "revision": ctx.case.revision,
        "input_revision": base_rev,
        "verification": "stale" if stale else "unverified",
        "origin": stats.get("origin", "software_computed"),
        "backend": backend_name,
        "stats": stats,
        "mass": mass,
        "interference": interference,
        "warnings": warnings,
        "elapsed_ms": round((time.time() - t0) * 1000, 2),
        "components": [
            {"id": c.id, "name": c.name, "role": c.role,
             "triangles": m.tri_count, "bbox": [round(v, 4) for v in m.bbox()]}
            for c, m in pairs
        ],
        "mesh_path": None,
    }
    # 轻量校验（需求书 §4.5：重建后自动跑基础几何量 + 规则库，不含表面采样）。
    # 单独 try：校验算不出来不该让这次重建白跑——几何已经建好了，
    # 用户至少还能看模型，界面上把校验失败如实标出来即可。
    progress(92, "规则校验")
    try:
        from core.check import run_check
        from infra.rules_repo import load_library, load_overrides
        lib = (ctx.config or {}).get("rules") or load_library()
        result["check"] = run_check(
            ctx.case, pairs, level="light", rules=lib.get("rules"),
            overrides=load_overrides(ctx.case.source_path),
            geometry_stats=stats, mass=mass,
            now_iso=ctx.clock.now_iso() if ctx.clock else "",
            backend=backend_name, interference=interference)
    except Exception as e:                       # noqa: BLE001
        result["check"] = {"error": f"{type(e).__name__}: {e}"}
        ctx.log("warn", f"轻量校验未完成：{type(e).__name__}: {e}")
    # 网格落盘（供视图加载）
    io = (ctx.config or {}).get("mesh_io")
    if io is not None:
        path = io.write_obj(meshes, ctx.case.revision)
        result["mesh_path"] = path
    progress(100, "完成")
    return result


@command("model.build", summary="重建几何（异步）", async_=True,
         returns={"task_id": str, "state": str})
def cmd_model_build(ctx):
    raise RuntimeError("异步命令由分发器处理，不会直接进入 handler")


# ---------------------------------------------------------------- edit.*

@command("edit.undo", summary="撤销", returns={"revision": int, "label": str},
         errors=["E_STATE_CONFLICT"])
def cmd_edit_undo(ctx):
    _ensure_ctx(ctx)
    stack = _undo(ctx)
    if not stack.can_undo():
        raise CommandError("没有可撤销的操作", code="E_STATE_CONFLICT",
                           fix="先做一次参数修改或部件增删")
    snap, label = stack.undo(ctx.case.to_dict())
    _restore(ctx, snap, label)
    return {"revision": ctx.revision, "label": label}


@command("edit.redo", summary="重做", returns={"revision": int, "label": str},
         errors=["E_STATE_CONFLICT"])
def cmd_edit_redo(ctx):
    _ensure_ctx(ctx)
    stack = _undo(ctx)
    if not stack.can_redo():
        raise CommandError("没有可重做的操作", code="E_STATE_CONFLICT",
                           fix="撤销后可重做")
    snap, label = stack.redo(ctx.case.to_dict())
    _restore(ctx, snap, label)
    return {"revision": ctx.revision, "label": label}


@command("edit.state", summary="撤销/重做状态", returns={"undo": str, "redo": str})
def cmd_edit_state(ctx):
    stack = (ctx.config or {}).get("undo")
    if stack is None:
        return {"undo": None, "redo": None, "undo_depth": 0, "redo_depth": 0}
    return stack.labels()


def _restore(ctx, snapshot, label):
    """把快照装回 ctx。

    revision 取"当前 + 1"而不是快照里的旧值：revision 是单调的版本号，
    倒退会让"已保存/未保存"的判定和异步结果的新旧比较全部失效。
    撤销本身也是一次修改。
    """
    old = ctx.case
    case = Case.from_dict(snapshot)
    case.source_path = old.source_path
    case.saved_revision = old.saved_revision
    case.revision = old.revision
    ctx.case = case
    ctx.bump_revision()
    ctx.emit("case.opened", case.summary())
    ctx.emit("model.changed", {"reason": "restore", "revision": ctx.revision})
    ctx.log("info", f"已恢复：{label}")


# ---------------------------------------------------------------- task.*

@command("task.status", summary="任务状态",
         params={"task_id": Param(str, required=True, desc="任务 id")},
         returns={"task_id": str, "state": str, "percent": int})
def cmd_task_status(ctx, task_id):
    return ctx.tasks.get(task_id).to_dict()


@command("task.cancel", summary="取消任务",
         params={"task_id": Param(str, required=True, desc="任务 id")},
         returns={"task_id": str, "state": str})
def cmd_task_cancel(ctx, task_id):
    t = ctx.tasks.cancel(task_id)
    return {"task_id": t.id, "state": t.state}


@command("task.list", summary="任务列表", returns={"tasks": list})
def cmd_task_list(ctx):
    return {"tasks": ctx.tasks.list()}


# ---------------------------------------------------------------- app.*

@command("app.ping", summary="连通性检查", returns={"pong": bool, "time": float})
def cmd_app_ping(ctx):
    return {"pong": True, "time": time.time()}


@command("app.commands", summary="命令清单与 schema", returns={"commands": list})
def cmd_app_commands(ctx):
    from app.registry import REGISTRY
    return {"commands": REGISTRY.schema()}


@command("app.env", summary="运行环境与版本",
         returns={"version": str, "backend": str, "python": str})
def cmd_app_env(ctx):
    import platform
    return {
        "version": ctx.case.app_version if ctx.case else APP_VERSION,
        "backend": ((ctx.config or {}).get("backend_name") or "analytic-preview"),
        "python": platform.python_version(),
        "platform": platform.platform(),
    }


@command("app.license", summary="授权状态与判定台账",
         returns={"status": str, "features": list, "ledger": list})
def cmd_app_license(ctx):
    lic = (ctx.config or {}).get("license")
    if lic is None:
        return {"status": "missing", "unrestricted": True, "features": [],
                "note": "未装配许可端口", "ledger": []}
    st = lic.state()
    dispatcher = (ctx.config or {}).get("dispatcher")
    ledger = list(getattr(dispatcher, "license_ledger", [])) if dispatcher else []
    return {"status": st.status, "unrestricted": st.unrestricted,
            "features": sorted(st.features), "expires": st.expires,
            "source": st.source, "note": st.note, "ledger": ledger}


@command("app.materials", summary="内置材料库", returns={"materials": list})
def cmd_app_materials(ctx):
    return {"materials": [
        {"name": k, "density": v["rho"], "areal": v["areal"], "note": v["note"]}
        for k, v in MATERIALS.items()]}


@command("app.log", summary="最近日志", returns={"lines": list})
def cmd_app_log(ctx):
    return {"lines": (ctx.config or {}).get("log_lines", [])[-200:]}


def _ensure_ctx(ctx):
    """需要已打开算例的命令统一入口。

    没有这一层时，"还没新建算例就点了按钮"会在领域层深处炸成
    AttributeError: 'NoneType' object has no attribute ...，
    界面上只剩一句"内部错误"，用户不知道自己该做什么。
    这里提前拦下，换成一句照着做就行的话。
    """
    if ctx.case is None:
        raise CommandError("尚未打开算例", code="E_STATE_CONFLICT",
                           detail={"command": getattr(ctx, "command", None)},
                           fix="先「新建算例」或「打开算例」")
    return ctx.case
