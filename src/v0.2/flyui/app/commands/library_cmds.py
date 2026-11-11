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
    core = build_case_package(ctx, case, src, target)
    ctx.emit("case.opened", case.summary())
    ctx.log("info", "从模型库新建算例：%s ← %s（%d 个部件）" % (
        case.name, os.path.basename(src), len(case.components)))
    return {"id": case.id, "name": case.name, "revision": case.revision,
            "path": case.source_path, "core_vsp3": core,
            "mapped": report.get("mapped") or 0,
            "dropped": report.get("dropped") or [],
            "notes": report.get("notes") or []}
