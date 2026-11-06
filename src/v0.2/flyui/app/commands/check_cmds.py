"""校验命令（应用层）：完整校验、报告落盘、规则管理、MassProp 对照。

与 core_cmds 的分工：
- core_cmds.model.build 里跑的是**轻量校验**（几何量 + 规则 + 包围盒粗判），
  跟着每次重建走，毫秒级；
- 这里的 check.run 是**完整校验**（多出 DR-03 表面采样），由用户手动触发，
  异步执行、可取消，结果进 check_report.json。

两者都产出同一份 check_report 结构，只是 level 字段不同（full / light）。
上层（界面、M4 报告）不需要区分来源。

授权边界（FR-LIC-06 / AC-13）：校验是只读分析，不设 feature，
许可过期时依然能看自己算例的校验结果；真正受限的是 M4 的报告生成。
"""

from __future__ import annotations

import time

from app.commands.core_cmds import GEOM_ROLES, _ensure_ctx
from app.registry import Param, command
from core.check import is_stale, run_check, snapshot_hash, summary_line
from core.errors import CommandError
from core.geometry.massprop import mass_properties
from infra import check_repo
from infra.rules_repo import load_library, load_overrides, save_overrides

SAMPLING = 2000


def _library(ctx):
    """优先用装配时注入的规则库（测试可替换），否则现读文件（改了配置即时生效）。"""
    lib = (ctx.config or {}).get("rules")
    return lib if lib else load_library()


def _case_dir(ctx):
    case = _ensure_ctx(ctx)
    return getattr(case, "source_path", None)


# ---------------------------------------------------------------- 完整校验

def _check_worker(ctx, progress):
    """异步执行完整校验。在任务线程里跑，不得触碰 UI。"""
    _ensure_ctx(ctx)
    case = ctx.case
    t0 = time.time()
    base_rev = getattr(ctx, "base_revision", case.revision)

    progress(3, "生成几何")
    backend = (ctx.config or {}).get("geometry_backend")
    if backend is not None:
        meshes, stats = backend.build(case)
    else:
        from core.geometry.build import build_case
        meshes, stats = build_case(case)

    comps = [c for c in case.components if c.role in GEOM_ROLES]
    pairs = list(zip(comps, meshes))

    progress(20, "质量属性")
    # M3.5 起以 OpenVSP MassProp 为准；只有解析预览后端才回落到自研积分
    # （那是给没有 OpenVSP 的机器留的兜底，报告里会标 method）。
    mass = (stats or {}).get("mass")
    if not mass:
        mass = mass_properties(case, pairs)

    # 间距：有内核就用 ComputeMinClearanceDistance 逐对解析求解（误差为零），
    # 没有内核才退回表面采样（2000 点，带 ±xx mm 估算）。
    progress(28, "部件间距")
    distances = None
    if backend is not None and hasattr(backend, "clearance"):
        want = [(comps[i].id, comps[j].id)
                for i in range(len(comps)) for j in range(i + 1, len(comps))]
        try:
            distances, _m = backend.clearance(case, want)
        except Exception as e:                   # noqa: BLE001
            ctx.log("warn", "内核间距计算失败，退回表面采样：%s" % e)
            distances = None

    lib = _library(ctx)
    report = run_check(
        case, pairs, level="full", rules=lib.get("rules"),
        overrides=load_overrides(case.source_path),
        geometry_stats=stats, mass=mass,
        sampling=0 if distances else SAMPLING, distances=distances,
        now_iso=ctx.clock.now_iso() if ctx.clock else "",
        backend=getattr(backend, "name", "analytic-preview"),
        cancel=getattr(ctx, "cancel", None), progress=progress)

    if report is None:                  # 用户取消：保留上一次完整结果，不覆盖
        return None

    report["verification"] = "stale" if base_rev != case.revision else "current"
    report["elapsed_ms"] = round((time.time() - t0) * 1000.0, 1)
    report["ruleLibrary"] = {k: lib.get(k) for k in
                             ("id", "name", "disclaimer", "problems")}
    ctx.config["check_state"] = {"report": report, "at": report["generatedAt"]}
    ctx.emit("check.finished", {"revision": case.revision,
                                "counts": report["counts"],
                                "summary": summary_line(report)})
    ctx.log("info", "完整校验 " + summary_line(report))
    return report


@command("check.run", summary="完整校验（异步）", async_=True,
         returns={"task_id": str, "state": str})
def cmd_check_run(ctx):
    raise RuntimeError("异步命令由分发器处理，不会直接进入 handler")


@command("check.latest", summary="最近一次校验结果",
         returns={"report": dict, "stale": bool, "summary": str})
def cmd_check_latest(ctx):
    case = _ensure_ctx(ctx)
    st = (ctx.config or {}).get("check_state") or {}
    report = st.get("report")
    return {
        "report": report,
        "stale": is_stale(report, case) if report else True,
        "summary": summary_line(report),
        "generatedAt": st.get("at"),
        "modelHash": snapshot_hash(case),
    }


@command("check.writeReport", summary="写出 Check/check_report.json",
         params={"force": Param(bool, required=False, default=False,
                                desc="结果已过期时仍写出（会标注 stale）")},
         returns={"path": str, "generatedAt": str},
         errors=["E_STATE_CONFLICT", "E_IO"])
def cmd_check_write(ctx, force):
    case = _ensure_ctx(ctx)
    report = ((ctx.config or {}).get("check_state") or {}).get("report")
    if not report:
        raise CommandError("还没有校验结果", code="E_STATE_CONFLICT",
                           fix="先执行「完整校验」")
    if is_stale(report, case) and not force:
        raise CommandError("校验结果已过期（参数在校验后有改动）",
                           code="E_STATE_CONFLICT",
                           detail={"reportHash": report.get("modelHash"),
                                   "currentHash": snapshot_hash(case)},
                           fix="重新执行完整校验，或以 force 写出并标注已过期")
    path = check_repo.save(report, _case_dir(ctx))
    ctx.log("info", f"校验报告已写出：{path}")
    return {"path": path, "generatedAt": report.get("generatedAt")}


@command("check.loadReport", summary="读取已落盘的校验报告",
         returns={"report": dict, "stale": bool, "note": str})
def cmd_check_load(ctx):
    case = _ensure_ctx(ctx)
    report, note = check_repo.load(getattr(case, "source_path", None))
    return {"report": report,
            "stale": is_stale(report, case) if report else True,
            "note": note}


# ---------------------------------------------------------------- 规则库

def _merge_overrides(rules, overrides):
    out = []
    for r in rules:
        rec = dict(r)
        ov = (overrides or {}).get(rec["id"]) or {}
        if "min" in ov and ov["min"] is not None:
            rec["min"] = ov["min"]
        if "max" in ov and ov["max"] is not None:
            rec["max"] = ov["max"]
        rec["enabled"] = bool(ov.get("enabled", rec.get("enabled", True)))
        rec["overridden"] = bool(ov)
        out.append(rec)
    return out


@command("check.rules", summary="规则库清单（含生效阈值与依据）",
         returns={"library": dict, "rules": list, "overrides": dict})
def cmd_check_rules(ctx):
    lib = _library(ctx)
    case = ctx.case
    overrides = load_overrides(getattr(case, "source_path", None)) if case else {}
    return {
        "library": {k: lib.get(k) for k in
                    ("id", "name", "disclaimer", "problems", "source")},
        "rules": _merge_overrides(lib.get("rules") or [], overrides),
        "overrides": overrides,
    }


@command("check.setRule", summary="修改规则阈值或启停（写入算例 Check/rules_override.json）",
         params={"id": Param(str, required=True, desc="规则 id"),
                 "enabled": Param(bool, required=False, default=None, desc="是否启用"),
                 "min": Param(float, required=False, default=None, desc="下限"),
                 "max": Param(float, required=False, default=None, desc="上限")},
         returns={"id": str, "overrides": dict, "path": str},
         errors=["E_NOT_FOUND", "E_STATE_CONFLICT"])
def cmd_check_set_rule(ctx, id, enabled, min, max):
    case = _ensure_ctx(ctx)
    lib = _library(ctx)
    known = {r["id"]: r for r in lib.get("rules") or []}
    if id not in known:
        raise CommandError(f"规则 {id} 不存在", code="E_NOT_FOUND",
                           detail={"id": id}, fix="刷新规则清单后重试")
    # 区间规则要保证 min <= max，否则判定永远不成立、用户却看不出为什么
    rule = known[id]
    lo = min if min is not None else rule.get("min")
    hi = max if max is not None else rule.get("max")
    if lo is not None and hi is not None and float(lo) > float(hi):
        raise CommandError("下限不能大于上限", code="E_PARAM_RANGE",
                           detail={"min": lo, "max": hi}, fix="调整阈值后重试")

    overrides = load_overrides(getattr(case, "source_path", None))
    rec = overrides.setdefault(id, {})
    if enabled is not None:
        rec["enabled"] = bool(enabled)
    if min is not None:
        rec["min"] = float(min)
    if max is not None:
        rec["max"] = float(max)
    path = save_overrides(getattr(case, "source_path", None), overrides)
    ctx.log("info", f"规则 {id} 设置已更新")
    return {"id": id, "overrides": rec, "path": path}


# ---------------------------------------------------------------- MassProp 对照

def _massprop_worker(ctx, progress):
    """重新取一次内核质量属性（重建时已自动取过，这里用于"只刷质量"）。

    M3.5 起质量属性一律以 OpenVSP MassProp 为准，不再有自研对照版本：
    两套数不一致时无法判断谁对，而 OpenVSP 是唯一权威。原来的
    ACC-01「自研与内核偏差 ≤5%」随之取消，改成映射回归表（verify_mapping）。
    """
    _ensure_ctx(ctx)
    case = ctx.case
    backend = (ctx.config or {}).get("geometry_backend")
    if backend is None or not hasattr(backend, "mass_props"):
        raise CommandError("当前几何后端不支持 MassProp",
                           code="E_BACKEND_UNAVAILABLE",
                           detail={"backend": getattr(backend, "name", "analytic-preview")},
                           fix="切换到 OpenVSP 内核后端后重试")
    progress(20, "调用内核 MassProp")
    kernel = backend.mass_props(case)
    dom = kernel.get("domain") or {}
    if not dom:
        raise CommandError("内核没有返回质量属性",
                           code="E_KERNEL_BAD_RESULT",
                           fix="检查算例是否每个部件都有密度")
    progress(90, "汇总")
    state = {"mass": dom, "at": ctx.clock.now_iso() if ctx.clock else ""}
    ctx.config["mass_state"] = state
    ctx.emit("check.massprop", dom)
    ctx.log("info", "质量属性：%.1f kg，重心 %s" % (
        dom.get("total_mass_kg") or 0.0,
        ", ".join("%.2f" % v for v in (dom.get("cg") or [])) or "—"))
    return {"total_mass_kg": dom.get("total_mass_kg"),
            "total_volume_m3": dom.get("total_volume_m3"),
            "cg": dom.get("cg"),
            "inertia": dom.get("inertia"),
            "components": dom.get("components"),
            "method": dom.get("method"),
            "assumptions": dom.get("assumptions")}


@command("check.massprop", summary="重新计算质量属性（OpenVSP MassProp，异步）", async_=True,
         returns={"task_id": str, "state": str})
def cmd_check_massprop(ctx):
    raise RuntimeError("异步命令由分发器处理，不会直接进入 handler")


@command("check.masspropResult", summary="最近一次 MassProp 对照结果",
         returns={"compare": dict})
def cmd_check_massprop_result(ctx):
    return {"compare": (ctx.config or {}).get("massprop_state")}
