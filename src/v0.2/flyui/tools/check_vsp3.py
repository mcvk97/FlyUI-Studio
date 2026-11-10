# -*- coding: utf-8 -*-
"""单个 .vsp3 体检：它到底能不能被 OpenVSP 打开？

用法：
    python tools\\check_vsp3.py "D:\\某处\\model.vsp3"

回答四个问题：
    1. 文件本身完整吗（大小、是否 XML、Vsp_Geometry、Version）
    2. OpenVSP 内核能读回来吗（ReadVSPFile + Update + geom 数）
    3. 读回来有几何吗（包围盒、湿面积/体积——不是"打开了但是空模型"）
    4. FlyUI 能反解成部件树吗（映射结果与丢弃/降级项）

现场排查用：把输出贴回来就能定位是"文件坏了"、"路径/权限问题"还是"版本太老读不了"。
"""

from __future__ import annotations

import io
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from app.engine import Engine  # noqa: E402


def head_of(path, n=64):
    with io.open(path, "rb") as fh:
        return fh.read(n)


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 1
    path = os.path.abspath(argv[1])
    print("=" * 66)
    print("文件：%s" % path)
    if not os.path.isfile(path):
        print("!! 文件不存在（或不是文件）——这就是「打不开」的最常见原因")
        return 1
    size = os.path.getsize(path)
    print("大小：%s 字节（%.1f KB）" % (size, size / 1024.0))
    if size == 0:
        print("!! 0 字节：导出没写完，或写的时候进程/磁盘出错")
        return 1

    head = head_of(path, 200)
    print("开头：%r" % head[:60])
    if not head.lstrip().startswith(b"<?xml"):
        print("!! 不是 XML：可能被存成了文本/被其它程序改过")
        return 1

    # 纯文本层信息：不依赖 OpenVSP
    raw = io.open(path, "rb").read()
    txt = raw.decode("utf-8", "replace")
    ver = re.search(r"<Version>(\d+)</Version>", txt)
    names = re.findall(r"<Name>([^<]*)</Name>", txt)
    print("VSP 文件格式版本：%s" % (ver.group(1) if ver else "缺 <Version>"))
    print("Geom 数（文本层）：%d" % len(re.findall(r"\n    <Geom>", txt)))
    print("MeshGeom 残留：%d" % txt.count("<MeshGeom>"))
    print("尾部完整：%s" % ("是" if txt.rstrip().endswith("</Vsp_Geometry>") else "**否（文件被截断）**"))
    if len(names) > 12:
        names = names[:12] + ["…"]
    print("名字样本：%s" % "、".join(names))

    # 交给 OpenVSP 真读一遍
    eng = Engine()
    try:
        backend = eng.geometry
        if not hasattr(backend, "import_vsp3"):
            print("!! 当前后端不支持读取 vsp3")
            return 1
        info = backend.import_vsp3(path)
        geoms = info.get("geoms") or []
        print("-" * 66)
        print("OpenVSP 回读：成功，geom 数 = %d" % (info.get("count") or 0))
        for g in geoms:
            xs = len(g.get("xsecs") or [])
            print("  #%d %-16s type=%-10s 截面=%-3d 显示=%s" % (
                g.get("index"), g.get("name") or "-", g.get("type") or "?", xs,
                "Shown" if g.get("shown", True) else "**No Show**"))

        # 有几何吗：用一次重建后的统计判断（不是"打开了但空的"）
        r = eng.call("import.vsp3", {"path": path})
        if not r["ok"]:
            print("!! FlyUI 反解失败：%s" % (r["error"].get("message")))
            return 1
        res = r["result"]
        print("-" * 66)
        print("FlyUI 反解：%d 个部件（映射 %s，丢弃 %s）" % (
            res.get("components"), res.get("mapped"), res.get("dropped") or 0))
        for n in (res.get("notes") or []):
            print("  降级：%s" % n)
        for d in (res.get("dropped") or []):
            print("  丢弃：%s" % d)

        b = eng.build_sync(120)
        if b["ok"]:
            env = b["task"]["result"]["stats"].get("envelope") or {}
            mass = (b["task"]["result"].get("mass") or {}).get("total_mass_kg") or 0
            print("-" * 66)
            print("几何实测：长 %.2f m · 展 %.2f m · 高 %.2f m · 质量 %.0f kg" % (
                env.get("length", 0), env.get("span", 0), env.get("height", 0), mass))
            ok = env.get("length", 0) > 0.01
            print("\n结论：%s" % ("文件完好，OpenVSP 能正常打开且有几何"
                                 if ok else "能读但几何为空——检查 vsp3 里是否只有空 geom"))
            return 0 if ok else 2
        print("!! 反解后重建失败：%s" % (b.get("task") or {}).get("error"))
        return 2
    except Exception as e:              # noqa: BLE001
        print("!! OpenVSP 读取异常：%s: %s" % (type(e).__name__, e))
        print("   常见原因：文件被截断、OpenVSP 版本低于文件格式版本、路径权限不足")
        return 1
    finally:
        try:
            eng.shutdown()
        except Exception:               # noqa: BLE001
            pass


if __name__ == "__main__":
    sys.exit(main(sys.argv))
