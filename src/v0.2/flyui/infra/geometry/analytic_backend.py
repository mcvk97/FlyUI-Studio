"""解析几何后端（基础设施层）。

把 M1 就有的 core.geometry.build 包成 GeometryBackend。
它的存在只有两个意义：
    1. 内核不可用时自动降级，界面不黑屏；
    2. 做后端的对照组——两种后端算出来的包络尺寸应该一致，
       不一致就说明参数映射有问题（这是本轮排查机身宽高时最有效的手段）。
"""

from __future__ import annotations

from core.geometry.build import build_case


class AnalyticGeometryBackend:
    name = "analytic-preview"

    def __init__(self, on_event=None):
        self._on_event = on_event or (lambda *a, **k: None)

    def available(self):
        return True

    def build(self, case, quality=None):
        # 解析预览后端没有 Tess 概念，quality 只对 OpenVSP 后端有效
        meshes, stats = build_case(case, quality=quality)
        stats = dict(stats)
        stats["backend"] = self.name
        stats["origin"] = "empirical_estimate"
        return meshes, stats
