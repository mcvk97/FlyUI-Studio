"""OpenVSP 几何后端（基础设施层）。

实现 core/ports.py 里的 GeometryBackend 协议，把「内核返回的网格」翻译成
领域层的 Mesh 对象。上层（命令层、视图层）完全看不出这两种后端的差别。

为什么不是把分析结果直接透传：
    领域层只认 Mesh（points/tris/role），不认 JSON、不认 OpenVSP 的术语。
    中间这一层转译如果省掉，以后换内核（比如加 OCCT 实体化）就要改到界面。
"""

from __future__ import annotations

from infra.kernel import protocol as P
from infra.kernel.client import KernelError, KernelSupervisor
from core.geometry.build import Mesh


def _density_source(comp):
    """部件密度的来源标记（manual / material / default）。

    取不到部件对象时退回 "kernel"——那种情况下密度是内核直接给的，
    界面不该冒充"基于默认密度"。
    """
    if comp is None:
        return "kernel"
    try:
        return comp.effective_density()[1]
    except Exception:                     # noqa: BLE001  展示字段不拖垮构建
        return "component"


class VspGeometryBackend:
    """name = 'openvsp'。可用性与连接状态都由 KernelSupervisor 兜住。"""

    name = "openvsp"

    def __init__(self, supervisor=None, on_event=None):
        self._on_event = on_event or (lambda *a, **k: None)
        self.sup = supervisor or KernelSupervisor(on_event=self._on_event)
        self.last_diagnostics = {}

    # ---------- 协议 ----------

    def available(self):
        """只做静态判断，不去启动进程——界面初始化时不该等内核。"""
        import os
        from infra.kernel.client import resolve_python, resolve_worker
        return os.path.isfile(resolve_python()) and os.path.isfile(resolve_worker())

    def warm_up(self):
        """显式预热。返回 (ok, 说明)；不会抛异常，供界面显示状态用。"""
        try:
            self.sup.ensure()
            info = self.sup.client.boot_info
            return True, "OpenVSP %s / Python %s" % (
                info.get("version", "?"), info.get("python", "?"))
        except KernelError as e:
            return False, "%s：%s" % (e.message, e.fix or "")

    # ---------- 构建 ----------

    def build(self, case, quality=None):
        """case -> (meshes, stats)。失败抛 KernelError，由任务层转成中文提示。"""
        payload = self.sup.build(case.to_dict(), self._density_spec(case),
                                 quality=quality)
        meshes = self._to_meshes(case, payload)
        stats = self._to_stats(case, payload, meshes)
        # 质量属性也由内核算：重建一次就有，不必再单独跑一趟
        stats["mass"] = self._to_mass(case, payload.get("mass"))
        # 几何量回读：内核算出的展长/面积/MAC，与界面设定值并列给用户核对。
        # 只读不写，解析后端没有这项，界面按"无数据"处理即可。
        stats["readback"] = payload.get("readback") or {}
        # 参数落地自检：哪些键写进去了但内核没认（False）。界面上如实展示，
        # 这是"M3.5 映射对齐"之后唯一能持续暴露映射回归的入口。
        stats["param_missed"] = payload.get("param_missed") or {}

        self.last_diagnostics = {
            "param_missed": payload.get("param_missed") or {},
            "param_hits": payload.get("param_hits") or {},
            "restarts": self.sup.restarts,
        }
        return meshes, stats

    # ---------- 密度 ----------

    def _density_spec(self, case):
        """{component_id: {role, density, areal}}。

        按 id 不按 role：两个短舱可以各自是不同材料，按角色传会互相覆盖。
        areal 模式（薄壁件）交给内核侧折算等效密度。
        """
        spec = {}
        for c in case.components:
            rho, _src = c.effective_density()
            areal, _asrc = c.effective_areal_mass()
            spec[c.id] = {"role": c.role, "density": rho,
                          "areal": areal if c.mass_mode == "areal" else None}
        return spec

    def _to_mass(self, case, raw):
        """把内核 MassProp 结果翻成领域层的质量属性结构。

        与自研版本同构（total_mass_kg / cg / inertia / components / assumptions），
        上层（check、界面、报告）不需要分支。差别只有 `method`：
        内核给的是 OpenVSP 的解析积分，自研给的是三角网格四面体分解。
        """
        if not raw:
            return None
        by_id = {c.id: c for c in case.components}
        rows = []
        total = float(raw.get("total_mass_kg") or 0.0)
        dens = {d.get("id"): d for d in (raw.get("densities") or [])}
        for item in raw.get("per_comp") or []:
            comp = by_id.get(item.get("id"))
            cg = item.get("cg")
            mass = item.get("mass_kg") or 0.0
            d = dens.get(item.get("id")) or {}
            rows.append({
                "id": item.get("id"),
                "name": comp.name if comp else item.get("name"),
                "role": comp.role if comp else None,
                "material": (comp.material or "") if comp else "",
                "material_default": not bool(comp.material) if comp else True,
                "density": d.get("density"),
                "density_unit": "kg/m³",
                # 来源要如实：manual / material / default 三态由领域层判定。
                # 以前统一写 "component"，报告里就只能显示"部件设定"，
                # 用户看不出这个密度是材料库给的还是模板默认的。
                "density_source": _density_source(comp),
                "mass_mode": comp.mass_mode if comp else "solid",
                "volume_m3": round(item.get("volume_m3") or 0.0, 4),
                # 薄壁件的质量由"面质量 × 湿面积"直接给出，面积也要带上来，
                # 否则界面只能显示体积、用户没法核这个数是怎么来的
                "area_m2": (round(item["area_m2"], 4)
                            if item.get("area_m2") else None),
                "mass_from": item.get("mass_from"),
                "mass_kg": round(mass, 3),
                "cg": [round(v, 4) for v in cg] if cg else None,
                "share": round(mass / total * 100.0, 1) if total > 0 else 0.0,
                "inertia": item.get("inertia") or {},
            })

        default_density = [r["name"] for r, d in
                           ((r, dens.get(r["id"]) or {}) for r in rows)
                           if not d]
        raw_cg = raw.get("cg")
        return {
            "total_mass_kg": round(total, 3),
            "total_volume_m3": round(float(raw.get("total_volume_m3") or 0.0), 4),
            # OpenVSP 3.42.3 的 MassProp 有 Total_CG 键但结果为空，
            # 这里如实给 None，绝不用 [0,0,0] 冒充"重心在原点"。
            "cg": [round(v, 4) for v in raw_cg] if raw_cg else None,
            "inertia": {k: raw.get("inertia", {}).get(k) for k in ("Ixx", "Iyy", "Izz")},
            "based_on_default_density": bool(default_density),
            "unreliable_volume": [],
            "components": rows,
            "method": raw.get("method") or "openvsp-massprop",
            "assumptions": [
                "质量、体积、惯量由 OpenVSP MassProp 计算（与几何同一模型）",
                "均质假设：每件一个密度，不含内部结构、设备、燃油与载荷",
                "薄壁件（单位面积质量口径）的质量 = 面质量 × CompGeom 湿面积；"
                "螺旋桨这类开放曲面 MassProp 只给单片体积，故一律走面积口径",
                "薄壁件惯量仍来自 MassProp（等效密度），分布为近似值",
                "OpenVSP 3.42.3 不输出全机重心与逐件重心，报告里该项留空",
            ],
        }

    # ---------- 转译 ----------

    def _to_meshes(self, case, payload):
        by_id = {c.id: c for c in case.components}
        out = []
        for item in payload.get("components") or []:
            comp = by_id.get(item.get("id"))
            if comp is None:
                continue
            pts = item.get("points") or []
            bbox = item.get("bbox") or [0.0] * 6
            origin = ((bbox[0] + bbox[3]) / 2.0,
                      (bbox[1] + bbox[4]) / 2.0,
                      (bbox[2] + bbox[5]) / 2.0)
            m = Mesh(comp.name or comp.role, origin)
            m.role = comp.role
            m.points = list(pts)
            m.tris = list(item.get("tris") or [])
            out.append(m)
        return out

    def _to_stats(self, case, payload, meshes):
        """把内核结果并进领域层的摘要结构。

        关键：wet_area_m2 / wet_volume 用 OpenVSP 的 CompGeom 权威值**覆盖**网格累加值。
        三角网格面积是折面近似，比真实曲面小；界面显示的必须是工程值。
        triangles 与 envelope 仍由网格算，保持与解析后端完全同构，界面无需分支。
        """
        from core.geometry.build import summarize

        raw = payload.get("stats") or {}
        stats = summarize(meshes)

        area = raw.get("wet_area")
        vol = raw.get("wet_volume")
        if isinstance(area, (int, float)) and area > 0:
            stats["wet_area_m2"] = round(float(area), 4)
        if isinstance(vol, (int, float)) and vol > 0:
            stats["wet_volume_m3"] = round(float(vol), 4)

        stats["backend"] = "openvsp"
        stats["origin"] = "software_computed"
        stats["components"] = len(meshes)
        stats["comp_names"] = raw.get("comp_names") or []
        # 逐件权威值：metrics 用它做单件闭合性对照（整机合计会掩盖单件异常）
        stats["per_comp"] = raw.get("per_comp") or []
        return stats

    def clearance(self, case, pairs):
        """逐对最小间距。pairs: [(idA, idB)] -> ({(a,b): 距离}, method)。

        距离为 0 表示表面接触或交叠（OpenVSP 不给负值，也判不了深浅）。
        """
        payload = self.sup.clearance(case.to_dict(), pairs)
        out = {}
        for row in payload.get("pairs") or []:
            out[(row.get("a"), row.get("b"))] = row.get("min_distance_m")
        return out, payload.get("method") or "openvsp-clearance"

    def mass_props(self, case):
        """单独跑一次内核 MassProp（对照与诊断用；重建已自动包含）。

        密度按部件 id 传：两个短舱可以各自是不同材料，按角色传会互相覆盖。
        areal 模式（薄壁件）交给内核侧折算等效密度，这里只如实转达口径。
        """
        spec = self._density_spec(case)
        payload = self.sup.mass_props(case.to_dict(), spec)
        payload["domain"] = self._to_mass(case, payload)
        return payload

    def export_vsp3(self, case, path):
        """整机 → .vsp3（派生物）。返回内核给的落盘信息。"""
        return self.sup.export_vsp(case.to_dict(), path,
                                   densities=self._density_spec(case))

    def import_vsp3(self, path):
        """读 .vsp3 → 中性几何描述。映射成参数模型是上层的事。"""
        return self.sup.import_vsp(path)

    def measure_vsp3(self, path, keep=None):
        """读 .vsp3 → 逐件体积。模板/素材"像不像"的基准量，只有内核算得出。"""
        return self.sup.measure_vsp(path, keep=keep)

    def shutdown(self):
        try:
            self.sup.stop()
        except Exception:                # noqa: BLE001
            pass
