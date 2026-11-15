"""验收脚本的公共前置。

2026-11-14 起软件**启动是空白画布**（用户要求：不保存就清空、每次打开都是白的），
而绝大多数验收看的是"参数 / 截面 / 质量 / 导出"这些能力，必须有部件在手。
这里统一补一架默认飞机，省得每个脚本各写一遍。
"""

from __future__ import annotations


def ensure_aircraft(win, eng, template="ga", name="验收机"):
    """算例里没有部件就建一架默认飞机（固定翼通用飞机）。返回 True = 新建了。

    调用方在新返回 True 时要么 `wait_build(app, win)`，要么 `pump(app, 1.5)`
    等重建落地——这里不掺和事件循环，避免和脚本自己的节奏打架。
    """
    case = getattr(eng, "case", None)
    if case is not None and case.components:
        return False
    r = eng.call("case.new", {"name": name, "template": template})
    if not r.get("ok"):
        raise SystemExit("建默认算例失败：%s" % (r.get("error") or {}))
    win._refresh_all()
    win._build()
    return True
