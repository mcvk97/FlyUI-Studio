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
from core.check import geometry_hash
from core.errors import CommandError
from core.geometry.interference import check_all as check_interference_all
from core.geometry.massprop import mass_properties
from core.model.case import (APP_VERSION, MATERIALS, ROLE_LABELS, TEMPLATES,
                             Case, param_table, safe_filename, user_params)
from infra.exporters import write_csv, write_stl
from infra.files import sha256_file

GEOM_ROLES = ("fuselage", "main_wing", "htail", "vtail", "pod",
              "nacelle", "propeller")

# 算例目录结构（FR-PRJ-02）：缺目录时自动补建，避免下游产物无处可放
CASE_SUBDIRS = ("CAD", "Check", "Report", "log")

# ---------------------------------------------------------------- case.*

@command("case.new", summary="新建算例",
         params={
             "name": Param(str, required=False, default="未命名算例", desc="算例名称"),
             "template": Param(str, required=False, default="ga",
                               choices=["blank", "ga"], desc="模板"),
             "path": Param(str, required=False, default=None, desc="算例目录，留空则不落盘"),
         },
         returns={"id": str, "revision": int, "name": str, "path": str,
                  "vsp3": dict})
def cmd_case_new(ctx, name, template, path):
    """新建算例（FR-PRJ-02）：一次生成完整成果包。

    成果包 = 根目录 `<算例名>.vsp3` + `case.json` + CAD/Check/Report/log。
    vsp3 先写、case.json 后写——后者要记录前者的文件名与哈希。
    """
    case = TEMPLATES[template][1]()
    case.name = name or "未命名算例"
    case.created_at = ctx.clock.now_iso() if ctx.clock else ""
    case.updated_at = case.created_at
    ctx.case = case
    _undo(ctx).clear()               # 换算例后旧撤销栈无意义，留着会撤销到另一个算例
    ctx.bump_revision()
    case.mark_baseline()             # 刚建出来 = 没改过
    vsp3 = {"written": False, "skipped": "not_saved"}
    if path:
        target = os.path.abspath(path)
        existed = os.path.isdir(target)
        try:
            _ensure_dirs(target)
            case.source_path = target
            case.core_vsp3 = safe_filename(case.name) + ".vsp3"
            vsp3 = _write_core_vsp3(ctx, case, force=True)
            # 后端在、但写文件失败 → 这才是真失败，回滚由下面统一处理
            if not vsp3.get("written") and not vsp3.get("error", "").startswith(
                    "当前几何后端不支持"):
                raise CommandError("核心 .vsp3 写入失败：%s" % vsp3.get("error"),
                                   code="E_IO", detail={"path": target},
                                   fix="检查 OpenVSP 环境与目录权限后重试")
            _save(ctx, target)
        except Exception:
            # 只删本次新建出来的目录；复用了已有目录时不能动用户的东西
            if not existed:
                shutil.rmtree(target, ignore_errors=True)
            raise
        if not vsp3.get("written"):
            ctx.log("warn", "新建算例未生成核心 .vsp3：%s" % vsp3.get("error"))
    ctx.emit("case.opened", case.summary())
    ctx.log("info", f"新建算例：{case.name}（模板：{TEMPLATES[template][0]}）")
    return {"id": case.id, "revision": case.revision, "name": case.name,
            "path": case.source_path, "vsp3": vsp3}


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
    ctx.case.mark_baseline()      # 存完 = 没改过


def _write_core_vsp3(ctx, case, path=None, *, force=False):
    """重建并写回核心 vsp3（FR-PRJ-05 / FR-EXP-03）。

    force=False 时先比几何快照哈希：参数没动过就不重建——省一次 0.6 s，
    也避免每次保存都改写出全新的 geom ID。

    **不抛异常**：OpenVSP 环境出问题时，"改个算例名顺便存一下"不该整体失败。
    错误放进返回值，由调用方决定是回滚、提示还是只记日志。
    """
    target = path or case.core_vsp3_path()
    if not target:
        return {"written": False, "path": None, "error": "算例尚未落盘，核心文件没有位置"}
    geom = geometry_hash(case)
    if not force and case.geom_hash and geom == case.geom_hash and os.path.isfile(target):
        return {"written": False, "skipped": "unchanged", "path": target,
                "geom_hash": geom}
    backend = (ctx.config or {}).get("geometry_backend")
    if backend is None or not hasattr(backend, "export_vsp3"):
        return {"written": False, "path": target,
                "error": "当前几何后端不支持写 .vsp3（analytic 调试后端）"}
    try:
        info = backend.export_vsp3(case, target)
    except Exception as e:                       # noqa: BLE001
        return {"written": False, "path": target, "error": f"{type(e).__name__}: {e}"}
    real = info.get("path") or target
    case.core_vsp3 = os.path.basename(real)
    case.vsp3_sha256 = sha256_file(real)
    case.geom_hash = geom
    return {"written": True, "path": real, "bytes": info.get("bytes") or 0,
            "geoms": info.get("geom_count") or 0,
            "verified": bool(info.get("verified")),
            "verify_detail": info.get("verify_detail") or "",
            "sha256": case.vsp3_sha256, "geom_hash": geom}


@command("case.open", summary="打开算例",
         params={"path": Param(str, required=True, desc="case.json 路径或算例目录")},
         returns={"id": str, "revision": int, "components": int,
                  "recovered": bool, "repaired": list})
def cmd_case_open(ctx, path):
    """打开算例（FR-PRJ-03）：case.json 打底 → 优先反解核心 vsp3 → 覆盖层合并。

    顺序不能反：先读 case.json 才知道核心文件叫什么名字、上次的哈希是多少，
    才能判断"这份 vsp3 是不是被人从外面改过"。
    """
    repo = _repo(ctx)
    recovered = False
    try:
        case = repo.load(path)
    except CommandError as e:
        # 只有"文件在但坏了"才尝试 .bak 恢复；选错文件/路径不存在直接报原错
        if e.code != "E_IO" or (e.detail or {}).get("kind") != "corrupt":
            raise
        case = repo.recover(path)
        recovered = True
        ctx.log("warn", "case.json 读取失败，已从备份恢复")

    # v1.5 旧结构：核心文件还在 CAD/model.vsp3。只提示，不擅自搬文件——
    # 迁移会改动用户磁盘上的文件位置，必须由用户点一下（FR-PRJ-12）。
    legacy = ""
    if case.source_path:
        old = os.path.join(case.source_path, "CAD", "model.vsp3")
        new = case.core_vsp3_path()
        if os.path.isfile(old) and (not new or not os.path.isfile(new)):
            legacy = old

    vsp3_state = {"path": case.core_vsp3_path(), "read": False,
                  "external_change": False, "sha256": ""}
    merge_notes = []
    core = case.core_vsp3_path()
    vsp3_state["missing"] = not (core and os.path.isfile(core))
    if core and os.path.isfile(core):
        actual = sha256_file(core)
        vsp3_state["sha256"] = actual
        # 哈希不符 = 文件在 FlyUI 之外被改过（FR-IO-09）。
        # 不改用文件、也不改回算例，只如实告诉用户；真正的取舍交给下面的合并规则。
        vsp3_state["external_change"] = bool(case.vsp3_sha256) and actual != case.vsp3_sha256
        backend = (ctx.config or {}).get("geometry_backend")
        if backend is not None and hasattr(backend, "import_vsp3"):
            try:
                info = backend.import_vsp3(core)
                if info.get("count"):
                    from core.model.merge import merge_overlay
                    from core.model.vsp3_map import map_descriptor
                    geom_case, _fidelity = map_descriptor(info)
                    case, merge_notes = merge_overlay(case, geom_case)
                    vsp3_state["read"] = True
            except Exception as e:               # noqa: BLE001
                # 反解失败不该让算例打不开：退回纯 case.json，并把原因留下
                merge_notes.append({"kind": "error", "text":
                                    "核心 .vsp3 反解失败（%s: %s），已按 case.json 打开"
                                    % (type(e).__name__, e)})
                ctx.log("warn", merge_notes[-1]["text"])
        else:
            ctx.log("warn", "当前几何后端不支持反解 .vsp3，已按 case.json 打开")

    ctx.case = case
    case.mark_baseline()             # 刚打开 = 没改过
    _undo(ctx).clear()
    for note in merge_notes:
        ctx.log("warn" if note.get("kind") in ("conflict", "error", "missing")
                else "info", note.get("text", ""))
    if vsp3_state["external_change"]:
        ctx.log("warn", "核心 .vsp3 在 FlyUI 之外被修改过（哈希不符），已按文件内容合并参数")

    # FR-PRJ-02：目录结构缺失时自动补建并**告知**。
    # 补建而不报错，是因为缺 CAD/ 不影响打开；但一声不响地补，
    # 用户下次导出时又会以为"文件凭空出现"。
    repaired = []
    if case.source_path and os.path.isdir(case.source_path):
        for sub in CASE_SUBDIRS:
            d = os.path.join(case.source_path, sub)
            if not os.path.isdir(d):
                try:
                    os.makedirs(d, exist_ok=True)
                    repaired.append(sub)
                except OSError:
                    pass
    if repaired:
        ctx.log("warn", "已补建缺失目录：%s" % "、".join(repaired))
    ctx.emit("case.opened", case.summary())
    return {"id": case.id, "revision": case.revision,
            "components": len(case.components), "recovered": recovered,
            "repaired": repaired, "legacy_vsp3": legacy,
            "vsp3": vsp3_state, "merge_notes": merge_notes}


@command("case.migrate", summary="旧结构升级：把核心 .vsp3 提到算例根目录",
         returns={"migrated": bool, "target": str, "backup": str, "reason": str})
def cmd_case_migrate(ctx):
    """FR-PRJ-12 旧结构迁移。

    `CAD/model.vsp3` → `<算例名>.vsp3`，原文件留 `CAD/model.vsp3.bak`。
    幂等：目标已存在就直接返回 migrated=False，不覆盖、不重复搬。
    """
    case = _ensure_ctx(ctx)
    if not case.source_path:
        raise CommandError("算例尚未保存，没有可迁移的目录", code="E_STATE_CONFLICT",
                           fix="先保存算例")
    root = case.source_path
    legacy = os.path.join(root, "CAD", "model.vsp3")
    target = case.core_vsp3_path()
    if not os.path.isfile(legacy):
        return {"migrated": False, "target": target or "", "backup": "",
                "reason": "no_legacy"}
    if os.path.isfile(target) and os.path.abspath(target) != os.path.abspath(legacy):
        return {"migrated": False, "target": target, "backup": "",
                "reason": "target_exists"}
    backup = legacy + ".bak"
    try:
        shutil.copy2(legacy, backup)     # 先留档，再动原文件
        os.replace(legacy, target)       # 同盘移动，不会出现半截文件
    except OSError as e:
        raise CommandError("迁移失败：%s" % e.strerror, code="E_IO",
                           detail={"from": legacy, "to": target},
                           fix="检查文件是否被 OpenVSP 占用后重试")
    case.core_vsp3 = os.path.basename(target)
    case.vsp3_sha256 = sha256_file(target)
    case.geom_hash = geometry_hash(case)
    _save(ctx, root)
    ctx.log("info", "已迁移核心 .vsp3：%s → %s（原文件留 .bak）"
            % (os.path.basename(legacy), os.path.basename(target)))
    return {"migrated": True, "target": target, "backup": backup, "reason": ""}


@command("case.save", summary="保存算例",
         params={"path": Param(str, required=False, default=None, desc="另存目录")},
         returns={"path": str, "revision": int, "vsp3": dict})
def cmd_case_save(ctx, path):
    """保存 = 双写（FR-PRJ-05）：核心 vsp3 + case.json。

    几何参数没动过就只写 case.json——"改个备注按 Ctrl+S"不该触发一次重建。
    判断依据是几何指纹（`check.geometry_hash`）：只算参数、父子关系与质量口径，
    部件名与可见性不参与，所以"改个备注按 Ctrl+S"不会触发重建。
    """
    case = _ensure_ctx(ctx)
    if not path and not case.source_path:
        raise CommandError("尚未指定保存位置", code="E_PARAM_MISSING",
                           fix="使用“另存为”选择一个目录")
    target = os.path.abspath(path or case.source_path)
    if target.lower().endswith(".json"):
        target = os.path.dirname(target)
    if case.source_path and os.path.abspath(case.source_path) != target:
        # 换了目录：核心文件名跟随算例名，不要沿用旧目录里的文件名
        case.core_vsp3 = safe_filename(case.name) + ".vsp3"
        case.geom_hash = ""
    _ensure_dirs(target)
    case.source_path = target
    vsp3 = _write_core_vsp3(ctx, case)
    if not vsp3.get("written") and not vsp3.get("skipped"):
        # 写 vsp3 失败也照样写 case.json：OpenVSP 环境问题时，
        # 用户刚改的一堆参数不能跟着一起丢
        ctx.log("warn", "核心 .vsp3 写回失败：%s" % vsp3.get("error"))
    _save(ctx, target)
    if vsp3.get("written"):
        ctx.log("info", "已保存：%s（核心 .vsp3 已写回）" % case.source_path)
    elif vsp3.get("skipped") == "unchanged":
        ctx.log("info", "已保存：%s（几何未变，未重写 .vsp3）" % case.source_path)
    return {"path": case.source_path, "revision": case.revision, "vsp3": vsp3}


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
        # 核心 vsp3 在根目录，不跟着复制的话新算例一打开就是"核心文件缺失"，
        # 而且它不在任何子目录里，容易被这里的循环漏掉
        core_name = ctx.case.core_vsp3_file()
        sp = os.path.join(src, core_name)
        if os.path.isfile(sp):
            shutil.copy2(sp, os.path.join(target, core_name))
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
    case.mark_baseline()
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
            # capacity=None 表示不设上限（2026-11-07 取消数量限制）；
            # 界面据此只显示"已用 N 个"，不再置灰、不再显示分母
            "capacity": None,
            "params": param_table(role, {"sec_count": 1}),
            "count": ctx.case.count_role(role),
        })
    return {"roles": roles}


@command("model.state", summary="整机状态（部件树、参数与质量属性）",
         returns={"components": list, "revision": int})
def cmd_model_state(ctx):
    _ensure_ctx(ctx)
    comps = []
    name_by_id = {c.id: c.name for c in ctx.case.components}
    for c in ctx.case.components:
        comps.append({
            "id": c.id, "role": c.role, "module": c.module, "name": c.name,
            "label": ROLE_LABELS.get(c.role, c.role),
            "parent": c.parent, "visible": c.visible,
            # 父子级：父件名 + 相对父件的偏移（无父件时为 None）
            "parent_name": name_by_id.get(c.parent) if c.parent else None,
            "rel_pos": ctx.case.rel_pos(c),
            "params": user_params(c.params),
            "params_cn": param_table(c.role, c.params),
            "mass": ctx.case.mass_view(c),
        })
    return {"components": comps, "revision": ctx.case.revision,
            "connections": [dict(x) for x in ctx.case.connections],
            # 模板自带的相交（部件名对），界面用来把这类干涉显示成"已知"而不是红点
            "known_pairs": [list(p) for p in ctx.case.known_pairs],
            "name": ctx.case.name, "source_path": ctx.case.source_path}


@command("model.add", summary="添加部件",
         params={
             "role": Param(str, required=True,
                           choices=["fuselage", "main_wing", "htail", "vtail",
                                    "pod", "nacelle", "propeller"],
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


@command("model.setQuality", summary="设置网格密度档位（影响分析精度与预览面数）",
         params={"level": Param(str, required=True,
                                choices=["draft", "standard", "fine"],
                                desc="draft=草稿 / standard=标准（原生默认）/ fine=精细")},
         returns={"level": str},
         errors=["E_PARAM_RANGE"],
         feature="model_edit", mutates=False)
def cmd_model_set_quality(ctx, level):
    """预览网格密度（2026-11-16 取消三档后，界面固定用 standard）。

    口径没变：Tess_U/Tess_W 只作用于**逐件预览网格**；整机分析模型
    （CompGeom / MassProp / VSPAERO 的输入）始终用 OpenVSP 原生密度，
    所以这个开关不会让湿面积、体积、质量漂移。

    三档保留给验收脚本做差异对照（verify_mapping 的"档位→面数倍率"），
    界面上只剩一档：standard = 高精度（机身/翼面 24×48、螺旋桨 12×17）。
    """
    _ensure_ctx(ctx)
    if level not in ("draft", "standard", "fine"):
        raise CommandError("未知的网格档位：%s" % level, code="E_PARAM_RANGE",
                           detail={"level": level}, fix="可选 draft / standard / fine")
    ctx.config["render_quality"] = level
    label = {"draft": "草稿（U12×W24）", "standard": "高精度（U24×W48，界面固定值）",
             "fine": "超高精度（U32×W64，验收用）"}[level]
    ctx.log("info", "网格密度设为：%s" % label)
    return {"level": level}


@command("model.setParent", summary="设置或解除父部件",
         params={"id": Param(str, required=True, desc="部件 id"),
                 "parent": Param(str, required=False, default="",
                                 desc="父部件 id；空串表示解除父级")},
         returns={"id": str, "parent": str, "revision": int},
         errors=["E_NOT_FOUND", "E_PARAM_RANGE", "E_STATE_CONFLICT"],
         feature="model_edit", mutates=True)
def cmd_model_set_parent(ctx, id, parent=""):
    """只改层级，**不动几何位置**（要挪位置请改"相对位置"）。

    同级部件之间不存在相对关系：主翼与平尾各自按绝对坐标摆放，
    只有"父-子"之间才有相对位置，且父件移动时子件跟随。
    """
    _ensure_ctx(ctx)
    case = ctx.case
    info = case.set_parent(id, parent or None)
    comp = case.get(id)
    ctx.bump_revision()
    ctx.emit("model.changed", {"reason": "parent", "revision": ctx.revision,
                               "component": comp.to_dict()})
    if comp.parent:
        pname = case.get(comp.parent).name
        ctx.log("info", f"{comp.name} 的父级设为 {pname}")
    else:
        ctx.log("info", f"{comp.name} 解除父级（顶层部件）")
    return {"id": id, "parent": comp.parent or "", "revision": ctx.revision,
            "old": info.get("old") or ""}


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


@command("model.clear", summary="清空模型（删除全部部件）",
         returns={"removed": int, "revision": int},
         feature="model_edit", mutates=True)
def cmd_model_clear(ctx):
    """清空当前算例里的**全部部件**，算例本身（名字、路径、存档）保留。

    与 `case.new` 的区别（2026-11-22 用户要求增加「清空模型」按钮）：
    case.new 换的是另一个算例；这里用户还站在原来这份算例里，
    只是把模型清空，随时可以撤销回来。
    """
    _ensure_ctx(ctx)
    case = ctx.case
    removed = 0
    # 从叶子往上删：remove_component 拒绝删除「还有子件」的父件
    while case.components:
        leaves = [c for c in case.components
                  if not any(o.parent == c.id for o in case.components)]
        if not leaves:                       # 理论上不会发生（有环也只是防死循环）
            break
        for c in leaves:
            case.remove_component(c.id)
            removed += 1
    # 连接关系与"模板自带相交"都是挂在具体部件上的，部件没了就该一起清掉
    case.connections.clear()
    case.known_pairs.clear()
    ctx.bump_revision()
    ctx.emit("model.changed", {"reason": "clear", "revision": ctx.revision,
                               "component": None})
    ctx.log("info", f"清空模型：删除 {removed} 个部件")
    return {"removed": removed, "revision": ctx.revision}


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


@command("model.insertSection", summary="新增一个截面（站位/翼段）",
         params={
             "id": Param(str, required=True, desc="部件 id"),
             "after": Param(int, required=False, default=None,
                            desc="插在第几段之后（1 起）；留空表示插到最后"),
         },
         returns={"id": str, "count": int, "inserted": int, "revision": int},
         errors=["E_PARAM_RANGE", "E_PARAM_UNKNOWN"],
         feature="model_edit", mutates=True)
def cmd_model_insert_section(ctx, id, after):
    """在指定位置插入一个新截面。

    插入后**后面所有段的参数整体后移**——否则"第 3 段"会突然变成
    原来的第 2 段，用户会发现改了 A 段、B 段也跟着变了。
    """
    _ensure_ctx(ctx)
    index, r = ctx.case.insert_section(id, after)
    ctx.bump_revision()
    r["revision"] = ctx.revision
    ctx.emit("model.changed", {"reason": "insert_section", "revision": ctx.revision,
                               "id": id, "index": index})
    ctx.log("info", f"新增第 {index} 段")
    return r


@command("model.removeSection", summary="删除一个截面（站位/翼段）",
         params={
             "id": Param(str, required=True, desc="部件 id"),
             "index": Param(int, required=True, desc="删除第几段（1 起）"),
         },
         returns={"id": str, "count": int, "removed": int, "revision": int},
         errors=["E_PARAM_RANGE", "E_PARAM_UNKNOWN"],
         feature="model_edit", mutates=True)
def cmd_model_remove_section(ctx, id, index):
    """删除指定截面，后面所有段的参数整体前移。"""
    _ensure_ctx(ctx)
    r = ctx.case.remove_section(id, index)
    ctx.bump_revision()
    r["revision"] = ctx.revision
    ctx.emit("model.changed", {"reason": "remove_section", "revision": ctx.revision,
                               "id": id, "index": index})
    ctx.log("info", f"删除第 {index} 段")
    return r


@command("model.sectionSettings", summary="取某个截面的可复制设置",
         params={
             "id": Param(str, required=True, desc="部件 id"),
             "index": Param(int, required=True, desc="截面序号（机身 0=机头，N+1=机尾）"),
         },
         returns={"id": str, "role": str, "index": int, "count": int, "fields": dict},
         errors=["E_PARAM_UNKNOWN", "E_COMPONENT_NOT_FOUND"],
         feature="model_edit", mutates=False)
def cmd_model_section_settings(ctx, id, index):
    """只读：把某个截面的形状/翼型与尺寸取出来，给"复制设置"用。"""
    _ensure_ctx(ctx)
    return ctx.case.section_settings(id, index)


@command("model.applySection", summary="把一份截面设置粘贴到当前截面",
         params={
             "id": Param(str, required=True, desc="部件 id"),
             "index": Param(int, required=True, desc="目标截面序号"),
             # type=None = 原样传递。Param 的 coerce 对未知类型会 str()，
             # 用 dict 会把字段表变成字符串（实测 'str' has no attribute 'items'）。
             "fields": Param(None, required=True,
                             desc="要写入的字段（来自 sectionSettings 的 fields）"),
         },
         returns={"id": str, "index": int, "applied": list, "revision": int},
         errors=["E_PARAM_RANGE", "E_PARAM_UNKNOWN"],
         feature="model_edit", mutates=True)
def cmd_model_apply_section(ctx, id, index, fields):
    """把剪贴板里的截面设置**只写到这一个截面**。

    与 model.copySection 的区别：那个一次改一片（默认其余全部），
    这个是用户自己切到目标截面、点"粘贴设置"才动，作用范围就是当前截面。
    """
    _ensure_ctx(ctx)
    r = ctx.case.apply_section_settings(id, index, fields)
    ctx.bump_revision()
    r["revision"] = ctx.revision
    ctx.emit("model.changed", {"reason": "apply_section", "revision": ctx.revision,
                               "id": id, "index": index})
    ctx.log("info", "截面设置已粘贴到第 %s 个截面" % r["index"])
    return r


@command("model.copySection", summary="把一个截面的设置复制到其它截面",
         params={
             "id": Param(str, required=True, desc="部件 id"),
             "index": Param(int, required=True, desc="源截面序号（1 起）"),
             "targets": Param(list, required=False, default=None,
                              desc="目标截面序号列表；留空表示复制到其余全部。"
                                   "界面的「粘贴设置」不走这里（用 model.applySection，"
                                   "只改当前截面），全量分支只留给脚本调用"),
         },
         returns={"id": str, "from": int, "copied": list, "revision": int},
         errors=["E_PARAM_RANGE", "E_PARAM_UNKNOWN"],
         feature="model_edit", mutates=True)
def cmd_model_copy_section(ctx, id, index, targets):
    """把源截面的形状/翼型与尺寸复制到目标截面。

    不复制"位置占比"——那是截面在空间中的位置，复制过去会让两截挤在一起。
    """
    _ensure_ctx(ctx)
    comp = ctx.case.get(id)
    n = ctx.case.section_count_of(comp)
    if targets is None:
        targets = [i for i in range(1, n + 1) if i != int(index)]
    r = ctx.case.copy_section(id, index, targets)
    ctx.bump_revision()
    r["revision"] = ctx.revision
    ctx.emit("model.changed", {"reason": "copy_section", "revision": ctx.revision,
                               "id": id})
    ctx.log("info", f"第 {index} 段的设置已复制到 "
                    + ("、".join(str(i) for i in r["copied"]) or "（无目标）"))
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
    # 分段计时（2026-11-15）：重建慢的时候要能看出是内核慢还是上层慢，
    # 结果里带 `timing`（界面不显示，验收与性能回归读它）。
    _t = [time.time()]
    timing = {}

    def _mark(name):
        now = time.time()
        timing[name] = round((now - _t[0]) * 1000, 1)
        _t[0] = now

    progress(5, "读取参数")
    # 空白画布（一个部件都没有）：内核会直接拒绝（"算例里没有任何部件"），
    # 用户刚打开软件就是这种状态，不该看到「重建失败」。这里给一份空结果，
    # 视图与面板正常清空即可（2026-11-14 启动改为空白画布后补的）。
    if not ctx.case.components:
        return {
            "revision": ctx.case.revision, "input_revision": ctx.case.revision,
            "verification": "unverified", "origin": "software_computed",
            "backend": "none",
            "stats": {"bbox": {}, "envelope": {}, "triangles": 0,
                      "per_comp": [], "origin": "software_computed"},
            "mass": {"components": [], "total_mass_kg": 0.0, "cg": None},
            "readback": {}, "param_missed": {},
            "interference": {"issues": [], "error_count": 0, "warn_count": 0},
            "warnings": [], "elapsed_ms": round((time.time() - t0) * 1000, 2),
            "components": [], "mesh_path": None,
            "check": {"counts": {"blocking": 0}, "items": []},
        }
    backend = (ctx.config or {}).get("geometry_backend")
    if backend is not None:
        progress(30, "生成网格（%s）" % backend.name)
        # 网格密度档位（显示区设置）：**只影响预览网格面数**，不参与分析。
        # 整机模型（CompGeom/MassProp/VSPAERO 的输入）始终用 OpenVSP 原生密度。
        quality = (ctx.config or {}).get("render_quality") or "standard"
        meshes, stats = backend.build(ctx.case, quality=quality)
    else:
        from core.geometry.build import build_case
        progress(30, "生成网格")
        meshes, stats = build_case(ctx.case)

    _mark("geometry")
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
    _mark("mass")
    progress(85, "穿模粗判")
    bboxes = {c.id: m.bbox() for c, m in pairs}
    interference = check_interference_all(ctx.case, bboxes)
    _mark("interference")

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
        # 几何量回读与参数落地自检（仅 OpenVSP 后端有；解析后端给空 dict）
        "readback": stats.get("readback") or {},
        "param_missed": stats.get("param_missed") or {},
        "interference": interference,
        "warnings": warnings,
        "elapsed_ms": round((time.time() - t0) * 1000, 2),
        "components": [
            {"id": c.id, "name": c.name, "role": c.role,
             "triangles": m.tri_count, "bbox": [round(v, 4) for v in m.bbox()]}
            for c, m in pairs
        ],
        "mesh_path": None,
        "timing": timing,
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
    _mark("check")
    io = (ctx.config or {}).get("mesh_io")
    if io is not None:
        path = io.write_obj(meshes, ctx.case.revision)
        result["mesh_path"] = path
    _mark("write_obj")
    progress(100, "完成")
    return result


@command("model.build", summary="重建几何（异步）", async_=True,
         returns={"task_id": str, "state": str})
def cmd_model_build(ctx):
    raise RuntimeError("异步命令由分发器处理，不会直接进入 handler")


# ---------------------------------------------------------------- 文件：vsp3 导出 / 导入

# ---------------------------------------------------------------- 文件：导出物

def _export_target(case, sub, name, path=None):
    """导出物落盘位置（§7.1）。算例没保存就没有可写的地方，只能报错。"""
    if path:
        return os.path.abspath(path)
    if not case.source_path:
        raise CommandError("算例尚未保存，无法确定导出位置", code="E_PARAM_MISSING",
                           fix="先保存算例，或在导出时指定文件路径")
    return os.path.join(case.source_path, sub, name)


@command("export.ready", summary="导出前置检查（几何与校验状态）",
         returns={"can_export": bool, "needs_rebuild": bool,
                  "geometry": dict, "check": dict, "message": str})
def cmd_export_ready(ctx):
    """给导出页用的状态机（FR-EXP-07）。

    这里的口径要说清楚：**导出永远按当前参数重建**，所以不存在"导出过期几何"
    这种事故。真正会置灰的只有两种情况：没算例、算例没落盘（不知道往哪写）。
    参数改过但还没重建时，只提示"将重建"，不拦——拦了用户就得先手动重建一次
    再回来点导出，纯属多一步。
    """
    case = _ensure_ctx(ctx)
    vsp3 = case.core_vsp3_path()
    has_vsp3 = bool(vsp3 and os.path.isfile(vsp3))
    fresh = has_vsp3 and case.geom_hash == geometry_hash(case)

    from core.check import is_stale, summary_line
    from infra import check_repo
    report, why = (check_repo.load(case.source_path) if case.source_path
                   else (None, "尚未保存算例"))
    if report is None:
        check_state, check_text, blocking = "none", why or "尚未校验", 0
    elif is_stale(report, case):
        check_state, check_text = "stale", "校验结果已过期（参数已改动）"
        blocking = (report.get("counts") or {}).get("blocking") or 0
    else:
        blocking = (report.get("counts") or {}).get("blocking") or 0
        check_state = "error" if blocking else "ok"
        check_text = summary_line(report)

    saved = bool(case.source_path)
    if not saved:
        message = "算例尚未保存，先「保存」再导出"
    elif not fresh:
        message = "参数有改动，导出时按当前参数重建（约 0.6 s）"
    else:
        message = "几何与核心 .vsp3 一致，可直接导出"

    return {
        "can_export": saved,
        "needs_rebuild": saved and not fresh,
        "geometry": {"has_vsp3": has_vsp3, "fresh": fresh,
                     "vsp3": vsp3 or "", "hash": case.geom_hash or "",
                     "current_hash": geometry_hash(case)},
        "check": {"state": check_state, "text": check_text,
                  "blocking": blocking},
        "message": message,
    }


@command("export.params", summary="导出参数表 CSV（含逐截面/逐段）",
         params={"path": Param(str, required=False, default=None,
                               desc="目标 CSV；留空写到 <算例>/CAD/params.csv")},
         returns={"path": str, "rows": int, "bytes": int})
def cmd_export_params(ctx, path):
    """参数表 CSV（FR-EXP-06）。

    取数与报告附录 A 同源（`core/model/param_export.py`），
    所以"导出的数"和"报告里印的数"不会打架。
    """
    case = _ensure_ctx(ctx)
    from core.model.param_export import COLUMNS, parameter_rows
    rows = parameter_rows(case)
    target = _export_target(case, "CAD", "params.csv", path)
    write_csv(rows, target, COLUMNS)
    size = os.path.getsize(target) if os.path.exists(target) else 0
    ctx.log("info", "导出参数表：%s（%d 行）" % (target, len(rows)))
    return {"path": target, "rows": len(rows), "bytes": size}


@command("export.stl", summary="导出整机 STL（异步）", async_=True,
         params={"path": Param(str, required=False, default=None,
                               desc="目标 STL；留空写到 <算例>/CAD/model.stl"),
                 "binary": Param(bool, required=False, default=True,
                                 desc="二进制格式（体积约 ASCII 的 1/16）")},
         returns={"task_id": str, "state": str})
def cmd_export_stl(ctx, path, binary):
    raise RuntimeError("异步命令由分发器处理，不会直接进入 handler")


def _stl_worker(ctx, progress, path=None, binary=True):
    """整机 STL：重建一次再写，保证导出的就是当前参数对应的几何。"""
    _ensure_ctx(ctx)
    t0 = time.time()
    backend = (ctx.config or {}).get("geometry_backend")
    progress(15, "重建整机")
    quality = (ctx.config or {}).get("render_quality") or "standard"
    if backend is not None:
        meshes, _stats = backend.build(ctx.case, quality=quality)
    else:
        from core.geometry.build import build_case
        meshes, _stats = build_case(ctx.case)
    if not meshes:
        raise CommandError("没有可导出的几何", code="E_STATE_CONFLICT",
                           fix="先确认部件树里至少有一个部件")
    target = _export_target(ctx.case, "CAD", "model.stl", path)
    progress(70, "写 STL")
    info = write_stl(meshes, target, binary=bool(binary))
    ctx.log("info", "导出 STL：%s（%d 面 · %.0f KB · %s）" % (
        info["path"], info["triangles"], info["bytes"] / 1024.0,
        "二进制" if info["binary"] else "ASCII"))
    return {"kind": "export.stl", **info,
            "revision": ctx.case.revision,
            "elapsed_ms": round((time.time() - t0) * 1000, 1)}


def _default_vsp3_path(case):
    """核心 vsp3 路径：算例根目录下与算例同名的文件（v1.5 算例包口径）。

    它不再是"导出产物"而是算例的核心文件，所以任何写 vsp3 的地方
    （新建 / 保存 / 手动导出 / 迁移）都必须走这一个函数，
    否则又会出现"界面上一份、磁盘上两份"。
    """
    if not case.source_path:
        raise CommandError("算例尚未保存，无法确定核心 .vsp3 位置", code="E_PARAM_MISSING",
                           fix="先保存算例，或在导出时指定文件路径")
    return case.core_vsp3_path()


@command("export.vsp3", summary="导出 OpenVSP 工程 .vsp3（异步）", async_=True,
         params={"path": Param(str, required=False, default=None,
                               desc="目标 .vsp3 路径；留空写到算例根目录的核心文件")},
         returns={"task_id": str, "state": str})
def cmd_export_vsp3(ctx, path):
    raise RuntimeError("异步命令由分发器处理，不会直接进入 handler")


def _export_worker(ctx, progress, path=None):
    """异步导出：整机重建一次 → 写 .vsp3。

    .vsp3 是派生物（LIM-10）：**每次导出都从头重建**，绝不复制上一次的
    缓存文件，否则参数改了而 vsp3 没跟着变，下游拿到的是旧几何。
    """
    _ensure_ctx(ctx)
    t0 = time.time()
    backend = (ctx.config or {}).get("geometry_backend")
    if backend is None or not hasattr(backend, "export_vsp3"):
        raise CommandError("当前几何后端不支持导出 .vsp3",
                           code="E_BACKEND_UNAVAILABLE",
                           fix="切换到 OpenVSP 后端（默认）后重试")
    target = path or _default_vsp3_path(ctx.case)
    progress(15, "建立整机模型")
    info = backend.export_vsp3(ctx.case, target)
    # 导到核心文件路径就等于一次写回：哈希与几何指纹必须跟着更新，
    # 否则下次打开会把这当成"文件在外部被改过"，弹一个不该有的提示。
    core = ctx.case.core_vsp3_path()
    if core and os.path.abspath(info.get("path") or target) == os.path.abspath(core):
        ctx.case.core_vsp3 = os.path.basename(core)
        ctx.case.vsp3_sha256 = sha256_file(core)
        ctx.case.geom_hash = geometry_hash(ctx.case)
        try:
            _repo(ctx).save(ctx.case, ctx.case.source_path)
        except CommandError:
            ctx.log("warn", "核心文件已写入，但元信息更新失败")
    progress(95, "写入完成")
    ctx.log("info", "导出 .vsp3：%s（%d 个部件 · %.0f KB）" % (
        info.get("path"), info.get("geom_count") or 0,
        (info.get("bytes") or 0) / 1024.0))
    return {
        "kind": "export.vsp3",
        "path": info.get("path"),
        "bytes": info.get("bytes") or 0,
        "geoms": info.get("geoms") or [],
        "geom_count": info.get("geom_count") or 0,
        # 内核侧写完后回读自检的结果：目标文件是否真能被 OpenVSP 加载
        "verified": bool(info.get("verified")),
        "verify_detail": info.get("verify_detail") or "",
        "revision": ctx.case.revision,
        "elapsed_ms": round((time.time() - t0) * 1000, 1),
    }


def build_case_package(ctx, case, src_vsp3, target_dir):
    """把反解好的算例落成成果包：目录 + 核心 vsp3 + case.json。

    「导入 OpenVSP 工程」与「模型库 → 新建算例」共用这一份：
    两边各写一遍，迟早有一边忘了复制 vsp3 或忘了记哈希。

    vsp3 是**复制**不是重建——反解有损，重建等于"导入一次、几何变一次"。
    """
    target = os.path.abspath(target_dir)
    _ensure_dirs(target)
    case.source_path = target
    case.core_vsp3 = safe_filename(case.name) + ".vsp3"
    core = case.core_vsp3_path()
    try:
        if os.path.abspath(src_vsp3) != os.path.abspath(core):
            shutil.copy2(src_vsp3, core)
        case.vsp3_sha256 = sha256_file(core)
        case.geom_hash = geometry_hash(case)
    except OSError as e:
        raise CommandError("核心 .vsp3 复制失败：%s" % e.strerror, code="E_IO",
                           detail={"from": src_vsp3, "to": core},
                           fix="检查目标目录权限与磁盘空间")
    _save(ctx, target)
    return core


@command("import.vsp3", summary="导入 OpenVSP 工程（反解为参数模型）",
         params={
             "path": Param(str, required=True, desc=".vsp3 文件路径"),
             "save_to": Param(str, required=False, default=None,
                              desc="导入后落盘目录；留空则只进内存"),
         },
         returns={"id": str, "name": str, "revision": int, "mapped": int,
                  "dropped": list, "notes": list})
def cmd_import_vsp3(ctx, path, save_to):
    """读 .vsp3 → 参数模型。

    反解只承诺"能对上的参数保持原值"：对不上的（自定义截面曲线、
    非 NACA 翼型、叠层几何）逐条记进 notes，绝不静默丢件。
    """
    backend = (ctx.config or {}).get("geometry_backend")
    if backend is None or not hasattr(backend, "import_vsp3"):
        raise CommandError("当前几何后端不支持导入 .vsp3",
                           code="E_BACKEND_UNAVAILABLE",
                           fix="切换到 OpenVSP 后端（默认）后重试")
    fp = os.path.abspath(path)
    if not os.path.isfile(fp):
        raise CommandError("文件不存在：%s" % fp, code="E_IO", detail={"path": fp},
                           fix="确认路径拼写后重试")
    info = backend.import_vsp3(fp)
    if not info.get("count"):
        raise CommandError("该 .vsp3 里没有可用几何", code="E_PARAM_RANGE",
                           detail={"path": fp}, fix="确认文件是 OpenVSP 工程且含几何")
    from core.model.vsp3_map import map_descriptor
    case, report = map_descriptor(info)
    case.name = os.path.splitext(os.path.basename(fp))[0] or "导入算例"
    case.created_at = ctx.clock.now_iso() if ctx.clock else ""
    case.updated_at = case.created_at
    ctx.case = case
    _undo(ctx).clear()
    ctx.bump_revision()
    case.mark_baseline()             # 刚导入 = 没改过
    if save_to:
        # 导入建包（FR-PRJ-03②）：把源文件**复制**成核心 vsp3，而不是反解后重建。
        # 反解是有损的，重建会把用户文件里的细节（自定义曲线、非 NACA 翼型）抹掉，
        # 那等于"导入一次，几何变一次"。
        build_case_package(ctx, case, fp, save_to)
    ctx.emit("case.opened", case.summary())
    ctx.log("info", "导入 .vsp3：%s（映射 %d 个部件，跳过 %d）" % (
        fp, report.get("mapped") or 0, len(report.get("dropped") or [])))
    return {"id": case.id, "name": case.name, "revision": case.revision,
            "components": len(case.components),
            "mapped": report.get("mapped") or 0,
            "dropped": report.get("dropped") or [],
            "notes": report.get("notes") or [],
            "path": case.source_path}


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
    case.mark_baseline()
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
