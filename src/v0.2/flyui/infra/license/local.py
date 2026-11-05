"""许可端口实现（基础设施层）。

首版范围（Q-15 选 A / Q-16 选 A）：只做**骨架**——
状态读取、功能开关、台账，不做 Ed25519 验签、不做设备指纹、不做在线校验
（这些是 V1.1 的 FR-LIC-04/06/07/08）。

因此本模块的能力边界必须写清楚：
- 能：识别"无许可文件（全功能）"、"结构损坏（只读）"、"过期（只读）"；
- 不能：区分"原样许可"与"被改过 payload 的许可"——没有验签就没有这个判断力。
这条限制已写进 docs/M2_参数化_20261104.md 与规划台的已知问题。
"""

from __future__ import annotations

import datetime
import json
import os

from core.ports import LicenseState

FEATURE_LABELS = {
    "model_edit": "模型编辑",
    "report": "报告生成",
    "export": "导出",
}


def _today():
    return datetime.date.today()


class AlwaysAllowLicense:
    """单测与无界面模式用：不出任何判定，恒为全功能。"""

    def __init__(self, note="未启用授权（AlwaysAllow）"):
        self._state = LicenseState(status="missing", unrestricted=True,
                                   source="always-allow", note=note)

    def state(self):
        return self._state

    def check(self, feature):
        return True

    def explain(self, feature):
        return f"当前版本未启用授权限制，{FEATURE_LABELS.get(feature, feature)}可用。"


class LocalLicenseFile:
    """本地 license.json 读取器（仅验结构，不验签）。"""

    def __init__(self, path=None, clock=None):
        self.path = path or os.environ.get("FLYUI_LICENSE") or ""
        self._clock = clock
        self._state = None

    # ---------- 读取 ----------

    def state(self):
        if self._state is None:
            self._state = self._read()
        return self._state

    def _read(self):
        if not self.path or not os.path.exists(self.path):
            # FR-LIC-03：没有许可文件不是错误，按全功能启动
            return LicenseState(status="missing", unrestricted=True,
                               source=self.path or "(未指定)",
                               note="未找到许可文件，按全功能运行")
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
            return LicenseState(status="invalid", unrestricted=False,
                               source=self.path,
                               note=f"许可文件无法解析：{type(e).__name__}")
        payload = raw.get("payload") if isinstance(raw, dict) else None
        if not isinstance(payload, dict):
            return LicenseState(status="invalid", unrestricted=False,
                               source=self.path, note="许可文件缺少 payload")
        if raw.get("signature"):
            note = "签名未校验（首版仅骨架）"
        else:
            note = "无签名字段"
        expires = payload.get("expires")
        if expires:
            try:
                d = datetime.date.fromisoformat(str(expires)[:10])
            except ValueError:
                return LicenseState(status="invalid", unrestricted=False,
                                    source=self.path, note=f"到期日格式错误：{expires}")
            today = self._clock.today() if hasattr(self._clock, "today") else _today()
            if d < today:
                return LicenseState(status="readonly", unrestricted=False,
                                    features=frozenset(payload.get("features") or ()),
                                    expires=str(expires), source=self.path,
                                    note=f"已过期（{expires}），转只读")
        features = payload.get("features")
        if features is None:
            return LicenseState(status="full", unrestricted=True,
                                expires=str(expires) if expires else None,
                                source=self.path, note=note)
        return LicenseState(status="full", unrestricted=False,
                            features=frozenset(str(x) for x in features),
                            expires=str(expires) if expires else None,
                            source=self.path, note=note)

    # ---------- 判定 ----------

    def check(self, feature):
        return self.state().allows(feature)

    def explain(self, feature):
        st = self.state()
        label = FEATURE_LABELS.get(feature, feature)
        if st.allows(feature):
            return f"{label}可用（{st.note or st.status}）"
        return (f"{label}需要授权，当前状态为{st.status}"
                f"{('：' + st.note) if st.note else ''}")


def make_license(path=None, clock=None, always_allow=False):
    """装配入口：显式 always_allow 或没有配置路径时用 AlwaysAllow。"""
    if always_allow:
        return AlwaysAllowLicense()
    return LocalLicenseFile(path, clock=clock)
