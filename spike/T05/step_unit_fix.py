# -*- coding: utf-8 -*-
"""OpenVSP 3.42.3 STEP 导出的单位后处理：
导出器固定声明 CONVERSION_BASED_UNIT('FOOT',#7)，若模型按米建模，
数值不变但被解读为英尺 -> CAD 里尺寸缩小 3.28 倍。此处把长度单位改为 SI 米。
"""
import os, sys, re

def fix(src, dst, unit="M"):
    raw = open(src, "rb").read()                      # 二进制读写，字节级保真
    old = b"CONVERSION_BASED_UNIT('FOOT',#7)"
    new = b"SI_UNIT($,.METRE.)" if unit == "M" else b"SI_UNIT(.MILLI.,.METRE.)"
    if old not in raw:
        print("!! 未找到单位声明，文件可能不是 FOOT 导出"); return False
    raw = raw.replace(old, new)
    open(dst, "wb").write(raw)
    print("written: %s (%d bytes, delta=%d)" % (dst, len(raw), len(raw) - len(open(src,'rb').read())))
    return True

def report(path):
    s = open(path, encoding="utf-8", errors="ignore").read()
    units = [l.strip() for l in s.splitlines() if "CONVERSION_BASED_UNIT" in l or "SI_UNIT" in l]
    print("  单位声明:", " | ".join(units[:3]))
    m = re.search(r"GLOBAL_UNIT_ASSIGNED_CONTEXT\(\(#(\d+),", s)
    if m:
        blk = re.search(r"#%s=\((.*?)\);" % m.group(1), s, re.S)
        if blk: print("  长度单位实体 #%s:" % m.group(1), " ".join(blk.group(1).split()))

if __name__ == "__main__":
    HERE = os.path.dirname(os.path.abspath(__file__))
    fix(os.path.join(HERE, "artifacts", "demo_aircraft.stp"),
        os.path.join(HERE, "artifacts", "demo_aircraft_metric.stp"), "M")
    print("--- 原始 ---"); report(os.path.join(HERE, "artifacts", "demo_aircraft.stp"))
    print("--- 修正后 ---"); report(os.path.join(HERE, "artifacts", "demo_aircraft_metric.stp"))
