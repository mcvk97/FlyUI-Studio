"""校验报告持久化（基础设施层）。

落盘位置固定为算例目录下的 Check/check_report.json（FR-CHK-E2 / §7.3）。
写盘走"临时文件 → fsync → 原子替换"（NFR-06）：校验报告是报告生成阶段的
唯一数据来源，写坏一次就等于整份报告没数据。

读回时顺带做结构体检：旧版本报告（schemaVersion 不匹配）不当作可用数据，
宁可重算一次，也不要把结构不同的旧 JSON 塞进报告模板。
"""

from __future__ import annotations

import json
import os

from core.errors import CommandError

REPORT_DIR = "Check"
REPORT_FILE = "check_report.json"
SUPPORTED_SCHEMA = {"1.0"}


def report_path(case_dir):
    return os.path.join(case_dir, REPORT_DIR, REPORT_FILE)


def save(report, case_dir):
    if not case_dir:
        raise CommandError("尚未保存算例，校验结果无处可存", code="E_STATE_CONFLICT",
                           fix="先「另存为」到算例目录，再写校验报告")
    d = os.path.join(case_dir, REPORT_DIR)
    try:
        os.makedirs(d, exist_ok=True)
    except OSError as e:
        raise CommandError(f"无法创建目录：{e.strerror}", code="E_IO",
                           detail={"path": d}, fix="检查路径是否合法、是否有写权限")
    fp = os.path.join(d, REPORT_FILE)
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    tmp = fp + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, fp)
    except OSError as e:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise CommandError(f"校验报告写入失败：{e.strerror}", code="E_IO",
                           detail={"path": fp}, fix="检查磁盘空间与目录权限")
    return fp


def load(case_dir):
    """返回 (report, 说明)。没有报告或格式不支持时 report 为 None。"""
    if not case_dir:
        return None, "尚未打开算例"
    fp = report_path(case_dir)
    if not os.path.isfile(fp):
        return None, "该算例还没有校验报告"
    try:
        with open(fp, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        return None, f"校验报告已损坏：{type(e).__name__}"
    sv = str(data.get("schemaVersion", ""))
    if sv not in SUPPORTED_SCHEMA:
        return None, f"校验报告格式 v{sv} 不受支持，请重新校验"
    return data, ""


def exists(case_dir):
    return bool(case_dir) and os.path.isfile(report_path(case_dir))
