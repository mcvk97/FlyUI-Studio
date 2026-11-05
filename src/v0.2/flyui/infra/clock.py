"""基础设施层：时钟。可注入，测试可冻结。"""

from __future__ import annotations

import datetime
import time


class SystemClock:
    def now_iso(self):
        return datetime.datetime.now().astimezone().isoformat(timespec="seconds")

    def now_ts(self):
        return time.time()


class FrozenClock:
    def __init__(self, iso="2026-11-03T12:00:00+08:00"):
        self._iso = iso
        self._ts = 0.0

    def now_iso(self):
        return self._iso

    def now_ts(self):
        return self._ts
