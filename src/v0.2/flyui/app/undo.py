"""撤销/重做栈（应用层，快照式）。

为什么用整份 case 快照而不是增量 diff：
- 一次参数修改最多带上几条联动，快照成本是几 KB，50 步也只有几百 KB；
- diff 一旦写漏一个字段（比如连接清单、质量属性），撤销后就会出现
  "参数回去了但质量没回去"的错位，这类 bug 极难复现。
宁可多占几百 KB，也不要一个会算错的撤销。
"""

from __future__ import annotations


class UndoStack:
    def __init__(self, limit=50):
        self.limit = limit
        self._undo = []      # [(snapshot, label)]
        self._redo = []

    def _trim(self):
        if len(self._undo) > self.limit:
            del self._undo[0:len(self._undo) - self.limit]

    def push(self, snapshot, label=""):
        """记录一次"修改前"的状态。调用方负责只在修改成功时调用。"""
        self._undo.append((snapshot, label))
        self._redo.clear()          # 新的修改让重做链失效（标准行为）
        self._trim()

    def undo(self, current_snapshot):
        if not self._undo:
            return None
        snap, label = self._undo.pop()
        self._redo.append((current_snapshot, label))
        return snap, label

    def redo(self, current_snapshot):
        if not self._redo:
            return None
        snap, label = self._redo.pop()
        self._undo.append((current_snapshot, label))
        self._trim()
        return snap, label

    # ---------- 查询 ----------

    def can_undo(self):
        return bool(self._undo)

    def can_redo(self):
        return bool(self._redo)

    def labels(self):
        return {"undo": self._undo[-1][1] if self._undo else None,
                "redo": self._redo[-1][1] if self._redo else None,
                "undo_depth": len(self._undo),
                "redo_depth": len(self._redo)}

    def clear(self):
        self._undo.clear()
        self._redo.clear()
