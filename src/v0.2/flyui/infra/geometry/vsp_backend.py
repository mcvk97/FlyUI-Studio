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

    def build(self, case):
        """case -> (meshes, stats)。失败抛 KernelError，由任务层转成中文提示。"""
        payload = self.sup.build(case.to_dict())
        meshes = self._to_meshes(case, payload)
        stats = self._to_stats(case, payload, meshes)
        self.last_diagnostics = {
            "param_missed": payload.get("param_missed") or {},
            "param_hits": payload.get("param_hits") or {},
            "restarts": self.sup.restarts,
        }
        return meshes, stats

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

    def mass_props(self, case):
        """跑内核 MassProp，供 ACC-01 与自研质量属性对照。

        密度按部件 id 传：两个短舱可以各自是不同材料，按角色传会互相覆盖。
        areal 模式（薄壁件）交给内核侧折算等效密度，这里只如实转达口径。
        """
        spec = {}
        for c in case.components:
            rho, _src = c.effective_density()
            areal, _asrc = c.effective_areal_mass()
            spec[c.id] = {"role": c.role, "density": rho,
                          "areal": areal if c.mass_mode == "areal" else None}
        payload = self.sup.mass_props(case.to_dict(), spec)
        payload["requested"] = spec
        return payload

    def shutdown(self):
        try:
            self.sup.stop()
        except Exception:                # noqa: BLE001
            pass
