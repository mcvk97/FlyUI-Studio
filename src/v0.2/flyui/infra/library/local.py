"""基础设施层：外部 vsp3 素材库（索引式实现）。

与 `assets/library/README.md` 那套"复制入库"不同：这里**不动用户文件**，
只记路径与元信息缓存。

- 好处：素材改了、换了，库页立刻反映；用户不必维护第二份副本。
- 代价：文件被搬走后条目失效（置灰并标"文件已不在"），不静默消失。

索引缓存放用户目录而不是算例目录：模型库是**跨算例的用户资产**，
跟着某一个算例走没有意义。
"""

from __future__ import annotations

import hashlib
import json
import os
import time

LIB_VERSION = 1
# 扫描深度：多数人的素材是「素材根/机型/vsp3」两级，三层足够，
# 再深就会在指向 D:\ 这种目录时把整个盘扫一遍
MAX_DEPTH = 3
_SKIP_DIRS = {"$recycle.bin", "system volume information", "__pycache__",
              ".git", "node_modules"}


def default_library_path():
    """库配置位置。`FLYUI_LIBRARY` 可覆盖——验收与截图脚本要用临时库，
    不能改写用户真实的模型库目录列表。"""
    env = os.environ.get("FLYUI_LIBRARY")
    if env:
        return env
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "FlyUI Studio", "library.json")


def item_id(path):
    """素材 id：路径哈希。路径不变 id 就稳定，改名等于换一份素材。"""
    key = os.path.normcase(os.path.abspath(path)).encode("utf-8")
    return "m" + hashlib.sha1(key).hexdigest()[:11]


class LocalModelLibrary:
    """AssetPort 的本地实现（索引式）。"""

    def __init__(self, path=None, backend=None, clock=None):
        self.path = path or default_library_path()
        self.backend = backend
        self.clock = clock
        self._data = None

    # ---------- 配置读写 ----------

    def _load(self):
        if self._data is not None:
            return self._data
        data = None
        if os.path.isfile(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, json.JSONDecodeError):
                data = None
        if not isinstance(data, dict):
            data = {}
        data.setdefault("version", LIB_VERSION)
        data.setdefault("dirs", [])
        data.setdefault("index", {})
        data["dirs"] = [d for d in data["dirs"] if isinstance(d, str)]
        if not isinstance(data["index"], dict):
            data["index"] = {}
        self._data = data
        return data

    def _save(self):
        data = self._load()
        d = os.path.dirname(self.path)
        try:
            os.makedirs(d, exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except OSError:
            # 库配置写不进去不该让整个界面不可用：本次会话照常内存使用
            pass

    # ---------- 目录管理 ----------

    def dirs(self):
        return list(self._load()["dirs"])

    def add_dir(self, path):
        p = os.path.abspath(path)
        data = self._load()
        if p in data["dirs"]:
            return {"added": False, "dirs": list(data["dirs"]),
                    "reason": "这个目录已经在库里了"}
        if not os.path.isdir(p):
            return {"added": False, "dirs": list(data["dirs"]),
                    "reason": "目录不存在：%s" % p}
        data["dirs"].append(p)
        self._save()
        return {"added": True, "dirs": list(data["dirs"]), "reason": ""}

    def remove_dir(self, path):
        """移出库：只去掉索引，不删用户文件。"""
        p = os.path.abspath(path)
        data = self._load()
        before = len(data["dirs"])
        data["dirs"] = [d for d in data["dirs"] if os.path.abspath(d) != p]
        if len(data["dirs"]) == before:
            return {"removed": False, "dirs": list(data["dirs"])}
        self._save()
        return {"removed": True, "dirs": list(data["dirs"])}

    # ---------- 扫描 ----------

    def _walk(self, root, errors):
        if not os.path.isdir(root):
            errors.append({"dir": root, "reason": "目录不存在或不可访问"})
            return
        root_depth = root.rstrip("\\/").count(os.sep)
        for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: None):
            depth = dirpath.rstrip("\\/").count(os.sep) - root_depth
            if depth >= MAX_DEPTH:
                dirnames[:] = []
            else:
                dirnames[:] = [d for d in dirnames
                               if not d.startswith(".") and d.lower() not in _SKIP_DIRS]
            for fn in filenames:
                if fn.lower().endswith(".vsp3") and not fn.startswith("."):
                    yield os.path.join(dirpath, fn)

    def scan(self, query="", use_cache=True):
        """列素材。只读 stat，不反解——反解要起内核，等它扫完目录就没法用了。"""
        data = self._load()
        q = (query or "").strip().lower()
        items, errors = [], []
        for root in data["dirs"]:
            for p in self._walk(root, errors):
                try:
                    st = os.stat(p)
                except OSError as e:
                    errors.append({"dir": os.path.dirname(p),
                                   "reason": "读取失败：%s" % e.strerror})
                    continue
                iid = item_id(p)
                name = os.path.splitext(os.path.basename(p))[0]
                if q and q not in name.lower() and q not in p.lower():
                    continue
                cached = data["index"].get(iid) if use_cache else None
                fresh = bool(cached) and cached.get("size") == st.st_size \
                    and abs((cached.get("mtime") or 0) - st.st_mtime) < 1e-3
                items.append({
                    "id": iid, "name": name, "path": p, "dir": root,
                    "size": st.st_size, "mtime": st.st_mtime,
                    "summary": (cached or {}).get("summary") if fresh else None,
                    "geoms": (cached or {}).get("geoms") if fresh else None,
                    "indexed": fresh,
                    "stale": bool(cached) and not fresh,
                })
        items.sort(key=lambda x: (x["dir"], x["name"].lower()))
        return {"items": items, "dirs": list(data["dirs"]), "errors": errors,
                "scanned": len(items)}

    # ---------- 详情（反解 + 缓存） ----------

    def inspect(self, iid, path=None):
        """反解一份素材并写缓存。

        `path` 由界面从当前列表行带过来：只凭 id（路径哈希）反查要重扫整库，
        点一行就卡一次，完全没必要。
        """
        item = None
        if path and os.path.isfile(path):
            item = {"id": iid, "path": os.path.abspath(path),
                    "name": os.path.splitext(os.path.basename(path))[0]}
        if item is None:
            item = self._find(iid)
        if item is None:
            return None
        data = self._load()
        cached = data["index"].get(iid) or {}
        try:
            st = os.stat(item["path"])
        except OSError as e:
            return {"id": iid, "path": item["path"], "error": "文件已不在：%s"
                    % e.strerror, "stale": True}
        if cached.get("size") == st.st_size and \
                abs((cached.get("mtime") or 0) - st.st_mtime) < 1e-3:
            out = dict(cached)
            out.update({"id": iid, "path": item["path"], "cached": True})
            return out

        info = self._describe(item["path"])
        info.update({"id": iid, "path": item["path"], "size": st.st_size,
                     "mtime": st.st_mtime, "cached": False,
                     "checked_at": (self.clock.now_iso() if self.clock else
                                    time.strftime("%Y-%m-%dT%H:%M:%S"))})
        # 缓存里必须留 path：文件被搬走后全靠它报"文件已不在"
        data["index"][iid] = {k: v for k, v in info.items() if k != "cached"}
        self._save()
        return info

    def _describe(self, path):
        """反解一份 vsp3 的关键信息。失败不抛：库页上单独标注，不影响整表。"""
        if self.backend is None or not hasattr(self.backend, "import_vsp3"):
            return {"error": "当前几何后端不能解析 .vsp3（analytic 调试后端）"}
        try:
            raw = self.backend.import_vsp3(path)
        except Exception as e:                    # noqa: BLE001
            return {"error": "无法解析：%s" % str(e)[:120]}
        if not raw.get("count"):
            return {"error": "文件里没有可用几何"}
        out = {"geoms": raw.get("count"), "roles": {}, "summary": ""}
        for g in raw.get("geoms") or []:
            t = (g.get("type") or "").lower()
            role = {"fuselage": "机身", "wing": "翼面", "pod": "短舱",
                    "prop": "螺旋桨"}.get(t, t or "未知")
            out["roles"][role] = out["roles"].get(role, 0) + 1
        # 尺寸从反解后的参数模型取，比直接读 parm 更稳（口径与导入一致）
        try:
            from core.model.vsp3_map import map_descriptor
            case, _report = map_descriptor(raw)
            fus = next((c for c in case.components if c.role == "fuselage"), None)
            wing = next((c for c in case.components if c.role == "main_wing"), None)
            if fus is not None:
                out["length_m"] = float(fus.params.get("length") or 0) or None
            if wing is not None:
                out["span_m"] = float(wing.params.get("span") or 0) or None
            out["summary"] = " · ".join(
                "%s×%d" % (k, v) for k, v in out["roles"].items())
        except Exception as e:                    # noqa: BLE001
            out["error"] = "参数映射失败：%s" % str(e)[:120]
        return out

    # ---------- 查询 ----------

    def item(self, iid):
        return self._find(iid)

    def _find(self, iid):
        data = self._load()
        hit = data["index"].get(iid)
        if hit and hit.get("path") and os.path.isfile(hit["path"]):
            return {"id": iid, "path": hit["path"],
                    "name": os.path.splitext(os.path.basename(hit["path"]))[0]}
        for root in data["dirs"]:
            for p in self._walk(root, []):
                if item_id(p) == iid:
                    return {"id": iid, "path": p,
                            "name": os.path.splitext(os.path.basename(p))[0]}
        # 缓存里记过路径但文件已经没了：仍返回条目，让上层能报"文件已不在"
        if hit and hit.get("path"):
            return {"id": iid, "path": hit["path"],
                    "name": os.path.splitext(os.path.basename(hit["path"]))[0]}
        return None
