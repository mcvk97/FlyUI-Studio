"""基础设施层：算例持久化（原子写 + 备份 + 恢复）。

写流程（架构 §7.3）：
  case.json.tmp → fsync → 备份 case.json 为 case.json.bak → os.replace 原子替换
断电不会出现半个文件；解析失败可从 .bak 恢复且原始坏文件保留为 case.json.corrupt。
"""

from __future__ import annotations

import json
import os
import shutil

from core.errors import CommandError
from core.model.case import Case

CASE_FILE = "case.json"
BAK_FILE = "case.json.bak"
TMP_FILE = "case.json.tmp"
CORRUPT_FILE = "case.json.corrupt"


def _case_path(path):
    p = os.path.abspath(path)
    if os.path.isdir(p) or not p.lower().endswith(".json"):
        return os.path.join(p, CASE_FILE)
    return p


class JsonCaseRepository:
    """CaseRepository 端口实现。"""

    def __init__(self, clock=None):
        self.clock = clock

    # ---------- 读 ----------

    def load(self, path):
        fp = _case_path(path)
        data = self._read(fp)
        if not isinstance(data, dict) or "model" not in data:
            # 用户完全可能把一个普通 .json 拖进来：这不是"损坏"，
            # 而是选错了文件，提示要说清是选错了而不是文件坏了。
            raise CommandError(
                f"这不是 FlyUI 算例文件：{os.path.basename(fp)}",
                code="E_IO", detail={"path": fp, "kind": "not_case"},
                fix="选择算例目录下的 case.json，或改用「导入 OpenVSP 工程」")
        case = Case.from_dict(data)
        case.source_path = os.path.dirname(fp)
        case.saved_revision = case.revision
        case.mark_baseline()
        return case

    def _read(self, fp):
        if not os.path.exists(fp):
            raise CommandError(f"文件不存在：{fp}", code="E_IO",
                               detail={"path": fp, "kind": "missing"},
                               fix="确认路径拼写，或新建算例")
        try:
            with open(fp, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            # kind=corrupt 是"文件在、但内容坏了"，只有这种才该走 .bak 恢复；
            # 选错文件（普通 JSON）不能也去恢复，否则用户看到的是
            # "没有可用的备份文件"，完全答非所问。
            raise CommandError(f"算例文件已损坏：{os.path.basename(fp)}",
                               code="E_IO",
                               detail={"path": fp, "reason": str(e), "kind": "corrupt"},
                               fix="可用“从备份恢复”找回上一次保存的内容")
        except OSError as e:
            raise CommandError(f"无法读取文件：{e.strerror}", code="E_IO",
                               detail={"path": fp}, fix="检查文件是否被占用或权限不足")

    def recover(self, path):
        """从 .bak 恢复；坏文件保留为 .corrupt 以便事后分析。"""
        fp = _case_path(path)
        bak = fp + ".bak"
        if not os.path.exists(bak):
            raise CommandError("没有可用的备份文件", code="E_IO",
                               detail={"path": fp}, fix="该算例无法自动恢复，请手工检查")
        data = self._read(bak)
        if os.path.exists(fp):
            try:
                shutil.copy2(fp, fp + ".corrupt")
            except OSError:
                pass
        case = Case.from_dict(data)
        case.source_path = os.path.dirname(fp)
        case.saved_revision = case.revision
        case.mark_baseline()
        self.save(case, case.source_path)
        return case

    # ---------- 写 ----------

    def save(self, case, path):
        fp = _case_path(path)
        d = os.path.dirname(fp)
        try:
            os.makedirs(d, exist_ok=True)
        except OSError as e:
            raise CommandError(f"无法创建目录：{e.strerror}", code="E_IO",
                               detail={"path": d}, fix="检查路径是否合法、是否有写权限")

        if self.clock is not None:
            case.updated_at = self.clock.now_iso()

        payload = json.dumps(case.to_dict(), ensure_ascii=False, indent=2)
        tmp = fp + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            if os.path.exists(fp):
                shutil.copyfile(fp, fp + ".bak")
            os.replace(tmp, fp)
        except OSError as e:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            raise CommandError(f"保存失败：{e.strerror}", code="E_IO",
                               detail={"path": fp}, fix="检查磁盘空间与目录权限")
        case.source_path = d

    def has_tmp(self, path):
        return os.path.exists(_case_path(path) + ".tmp")
