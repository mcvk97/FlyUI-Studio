"""模型库命令（应用层）：外部 .vsp3 素材的浏览、详情与建算例。

与「导入 OpenVSP 工程」的关系：
- `import.vsp3` 是"我知道这个文件，打开它"；
- `library.newCase` 是"从库里挑一个，建一份新算例"。
两者最后都走 `core_cmds.build_case_package`，不各写一套。

授权边界：读素材走 `professional` 功能开关（FR-AST 约定），判定只在 dispatch。
"""

from __future__ import annotations

import os

from app.commands.core_cmds import _ensure_ctx, _undo, build_case_package
from app.registry import Param, command
from core.errors import CommandError


def _lib(ctx):
    lib = (ctx.config or {}).get("library")
    if lib is None:
        raise CommandError("模型库服务未装配", code="E_INTERNAL",
                           fix="这是装配问题，请重启软件")
    return lib


# ---------------------------------------------------------------- 目录

@command("library.dirs", summary="素材目录列表", returns={"dirs": list})
def cmd_library_dirs(ctx):
    return {"dirs": _lib(ctx).dirs()}


@command("library.addDir", summary="把目录加入模型库",
         params={"path": Param(str, required=True, desc="素材目录")},
         returns={"added": bool, "dirs": list, "reason": str})
def cmd_library_add_dir(ctx, path):
    r = _lib(ctx).add_dir(path)
    if r.get("added"):
        ctx.log("info", "模型库新增目录：%s" % os.path.abspath(path))
    return r


@command("library.removeDir", summary="从模型库移出目录（不删文件）",
         params={"path": Param(str, required=True, desc="素材目录")},
         returns={"removed": bool, "dirs": list})
def cmd_library_remove_dir(ctx, path):
    """只去掉索引，不动磁盘上的任何文件。"""
    r = _lib(ctx).remove_dir(path)
    if r.get("removed"):
        ctx.log("info", "模型库移出目录：%s" % os.path.abspath(path))
    return r


@command("library.templates", summary="内置模型模板列表",
         returns={"items": list, "problems": list})
def cmd_library_templates(ctx):
    """随软件发布的内置模板（737/F-16/JOBY/S-97/NASA 倾转翼）。

    与外部素材库的区别：模板是**核过映射的**（单位、角色、跳过清单），
    外部素材是用户自己丢进来的 vsp3，反解只能按启发式猜。
    """
    from core.model import templates as tpl
    data = tpl.load_all()
    return {"items": tpl.list_templates(), "problems": data["problems"]}


@command("library.newTemplateCase", summary="用内置模板新建算例",
         params={
             "id": Param(str, required=True, desc="模板 id"),
             "name": Param(str, required=False, default=None, desc="算例名称"),
             "target": Param(str, required=True, desc="算例目录（含名称）"),
         },
         returns={"id": str, "name": str, "revision": int, "path": str,
                  "core_vsp3": str, "mapped": int, "dropped": list, "notes": list,
                  "skipped": list, "parts": str})
def cmd_library_new_template_case(ctx, id, name, target):
    """模板 → 新算例包：复制模板 vsp3 + 按模板声明反解 + 写 case.json。

    与 `library.newCase` 共用 `build_case_package`，差别只在"反解时带不带
    模板声明"（单位/角色/跳过清单）。参数与部件落成算例后，用户照常改。
    """
    from core.model import templates as tpl
    template = tpl.get(id)
    backend = (ctx.config or {}).get("geometry_backend")
    if backend is None or not hasattr(backend, "import_vsp3"):
        raise CommandError("当前几何后端不支持解析 .vsp3",
                           code="E_BACKEND_UNAVAILABLE",
                           fix="切换到 OpenVSP 后端（默认）后重试")
    info = backend.import_vsp3(template["file"])
    if not info.get("count"):
        raise CommandError("模板模型里没有可用几何", code="E_PARAM_RANGE",
                           detail={"template": id},
                           fix="检查 assets/templates 下的模型文件是否完整")

    from core.model.vsp3_map import map_descriptor
    case, report = map_descriptor(info, spec=tpl.map_spec(template))
    case.name = (name or "").strip() or template["name"]
    case.created_at = ctx.clock.now_iso() if ctx.clock else ""
    case.updated_at = case.created_at
    ctx.case = case
    _undo(ctx).clear()
    ctx.bump_revision()
    case.mark_baseline()             # 刚载入 = 没改过
    core = build_case_package(ctx, case, template["file"], target)
    ctx.emit("case.opened", case.summary())
    ctx.log("info", "从模板新建算例：%s ← %s（%d 个部件，跳过 %d 件）" % (
        case.name, template["name"], len(case.components), len(report.get("skipped") or [])))
    for line in (report.get("notes") or [])[:6]:
        ctx.log("info", "模板反解：%s" % line)
    return {"id": case.id, "name": case.name, "revision": case.revision,
            "path": case.source_path, "core_vsp3": core,
            "mapped": report.get("mapped") or 0,
            "dropped": report.get("dropped") or [],
            "notes": report.get("notes") or [],
            "skipped": report.get("skipped") or [],
            "parts": tpl.parts_summary(template)}


@command("library.loadModel", summary="把模型库里的机型载入内存（不落盘）",
         params={
             "id": Param(str, required=True, desc="模型 id"),
             "name": Param(str, required=False, default=None, desc="算例名称"),
         },
         returns={"id": str, "name": str, "revision": int, "mapped": int,
                  "dropped": list, "notes": list, "skipped": list,
                  "parts": str, "saved": bool, "thumb": str})
def cmd_library_load_model(ctx, id, name):
    """模型 → 内存中的算例（**一个文件都不写**）。

    用户 2026-11-14 定的流程：模型库里选中机型只是"换成它"，落盘要等
    用户按保存时再选目录。所以这里既不做 `build_case_package`，也不建目录；
    只把反解结果放进 ctx.case，标题会显示 `名称 *`（source_path 为空）。

    保存走现有的 `case.save`（带 path 时它自己建目录 + 写核心 vsp3 + case.json）。
    """
    from core.model import templates as tpl
    template = tpl.get(id)
    backend = (ctx.config or {}).get("geometry_backend")
    if backend is None or not hasattr(backend, "import_vsp3"):
        raise CommandError("当前几何后端不支持解析 .vsp3",
                           code="E_BACKEND_UNAVAILABLE",
                           fix="切换到 OpenVSP 后端（默认）后重试")
    info = backend.import_vsp3(template["file"])
    if not info.get("count"):
        raise CommandError("模型文件里没有可用几何", code="E_PARAM_RANGE",
                           detail={"model": id},
                           fix="检查 assets/templates 下的模型文件是否完整")

    from core.model.vsp3_map import map_descriptor
    case, report = map_descriptor(info, spec=tpl.map_spec(template))
    case.name = (name or "").strip() or template["name"]
    case.created_at = ctx.clock.now_iso() if ctx.clock else ""
    case.updated_at = case.created_at
    # source_path 留空 = 还没保存过；saved_revision 停在 -1，所以一载入就是"脏"的，
    # 标题带 *、退出会提醒保存。这是刻意的：内存态不假装已保存。
    case.source_path = None
    case.saved_revision = -1
    ctx.case = case
    _undo(ctx).clear()
    ctx.bump_revision()
    case.mark_baseline()             # 刚载入 = 没改过
    ctx.emit("case.opened", case.summary())
    ctx.log("info", "载入模型：%s（%d 个部件，跳过 %d 件）" % (
        case.name, len(case.components), len(report.get("skipped") or [])))
    return {"id": case.id, "name": case.name, "revision": case.revision,
            "mapped": report.get("mapped") or 0,
            "dropped": report.get("dropped") or [],
            "notes": report.get("notes") or [],
            "skipped": report.get("skipped") or [],
            "parts": tpl.parts_summary(template),
            "saved": False, "thumb": template.get("thumb") or ""}


@command("library.addModel", summary="把自定义 .vsp3 加进模型库",
         params={
             "path": Param(str, required=True, desc=".vsp3 文件路径"),
             "name": Param(str, required=False, default=None, desc="显示名称"),
         },
         returns={"id": str, "name": str, "mapped": int, "dropped": list,
                  "notes": list, "skipped": list, "parts": str, "path": str,
                  "parts_found": int})
def cmd_library_add_model(ctx, path, name):
    """用户上传自定义模型：复制进用户模型目录 + 试反解一次，把结果说清楚。

    反解是"试读"：识别出的部件数、哪些件被跳过，都回给界面——
    用户丢进来一个旋翼机模型，结果只出来机身和平尾，得让他知道为什么。
    """
    from core.model import templates as tpl
    entry = tpl.add_model(path, name=name)
    out = {"id": entry["id"], "name": entry["name"], "path": entry["file"],
           "mapped": 0, "dropped": [], "notes": [], "skipped": [],
           "parts": "", "parts_found": 0}
    backend = (ctx.config or {}).get("geometry_backend")
    if backend is None or not hasattr(backend, "import_vsp3"):
        out["notes"] = ["当前后端不支持解析 .vsp3，已只登记文件"]
        return out
    try:
        info = backend.import_vsp3(entry["file"])
        from core.model.vsp3_map import map_descriptor
        case, report = map_descriptor(info, spec=tpl.map_spec(entry))
        out.update({"mapped": report.get("mapped") or 0,
                    "dropped": report.get("dropped") or [],
                    "notes": report.get("notes") or [],
                    "skipped": report.get("skipped") or [],
                    "parts": tpl.parts_summary({"parts": [
                        {"role": c.role} for c in case.components]}),
                    "parts_found": len(case.components)})
        ctx.log("info", "新增模型：%s（识别 %d 个部件）" % (entry["name"],
                                                          len(case.components)))
    except Exception as e:                    # noqa: BLE001
        # 加进库这一步已经成功了：解析失败只提示，不回滚用户的文件
        out["notes"] = ["反解失败：%s" % str(e)[:120]]
        ctx.log("warn", "新增模型 %s 反解失败：%s" % (entry["name"], e))
    return out


@command("library.removeModel", summary="从模型库移除自定义模型（不删内置）",
         params={"id": Param(str, required=True, desc="模型 id")},
         returns={"removed": bool, "reason": str})
def cmd_library_remove_model(ctx, id):
    """只允许删**用户自己的**模型：内置机型随安装目录走，删了下次升级又回来。"""
    from core.model import templates as tpl
    for it in tpl.load_all()["items"]:
        if it["id"] != id:
            continue
        if it.get("builtin"):
            return {"removed": False, "reason": "内置机型不能删除"}
        removed = []
        for p in (it["file"], os.path.join(it["root"],
                                           os.path.splitext(os.path.basename(it["file"]))[0] + ".json")):
            try:
                if os.path.isfile(p):
                    os.remove(p)
                    removed.append(os.path.basename(p))
            except OSError as e:
                return {"removed": False, "reason": "删除失败：%s" % e.strerror}
        ctx.log("info", "从模型库移除：%s（%s）" % (it["name"], "、".join(removed)))
        return {"removed": True, "reason": ""}
    return {"removed": False, "reason": "模型库里没有这一项"}


# ---------------------------------------------------------------- 素材

@command("library.list", summary="列出素材（只读磁盘状态，不解析）",
         params={"query": Param(str, required=False, default="",
                                desc="按名称或路径过滤")},
         returns={"items": list, "dirs": list, "errors": list, "scanned": int})
def cmd_library_list(ctx, query):
    return _lib(ctx).scan(query=query)


@command("library.inspect", summary="解析单份素材（部件构成与主要尺寸）",
         params={"id": Param(str, required=True, desc="素材 id"),
                 "path": Param(str, required=False, default=None,
                               desc="素材路径，界面从当前行带过来")},
         returns={"id": str, "geoms": int, "roles": dict, "length_m": float,
                  "span_m": float, "summary": str, "error": str})
def cmd_library_inspect(ctx, id, path):
    r = _lib(ctx).inspect(id, path)
    if r is None:
        raise CommandError("这份素材已经不在库里了", code="E_NOT_FOUND",
                           detail={"id": id}, fix="点「刷新」重新扫描素材目录")
    return r


@command("library.newCase", summary="用素材新建算例包",
         params={
             "id": Param(str, required=False, default=None, desc="素材 id"),
             "path": Param(str, required=False, default=None, desc="素材文件路径"),
             "name": Param(str, required=False, default=None, desc="算例名称"),
             "target": Param(str, required=True, desc="算例目录（含名称）"),
         },
         returns={"id": str, "name": str, "revision": int, "path": str,
                  "core_vsp3": str, "mapped": int, "dropped": list, "notes": list})
def cmd_library_new_case(ctx, id, path, name, target):
    """素材 → 新算例包：复制 vsp3 + 反解成参数模型 + 写 case.json。"""
    lib = _lib(ctx)
    src = path
    if not src:
        item = lib.item(id) if id else None
        src = (item or {}).get("path")
    if not src or not os.path.isfile(src):
        raise CommandError("素材文件不存在，可能已被移动或删除", code="E_IO",
                           detail={"path": src}, fix="点「刷新」重新扫描素材目录")
    backend = (ctx.config or {}).get("geometry_backend")
    if backend is None or not hasattr(backend, "import_vsp3"):
        raise CommandError("当前几何后端不支持解析 .vsp3",
                           code="E_BACKEND_UNAVAILABLE",
                           fix="切换到 OpenVSP 后端（默认）后重试")
    info = backend.import_vsp3(os.path.abspath(src))
    if not info.get("count"):
        raise CommandError("该 .vsp3 里没有可用几何", code="E_PARAM_RANGE",
                           detail={"path": src}, fix="换一份素材，或用 OpenVSP 检查该文件")

    from core.model.vsp3_map import map_descriptor
    case, report = map_descriptor(info)
    case.name = (name or "").strip() or \
        os.path.splitext(os.path.basename(src))[0] or "素材算例"
    case.created_at = ctx.clock.now_iso() if ctx.clock else ""
    case.updated_at = case.created_at
    ctx.case = case
    _undo(ctx).clear()                 # 换算例后旧撤销栈无意义
    ctx.bump_revision()
    case.mark_baseline()
    core = build_case_package(ctx, case, src, target)
    ctx.emit("case.opened", case.summary())
    ctx.log("info", "从模型库新建算例：%s ← %s（%d 个部件）" % (
        case.name, os.path.basename(src), len(case.components)))
    return {"id": case.id, "name": case.name, "revision": case.revision,
            "path": case.source_path, "core_vsp3": core,
            "mapped": report.get("mapped") or 0,
            "dropped": report.get("dropped") or [],
            "notes": report.get("notes") or []}
