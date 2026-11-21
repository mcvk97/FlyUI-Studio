"""内置模型模板（领域层）。

用户 2026-11-14 提供的 5 份整理模型（737-800 / F-16 / JOBY S4 / S-97 / NASA 倾转翼），
每份配一张 `template.json`：单位、部件映射表、改名、跳过清单。

**为什么模板要人工核过，而不是全靠自动反解**：

- 单位：vsp3 不存模型单位，737/F-16 按英尺建模、S-97 按米，混在一起差 3.28 倍；
- 角色：737 的 `Vert` 其实是平尾、`Horz` 是垂尾（靠 X_Rotation=90 判），
  倾斜翼模型有 22 件"机身"其实是电机/油箱整流罩；
- 取舍：`Stack`/`Custom`/`Blank`/`Human`/`Ellipsoid` 这些类型 FlyUI 建不出来，
  必须显式跳过并告诉用户跳过了什么，而不是让它变成"机身 3/4/5…"。

模板是**只读**的内置资产：用户以它新建算例后，改的是算例自己的 case.json，
不会回写模板（否则第二个用户拿到的"737 模板"就变成别人改过的样子了）。
"""

from __future__ import annotations

import json
import os

from core.errors import CommandError

PKG_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TEMPLATE_DIR = os.path.join(PKG_ROOT, "assets", "templates")


def template_dir():
    """内置模型目录。`FLYUI_TEMPLATES` 可覆盖——验收要能用临时目录，
    不能拿用户真实的模型集做破坏性验证。"""
    return os.environ.get("FLYUI_TEMPLATES") or TEMPLATE_DIR


def user_model_dir():
    """用户自己上传的模型目录（用户 2026-11-14：模型库要能"新增模型"）。

    放用户目录而不是安装目录：安装目录可能没有写权限，升级时也会被覆盖。
    `FLYUI_MODELS` 可覆盖（验收用临时目录）。
    """
    env = os.environ.get("FLYUI_MODELS")
    if env:
        return env
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "FlyUI Studio", "models")


def _read(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _thumb_of(root, tid, data, stem=None):
    """缩略图：JSON 里写 `thumb` 就用它，否则按 `<id>.png` / `<文件名>.png` 找。"""
    for name in (data.get("thumb"), tid + ".png", (stem or "") + ".png"):
        if not name:
            continue
        path = name if os.path.isabs(name) else os.path.join(root, name)
        if os.path.isfile(path):
            return path
    return ""


def _entry(root, tid, data, vsp3, stem, builtin):
    parts = [p for p in (data.get("parts") or []) if isinstance(p, dict)]
    return {
        "id": tid,
        "name": data.get("name") or stem or tid,
        "category": data.get("category") or ("内置机型" if builtin else "我的模型"),
        "unit": data.get("unit") or "m",
        "summary": data.get("summary") or (
            "" if builtin else "自定义模型：部件按名字自动识别，单位按米处理。"),
        "notes": data.get("notes") or "",
        "file": vsp3,
        "thumb": _thumb_of(root, tid, data, stem),
        "parts": parts,
        "skip": list(data.get("skip") or []),
        # 验收基准（2026-11-15）：`envelope` 是"只保留模板纳进来的那些件"时
        # 原模型的包围盒（tools/probe_keep_bbox.py 量一次写死）。
        # 为什么要写死：文件里的 <Vehicle><BBox> 是导出时缓存的（S-97 记 6.07，
        # 实际翼展 10.37），而 GetGeomBBoxMin 对镜像/旋转件只覆盖原始半边。
        # `tolerance` 是这一型的验收余量 + 放宽理由（跳过的件影响了哪个方向）。
        "envelope": dict(data.get("envelope") or {}),
        "intersections": [list(p) for p in (data.get("intersections")
                                            or data.get("known_intersections") or [])
                          if isinstance(p, (list, tuple)) and len(p) == 2],
        "tolerance": dict(data.get("tolerance") or {}),
        # 逐件体积"不可比"清单（2026-11-16）：某些件在 FlyUI 里换了表示方式
        # （如 b737 的 Duct 是脚本自定义环形涵道，只能建成实心回转体），
        # 体积天然对不上。这类件如实列出来并给原因，而不是拿一个放宽的百分比糊过去。
        "volume_incomparable": list(data.get("volume_incomparable") or []),
        "part_count": len(parts),
        "skip_count": len(data.get("skip") or []),
        "builtin": bool(builtin),
        "root": root,
    }


def load_all():
    """读出模型库：**内置机型 + 用户上传**，坏文件跳过并留原因。

    用户上传的模型可以没有配套 JSON（用户只丢一个 .vsp3 进来）：
    这种条目 unit 按米、parts 为空 → 反解走名字启发式，属于"能用但会粗糙"，
    界面上会标注"自动识别"。
    """
    items, problems = [], []
    used = set()

    def _add(entry):
        tid = entry["id"]
        if tid in used:                      # 内置与用户同 id：给用户那份加后缀
            suffix = 2
            while "%s-%d" % (tid, suffix) in used:
                suffix += 1
            entry["id"] = "%s-%d" % (tid, suffix)
        used.add(entry["id"])
        items.append(entry)

    # ---- 内置：只认 JSON（配置就是"这个机型怎么读"的说明书，必须齐）
    root = template_dir()
    if not os.path.isdir(root):
        problems.append({"file": root, "reason": "内置模型目录不存在"})
    else:
        for fn in sorted(os.listdir(root)):
            if not fn.lower().endswith(".json"):
                continue
            path = os.path.join(root, fn)
            try:
                data = _read(path)
            except (OSError, json.JSONDecodeError) as e:
                problems.append({"file": fn, "reason": "读取失败：%s" % e})
                continue
            tid = data.get("id") or os.path.splitext(fn)[0]
            vsp3 = os.path.join(root, data.get("file") or (tid + ".vsp3"))
            if not os.path.isfile(vsp3):
                problems.append({"file": fn, "reason": "缺少模型文件 %s"
                                 % (data.get("file") or (tid + ".vsp3"))})
                continue
            parts = [p for p in (data.get("parts") or []) if isinstance(p, dict)]
            if not any(p.get("role") == "fuselage" for p in parts):
                problems.append({"file": fn, "reason": "内置模型里没有机身，无法建立基准"})
                continue
            _add(_entry(root, tid, data, vsp3, os.path.splitext(fn)[0], True))

    # ---- 用户模型：目录里的每个 .vsp3 都算一条，有同名 JSON 就带上它的配置
    uroot = user_model_dir()
    if os.path.isdir(uroot):
        for fn in sorted(os.listdir(uroot)):
            if not fn.lower().endswith(".vsp3"):
                continue
            stem = os.path.splitext(fn)[0]
            vsp3 = os.path.join(uroot, fn)
            data = {}
            cfg = os.path.join(uroot, stem + ".json")
            if os.path.isfile(cfg):
                try:
                    data = _read(cfg)
                except (OSError, json.JSONDecodeError) as e:
                    problems.append({"file": fn, "reason": "配置读取失败：%s" % e})
                    data = {}
            _add(_entry(uroot, data.get("id") or stem, data, vsp3, stem, False))
    return {"items": items, "problems": problems}


def list_templates():
    """给界面的列表：不含庞大字段，只带卡片与部件区要显示的信息。"""
    out = []
    for it in load_all()["items"]:
        parts = it.get("parts") or []
        out.append({
            "id": it["id"], "name": it["name"], "category": it["category"],
            "unit": it["unit"], "summary": it["summary"], "notes": it["notes"],
            "path": it["file"], "thumb": it.get("thumb") or "",
            "part_count": it["part_count"],
            "skip_count": it["skip_count"],
            "builtin": it.get("builtin", True),
            "parts": parts_summary(it),
            # 部件区要逐件列名字与"为什么跳过"，摘要字符串不够用
            "keep_names": [p.get("name") or p.get("geom") for p in parts],
            "skips": [{"geom": s.get("geom") if isinstance(s, dict) else s,
                       "why": (s.get("why") or "") if isinstance(s, dict) else ""}
                      for s in (it.get("skip") or [])],
        })
    return out


def get(tid):
    for it in load_all()["items"]:
        if it["id"] == tid:
            return it
    raise CommandError("没有这个模板：%s" % tid, code="E_NOT_FOUND",
                       detail={"id": tid},
                       fix="刷新模板列表，或检查 assets/templates 是否完整")


def map_spec(tpl):
    """模板定义 → map_descriptor 认的 spec。"""
    from core.model.vsp3_map import UNIT_SCALES
    unit = (tpl.get("unit") or "m").lower()
    return {
        "unit": unit,
        "scale": UNIT_SCALES.get(unit, 1.0),
        "parts": tpl.get("parts") or [],
        "skip": tpl.get("skip") or [],
        # 模板自带的相交（geom 名对）：机舱盖压在机身背脊上、进气道贴机身侧下方
        # 这类，原模型里就是插在一起的，载入后不要报成"穿模"。
        "intersections": tpl.get("intersections") or tpl.get("known_intersections") or [],
    }


def add_model(src_path, name=None):
    """把用户选的 .vsp3 收进模型库（复制一份到用户目录）。

    为什么复制而不是索引原路径：用户从桌面/下载目录挑的文件经常被移走或删掉，
    索引式在那种情况下就变成一排"文件已不在"。复制一份 400 KB 的 vsp3，
    换的是"模型库里每一型都随时能开"。

    同时写一份同名 JSON 当说明书（单位、显示名）。默认按米——
    vsp3 不存模型单位，英尺建模的文件要用户自己把 unit 改成 ft。
    """
    src = os.path.abspath(src_path)
    if not os.path.isfile(src):
        raise CommandError("文件不存在：%s" % src, code="E_IO",
                           detail={"path": src}, fix="重新选择一次文件")
    if not src.lower().endswith(".vsp3"):
        raise CommandError("只支持 OpenVSP 工程文件（.vsp3）", code="E_PARAM_TYPE",
                           detail={"path": src},
                           fix="在 OpenVSP 里另存为 .vsp3 后再添加")
    stem = os.path.splitext(os.path.basename(src))[0]
    safe_stem = _safe_stem(stem)
    root = user_model_dir()
    try:
        os.makedirs(root, exist_ok=True)
    except OSError as e:
        raise CommandError("无法创建模型目录：%s" % e.strerror, code="E_IO",
                           detail={"dir": root}, fix="检查用户目录写权限")
    dst = os.path.join(root, safe_stem + ".vsp3")
    try:
        if os.path.abspath(dst) != src:
            import shutil
            shutil.copy2(src, dst)
    except OSError as e:
        raise CommandError("复制模型文件失败：%s" % e.strerror, code="E_IO",
                           detail={"from": src, "to": dst},
                           fix="检查磁盘空间与权限")
    cfg = os.path.join(root, safe_stem + ".json")
    if not os.path.isfile(cfg):
        data = {
            "id": safe_stem,
            "name": (name or stem).strip() or stem,
            "unit": "m",
            "category": "我的模型",
            "summary": "自定义模型：部件按名字自动识别，单位按米处理。",
            "notes": "如果这个模型是用英尺建的，把 unit 改成 ft 再重新载入。",
            "parts": [],
            "skip": [],
        }
        try:
            with open(cfg, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
        except OSError as e:
            raise CommandError("写模型配置失败：%s" % e.strerror, code="E_IO",
                               detail={"path": cfg}, fix="检查用户目录写权限")
    for it in load_all()["items"]:
        if os.path.normcase(it["file"]) == os.path.normcase(dst):
            return it
    raise CommandError("模型已复制但读不回来", code="E_INTERNAL",
                       detail={"path": dst}, fix="点刷新重试；仍失败请检查文件是否完整")


def _safe_stem(name):
    """文件名安全化：去掉 Windows 不允许的字符，空名兜底。"""
    bad = '<>:"/\\|?*'
    out = "".join("_" if ch in bad else ch for ch in (name or "")).strip(" .")
    return out or "model"


def parts_summary(tpl):
    """一句话部件构成，给卡片用：机身 1 · 主翼 1 · 平尾 1 · 垂尾 1。"""
    order = ("fuselage", "main_wing", "htail", "vtail", "pod", "nacelle",
             "propeller")
    cn = {"fuselage": "机身", "main_wing": "主翼", "htail": "平尾",
          "vtail": "垂尾", "pod": "吊舱", "nacelle": "短舱",
          "propeller": "螺旋桨"}
    counts = {}
    for p in tpl.get("parts") or []:
        counts[p.get("role")] = counts.get(p.get("role"), 0) + 1
    return " · ".join("%s %d" % (cn.get(k, k), counts[k])
                      for k in order if counts.get(k))
