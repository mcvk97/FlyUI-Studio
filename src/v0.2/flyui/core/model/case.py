"""FlyUI Studio 领域层：算例（Case）与部件。

唯一权威是运行时的 Case；case.json 是同 revision 的快照。
本模块零 IO、零框架，可脱离 Qt 与 OpenVSP 单测。

M2 增量（v0.2）：
- 参数元信息补全为 ParamSpec（分组 / 影响提示 / 枚举型），仍一处声明四处受益；
- 质量属性：每部件可选材料 + 手工覆盖密度，或单位面积质量（FR-MDL-09）；
- 硬联动：机长 / 翼展变化时，关联参数按比例跟随（LINK_RULES）；
- 部件复制（FR-MDL-22）与结构连接声明（FR-CHK-C3 前置）。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import NamedTuple

from core.errors import CommandError

SCHEMA_VERSION = 2

# 产品版本：与 flyui/VERSION 的 VERSION= 保持一致（领域层不做 IO，故用常量）
APP_VERSION = "0.2.0"

# 部件原型：首版三种（旋翼 rotor 保留枚举但本阶段不实现）
MODULES = ("fuselage", "wing", "pod")

# 翼面按 role 区分主翼/平尾/垂尾
ROLES = ("main_wing", "htail", "vtail")

# 构型边界（FR-MDL-20R）：1 机身 + 1 主翼 + ≤2 尾翼 + ≤4 短舱
CAPACITY = {"fuselage": 1, "main_wing": 1, "htail": 1, "vtail": 1, "pod": 4}

ROLE_LABELS = {
    "fuselage": "机身",
    "main_wing": "主翼",
    "htail": "平尾",
    "vtail": "垂尾",
    "pod": "发动机短舱",
}


def new_id(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------- 参数声明

class ParamSpec(NamedTuple):
    """一个参数的完整元信息（FR-MDL-04）。

    字段顺序固定：前 7 项沿用 v0.1 的元组布局，避免既有调用点全部改写。
    kind="num" 时 lo/hi 为数值范围；kind="choice" 时 choices 为可选文本。
    """

    key: str
    cn: str
    unit: str
    lo: float
    hi: float
    default: object
    desc: str
    group: str = "基本"
    impact: str = ""
    kind: str = "num"
    choices: tuple = ()

    @property
    def is_choice(self):
        return self.kind == "choice"


# 参数元数据：一处声明，四处受益（校验 / 表单 / 文档 / Agent）
# 分组用于面板折叠（FR-MDL-03）；impact 为"改它会牵连什么"（FR-MDL-10 的基础）
PARAM_SPECS = {
    "main_wing": [
        ParamSpec("span", "翼展", "m", 1.0, 80.0, 11.0,
                  "左右翼尖之间的总距离", "平面形状",
                  "决定升力面积与展弦比；同时带动短舱展向位置按比例跟随"),
        ParamSpec("root_chord", "根弦长", "m", 0.1, 20.0, 1.60,
                  "翼根处的前后长度", "平面形状",
                  "与梢弦长共同决定机翼面积、平均气动弦长与尾翼力臂起算点"),
        ParamSpec("tip_chord", "梢弦长", "m", 0.05, 20.0, 0.90,
                  "翼尖处的前后长度", "平面形状",
                  "影响梢根比与失速先从翼根还是翼尖开始"),
        ParamSpec("sweep", "后掠角", "deg", -30.0, 60.0, 3.0,
                  "前缘向后倾斜的角度", "平面形状",
                  "影响气动中心前后位置，尾翼力臂需随之复核"),
        ParamSpec("twist", "扭转角", "deg", -10.0, 10.0, 0.0,
                  "翼尖相对翼根的几何扭转", "平面形状",
                  "改变展向升力分布，不改变外形尺寸"),
        ParamSpec("dihedral", "上反角", "deg", -10.0, 15.0, 5.0,
                  "翼面向上抬起的角度", "安装",
                  "影响横滚稳定性与翼尖离地高度，会改变整机总高"),
        ParamSpec("incidence", "安装角", "deg", -5.0, 10.0, 2.0,
                  "相对机身基准线的安装角度", "安装",
                  "决定巡航时机身俯仰姿态，与平尾安装角需配套"),
        ParamSpec("airfoil", "翼型", "", 0, 0, "NACA 2412",
                  "内置 NACA 四位翼型库", "翼型与网格",
                  "改变厚度与弯度：厚度影响内部容积，弯度影响零升力矩",
                  kind="choice",
                  choices=("NACA 0012", "NACA 2412", "NACA 4412", "NACA 2415")),
        ParamSpec("x_pos", "纵向位置", "m", 0.0, 40.0, 3.30,
                  "翼根前缘距机头顶点的距离", "安装",
                  "机长变化时按比例跟随；改它等于整体前后移动机翼"),
        ParamSpec("z_pos", "垂向位置", "m", -2.0, 3.0, -0.35,
                  "翼根高度（相对基准线）", "安装",
                  "决定上单翼 / 中单翼 / 下单翼，影响短舱离地间隙"),
        ParamSpec("spar_segments", "展向分段数", "", 2, 40, 12,
                  "影响网格密度与渲染质量", "翼型与网格",
                  "只改面数与耗时，不改外形"),
        ParamSpec("chord_segments", "弦向分段数", "", 2, 20, 6,
                  "影响网格密度与渲染质量", "翼型与网格",
                  "只改面数与耗时，不改外形"),
    ],
    "htail": [
        ParamSpec("span", "翼展", "m", 0.5, 20.0, 4.10,
                  "平尾左右翼尖间距", "平面形状",
                  "决定纵向静稳定裕度，与尾容量相关"),
        ParamSpec("root_chord", "根弦长", "m", 0.1, 10.0, 1.10,
                  "平尾根部弦长", "平面形状",
                  "与梢弦长共同决定平尾面积"),
        ParamSpec("tip_chord", "梢弦长", "m", 0.05, 10.0, 0.70,
                  "平尾翼尖弦长", "平面形状",
                  "影响梢根比与尾翼失速特性"),
        ParamSpec("sweep", "后掠角", "deg", -10.0, 45.0, 8.0,
                  "平尾前缘后掠", "平面形状",
                  "影响平尾气动中心前后位置，进而改变力臂"),
        ParamSpec("dihedral", "上反角", "deg", -10.0, 10.0, 0.0,
                  "平尾上反", "安装",
                  "通常为 0；非零会带来轻微横航向耦合"),
        ParamSpec("incidence", "安装角", "deg", -6.0, 6.0, -1.0,
                  "相对机身基准线", "安装",
                  "与主翼安装角之差决定巡航配平所需的平尾偏度"),
        ParamSpec("arm", "力臂长度", "m", 1.0, 20.0, 4.20,
                  "平尾气动中心到机翼气动中心的水平距离", "安装",
                  "机长变化时按比例跟随；力臂过长会把平尾推出机尾"),
        ParamSpec("z_pos", "垂向位置", "m", -2.0, 3.0, 0.15,
                  "平尾高度", "安装",
                  "决定 T 尾 / 常规尾，影响垂尾受平尾下洗"),
        ParamSpec("airfoil", "翼型", "", 0, 0, "NACA 0012",
                  "尾翼常用对称翼型", "翼型与网格",
                  "对称翼型零升力矩为零，配平更简单",
                  kind="choice",
                  choices=("NACA 0012", "NACA 0009", "NACA 2412")),
        ParamSpec("spar_segments", "展向分段数", "", 2, 30, 8,
                  "影响网格密度", "翼型与网格", "只改面数与耗时，不改外形"),
        ParamSpec("chord_segments", "弦向分段数", "", 2, 20, 5,
                  "影响网格密度", "翼型与网格", "只改面数与耗时，不改外形"),
    ],
    "vtail": [
        ParamSpec("height", "垂尾高度", "m", 0.3, 8.0, 1.60,
                  "垂尾从根部到顶端的高度", "平面形状",
                  "决定航向静稳定裕度，同时影响整机总高"),
        ParamSpec("root_chord", "根弦长", "m", 0.1, 10.0, 1.30,
                  "垂尾根部弦长", "平面形状",
                  "与梢弦长共同决定垂尾面积"),
        ParamSpec("tip_chord", "梢弦长", "m", 0.05, 10.0, 0.70,
                  "垂尾顶端弦长", "平面形状",
                  "影响梢根比与方向舵有效面积"),
        ParamSpec("sweep", "后掠角", "deg", -10.0, 60.0, 22.0,
                  "垂尾前缘后掠", "平面形状",
                  "影响垂尾气动中心高度与尾旋改出特性"),
        ParamSpec("arm", "力臂长度", "m", 1.0, 20.0, 4.40,
                  "垂尾气动中心到机翼气动中心的水平距离", "安装",
                  "机长变化时按比例跟随；力臂过长会把垂尾推出机尾"),
        ParamSpec("z_pos", "根部高度", "m", -1.0, 2.0, 0.10,
                  "垂尾根部离基准线的高度", "安装",
                  "上移可避开平尾下洗，但增加整机高度"),
        ParamSpec("airfoil", "翼型", "", 0, 0, "NACA 0012",
                  "垂尾常用对称翼型", "翼型与网格",
                  "对称翼型零升力矩为零",
                  kind="choice",
                  choices=("NACA 0012", "NACA 0009")),
        ParamSpec("spar_segments", "展向分段数", "", 2, 30, 8,
                  "影响网格密度", "翼型与网格", "只改面数与耗时，不改外形"),
        ParamSpec("chord_segments", "弦向分段数", "", 2, 20, 5,
                  "影响网格密度", "翼型与网格", "只改面数与耗时，不改外形"),
    ],
    "fuselage": [
        ParamSpec("length", "机身长度", "m", 1.0, 60.0, 8.50,
                  "机头顶点到机尾末端的总长", "总体",
                  "硬联动：机翼纵向位置、尾翼力臂、短舱纵向位置按比例跟随"),
        ParamSpec("max_width", "最大宽度", "m", 0.3, 20.0, 1.15,
                  "机身最宽处的宽度", "总体",
                  "决定座舱并排布置与机身容积"),
        ParamSpec("max_height", "最大高度", "m", 0.3, 20.0, 1.55,
                  "机身最高处的高度", "总体",
                  "与宽度共同决定浸润面积与整机高度"),
        ParamSpec("nose_ratio", "头部长度比例", "", 0.05, 0.5, 0.18,
                  "头锥占全长的比例", "总体",
                  "影响驾驶视野与雷达罩空间；过大挤压有效载荷舱"),
        ParamSpec("tail_ratio", "尾部长度比例", "", 0.05, 0.6, 0.30,
                  "尾锥占全长的比例", "总体",
                  "尾锥上扬角决定尾翼离地高度与后体阻力"),
        ParamSpec("n_sections", "截面数量", "", 3, 12, 6,
                  "沿机身站位排列的控制截面数", "截面",
                  "只改外形光顺度与面数，不改包络尺寸"),
        ParamSpec("xsec_shape", "截面形状", "", 0, 0, "椭圆",
                  "机身主体截面的几何形状（首尾两个点截面保持尖头，不参与切换）", "截面",
                  "圆最省浸润面积；圆角矩形便于并排座椅布置；超椭圆介于两者之间",
                  kind="choice",
                  choices=("椭圆", "圆", "圆角矩形", "超椭圆")),
        ParamSpec("xsec_width", "截面宽度", "m", 0.3, 20.0, 1.15,
                  "中段截面的宽度", "截面",
                  "中段截面尺寸改变会影响机身与机翼的干涉判定"),
        ParamSpec("xsec_height", "截面高度", "m", 0.3, 20.0, 1.55,
                  "中段截面的高度", "截面",
                  "与截面宽度共同决定中段外形"),
        ParamSpec("fillet", "圆角半径", "m", 0.0, 2.0, 0.18,
                  "截面转角处的圆角半径", "截面",
                  "影响浸润面积与制造工艺，不改变包络"),
    ],
    "pod": [
        ParamSpec("length", "短舱长度", "m", 0.5, 12.0, 2.60,
                  "短舱总长", "总体",
                  "决定短舱长径比，影响进气与尾喷整流"),
        ParamSpec("max_diameter", "最大直径", "m", 0.2, 5.0, 0.85,
                  "短舱包络直径", "总体",
                  "影响短舱与机翼的安装间距（需 ≥ 直径 5%）"),
        ParamSpec("nose_ratio", "头部收缩比", "", 0.05, 0.9, 0.35,
                  "头部收口程度", "总体",
                  "过大导致进气唇口过钝，影响进气效率"),
        ParamSpec("tail_ratio", "尾部收缩比", "", 0.05, 0.9, 0.55,
                  "尾部收口程度", "总体",
                  "与头部收缩比共同决定短舱外形光顺度"),
        ParamSpec("x_pos", "纵向位置", "m", 0.0, 60.0, 3.60,
                  "短舱前端距机头顶点的距离", "安装",
                  "机长变化时按比例跟随；相对机翼前缘的位置受其影响"),
        ParamSpec("y_pos", "横向位置", "m", -20.0, 20.0, 3.20,
                  "短舱中心距对称面的距离（负值为右侧）", "安装",
                  "翼展变化时按比例跟随；超出半翼展会给出越界提示"),
        ParamSpec("z_pos", "垂向位置", "m", -3.0, 3.0, -0.15,
                  "短舱中心高度", "安装",
                  "负值往下挂；过低会与地面或翼下起落架冲突"),
        ParamSpec("mount", "安装方式", "", 0, 0, "翼吊",
                  "用于报告与连接判定，不改变几何", "安装",
                  "机身两侧或尾部安装时，与机翼的连接关系应改为不声明",
                  kind="choice",
                  choices=("翼吊", "机身两侧", "尾部")),
    ],
}

# ---------------------------------------------------------------- 材料与质量

# 内置材料库（DR-02 / FR-MDL-09）。areal 为该材料的典型单位面积质量参考值，
# 薄壁件用它比用体积密度更贴近工程习惯；数值标注为"经验值"。
MATERIALS = {
    "复合材料": {"rho": 1600.0, "areal": 8.0, "note": "碳纤维层压板等效（经验值）"},
    "铝合金": {"rho": 2700.0, "areal": 6.5, "note": "2024/7075 板材等效（经验值）"},
    "钢": {"rho": 7850.0, "areal": 15.0, "note": "结构钢（经验值）"},
    "钛合金": {"rho": 4430.0, "areal": 11.0, "note": "TC4 等效（经验值）"},
    "轻木": {"rho": 160.0, "areal": 1.2, "note": "轻木蒙皮（经验值）"},
    "泡沫芯": {"rho": 60.0, "areal": 0.8, "note": "夹芯泡沫（经验值）"},
}

# 未选材料时的模板默认（Q-09 选 A：逐部件密度；默认值沿用 v0.1 口径）
DEFAULT_MATERIAL = {"fuselage": "复合材料", "wing": "复合材料", "pod": "铝合金"}

MASS_MODES = ("volume", "areal")

DENSITY_RANGE = (10.0, 20000.0)
AREAL_RANGE = (0.1, 500.0)


def material_rho(name):
    m = MATERIALS.get(name)
    return m["rho"] if m else None


# ---------------------------------------------------------------- 硬联动规则

class LinkRule(NamedTuple):
    """一条硬联动：trigger 参数变化时，target 参数按同一比例缩放。

    为什么按比例而不是按绝对值：默认模板本身就是一组自洽的设计点
    （机长 8.5 m 对应机翼 3.3 m、平尾力臂 4.2 m）。按比例缩放，
    模板默认值原样保持；用户手工微调过的偏移量也等比保留，不会被抹平。
    """

    trigger: tuple          # (role, key)
    targets: tuple          # ((role, key), ...)
    note: str


LINK_RULES = (
    LinkRule(("fuselage", "length"),
             (("main_wing", "x_pos"), ("htail", "arm"),
              ("vtail", "arm"), ("pod", "x_pos")),
             "机长变化 → 机翼/尾翼/短舱纵向位置按比例跟随"),
    LinkRule(("main_wing", "span"),
             (("pod", "y_pos"),),
             "翼展变化 → 短舱展向位置按比例跟随"),
)

# 结构连接的默认角色对（模板预置，FR-CHK-C3）。物理上必然相交，不该报穿模。
# 平尾-垂尾也在其中：常规尾翼在机身尾部本来就连在一起，不声明会一直报错，
# 而用户无法通过调参消除（这是构型本身决定的）。
DEFAULT_CONNECTIONS = (
    ("fuselage", "main_wing"),
    ("fuselage", "htail"),
    ("fuselage", "vtail"),
    ("main_wing", "pod"),
    ("htail", "vtail"),
)


# ---------------------------------------------------------------- 部件

@dataclass
class Component:
    """一个部件实例。

    params 的键为内部参数名（与 OpenVSP parm 的映射见 infra/kernel/worker.py），
    界面只显示中文名（见 PARAM_SPECS）。
    质量属性三件套：material / density / areal_mass，空值表示"用默认"。
    """

    id: str
    role: str                     # fuselage / main_wing / htail / vtail / pod
    name: str = ""
    parent: str = None            # 父部件 id，None 表示独立
    visible: bool = True
    params: dict = field(default_factory=dict)
    material: str = ""            # 空 = 模板默认材料
    density: float = None         # 手工覆盖的密度 kg/m³，优先于材料
    mass_mode: str = "volume"     # volume=体积×密度 / areal=面积×单位面积质量
    areal_mass: float = None      # 单位面积质量 kg/m²

    @property
    def module(self):
        """原型类型（fuselage / wing / pod），由 role 派生，不单独存储。"""
        if self.role == "fuselage":
            return "fuselage"
        if self.role == "pod":
            return "pod"
        return "wing"

    # ---- 质量属性 ----

    def effective_density(self):
        """返回 (密度, 来源)。来源：manual / material / default。

        来源要一路带到界面与报告：未填时重心必须标注"基于默认密度"（FR-MDL-09），
        否则用户会把 1600 当成自己设的值。
        """
        if self.density is not None:
            return float(self.density), "manual"
        if self.material and self.material in MATERIALS:
            return MATERIALS[self.material]["rho"], "material"
        return MATERIALS[DEFAULT_MATERIAL[self.module]]["rho"], "default"

    def effective_areal_mass(self):
        if self.areal_mass is not None:
            return float(self.areal_mass), "manual"
        name = self.material or DEFAULT_MATERIAL[self.module]
        m = MATERIALS.get(name) or MATERIALS[DEFAULT_MATERIAL[self.module]]
        return float(m["areal"]), ("material" if self.material else "default")

    def material_label(self):
        if self.material:
            return self.material
        return f"{DEFAULT_MATERIAL[self.module]}（默认）"

    def to_dict(self):
        d = {
            "id": self.id,
            "role": self.role,
            "module": self.module,
            "name": self.name,
            "parent": self.parent,
            "visible": self.visible,
            "params": dict(self.params),
        }
        # 只在非默认时落盘，旧文件不会被塞满冗余字段
        if self.material:
            d["material"] = self.material
        if self.density is not None:
            d["density"] = self.density
        if self.mass_mode != "volume":
            d["mass_mode"] = self.mass_mode
        if self.areal_mass is not None:
            d["areal_mass"] = self.areal_mass
        return d

    @classmethod
    def from_dict(cls, d):
        return cls(
            id=d["id"],
            role=d["role"],
            name=d.get("name", ""),
            parent=d.get("parent"),
            visible=d.get("visible", True),
            params=dict(d.get("params", {})),
            material=d.get("material", ""),
            density=d.get("density"),
            mass_mode=d.get("mass_mode", "volume"),
            areal_mass=d.get("areal_mass"),
        )


# 中文名 → 内部名 的反查（保证界面永不出现英文参数名）
CN_ALIAS = {}
for _role, _specs in PARAM_SPECS.items():
    for _spec in _specs:
        CN_ALIAS.setdefault(_spec[1], _spec[0])


def param_spec(role, key):
    for spec in PARAM_SPECS.get(role, []):
        if spec.key == key:
            return spec
    return None


def default_params(role):
    return {spec.key: spec.default for spec in PARAM_SPECS.get(role, [])}


def param_table(role):
    """给界面用的参数表：中文名 + 单位 + 范围 + 说明 + 分组 + 影响提示。"""
    rows = []
    for spec in PARAM_SPECS.get(role, []):
        rows.append({
            "key": spec.key, "cn": spec.cn, "unit": spec.unit,
            "min": spec.lo, "max": spec.hi, "default": spec.default,
            "desc": spec.desc, "group": spec.group, "impact": spec.impact,
            "kind": spec.kind, "choices": list(spec.choices),
        })
    return rows


def param_groups(role):
    """按声明顺序返回 [(分组名, [参数行...])]，界面据此折叠。"""
    order, buckets = [], {}
    for row in param_table(role):
        g = row["group"]
        if g not in buckets:
            buckets[g] = []
            order.append(g)
        buckets[g].append(row)
    return [(g, buckets[g]) for g in order]


def _clamp(spec, value):
    """把联动结果收进参数范围，返回 (值, 是否被截断)。"""
    if spec.is_choice:
        return value, False
    lo, hi = spec.lo, spec.hi
    if value < lo:
        return lo, True
    if value > hi:
        return hi, True
    return value, False


# ---------------------------------------------------------------- 算例

@dataclass
class Case:
    """一次设计算例。所有修改都必须经 Case 方法 + ctx.bump_revision()。"""

    id: str = field(default_factory=lambda: new_id("case"))
    name: str = "未命名算例"
    created_at: str = ""
    updated_at: str = ""
    app_version: str = APP_VERSION
    revision: int = 0
    units: dict = field(default_factory=lambda: {"length": "m", "mass": "kg", "angle": "deg"})
    symmetry: str = "xz"
    components: list = field(default_factory=list)
    connections: list = field(default_factory=list)
    results: list = field(default_factory=list)
    assumptions: list = field(default_factory=list)
    # 运行期字段，不入盘
    saved_revision: int = field(default=-1, repr=False)
    source_path: str = field(default=None, repr=False)

    # ---------- 查询 ----------

    def count_role(self, role):
        return sum(1 for c in self.components if c.role == role)

    def get(self, cid):
        for c in self.components:
            if c.id == cid:
                return c
        raise CommandError(f"部件 {cid} 不存在", code="E_NOT_FOUND",
                           detail={"id": cid}, fix="刷新部件树后重试")

    def summary(self):
        """界面与验收脚本用的摘要。"""
        counts = {}
        for c in self.components:
            counts[c.role] = counts.get(c.role, 0) + 1
        return {
            "id": self.id,
            "name": self.name,
            "revision": self.revision,
            "components": len(self.components),
            "by_role": counts,
            "connections": len(self.connections),
            "dirty": self.revision != self.saved_revision,
        }

    # ---------- 修改（不含 revision 递增，由 ctx 负责） ----------

    def add_component(self, role, parent=None, name=None):
        if role not in ROLE_LABELS:
            raise CommandError(
                f"不支持的部件类型：{role}", code="E_PARAM_UNKNOWN",
                detail={"role": role}, fix="可选：机身 / 主翼 / 平尾 / 垂尾 / 短舱")
        cap = CAPACITY.get(role, 99)
        if self.count_role(role) >= cap:
            raise CommandError(
                f"{ROLE_LABELS[role]}数量已达首版上限（{cap} 个）",
                code="E_PARAM_RANGE", detail={"role": role, "cap": cap},
                fix="先删除多余部件，或分到另一个算例中")
        if role == "fuselage" and self.symmetry and self.count_role("fuselage") >= 1:
            raise CommandError("机身只允许一个", code="E_STATE_CONFLICT",
                               fix="先删除现有机身")
        comp = Component(
            id=new_id(role),
            role=role,
            name=name or f"{ROLE_LABELS[role]}{self.count_role(role) + 1}",
            parent=parent,
            params=default_params(role),
        )
        self.components.append(comp)
        return comp

    def remove_component(self, cid):
        comp = self.get(cid)
        if any(c.parent == cid for c in self.components):
            raise CommandError("该部件下还有子部件", code="E_STATE_CONFLICT",
                               detail={"id": cid}, fix="先删除或转移子部件")
        self.components.remove(comp)
        # 连接声明里引用了被删部件的条目要一并清掉，否则校验阶段会找不到对象
        self.connections = [c for c in self.connections
                            if cid not in (c.get("a"), c.get("b"))]
        return comp

    def duplicate(self, cid, name=None):
        """复制部件（FR-MDL-22）：参数独立，改副本不影响原件。"""
        src = self.get(cid)
        if src.role == "fuselage":
            raise CommandError("机身不支持复制（每算例仅一个）",
                               code="E_STATE_CONFLICT", detail={"id": cid},
                               fix="机身请直接修改参数")
        cap = CAPACITY.get(src.role, 99)
        if self.count_role(src.role) >= cap:
            raise CommandError(
                f"{ROLE_LABELS[src.role]}数量已达首版上限（{cap} 个）",
                code="E_PARAM_RANGE", detail={"role": src.role, "cap": cap},
                fix="先删除多余部件再复制")
        comp = Component(
            id=new_id(src.role),
            role=src.role,
            name=(name or f"{src.name} 副本"),
            parent=src.parent,
            visible=src.visible,
            params=dict(src.params),
            material=src.material,
            density=src.density,
            mass_mode=src.mass_mode,
            areal_mass=src.areal_mass,
        )
        self.components.append(comp)
        return comp

    def set_param(self, cid, key, value):
        """改一个参数，并执行硬联动。

        返回值除本条变更外，还带 linked 列表（每次联动都进台账，
        否则"我只改了机长，机翼怎么自己跑了"会成为最难解释的问题）。
        """
        comp = self.get(cid)
        spec = param_spec(comp.role, key)
        if spec is None:
            raise CommandError(
                f"部件“{comp.name}”没有参数“{key}”", code="E_PARAM_UNKNOWN",
                detail={"id": cid, "key": key}, fix="查看参数面板中可用的参数")

        if spec.is_choice:
            text = str(value)
            if text not in spec.choices:
                raise CommandError(
                    f"参数“{spec.cn}”只能是：{' / '.join(spec.choices)}",
                    code="E_PARAM_RANGE",
                    detail={"id": cid, "key": key, "choices": list(spec.choices)},
                    fix="从下拉列表中选择")
            old = comp.params.get(key)
            if old == text:
                return {"id": cid, "key": key, "old": old, "new": text, "linked": []}
            comp.params[key] = text
            return {"id": cid, "key": key, "old": old, "new": text, "linked": []}

        try:
            num = float(value)
        except (TypeError, ValueError):
            raise CommandError(f"参数“{spec.cn}”需要数值", code="E_PARAM_TYPE",
                               detail={"id": cid, "key": key, "value": value},
                               fix="请输入数字")
        if not (spec.lo <= num <= spec.hi):
            raise CommandError(
                f"参数“{spec.cn}”超出范围（{spec.lo} ~ {spec.hi}{spec.unit}），当前 {num}",
                code="E_PARAM_RANGE",
                detail={"id": cid, "key": key, "min": spec.lo, "max": spec.hi, "value": num},
                fix=f"请输入 {spec.lo} ~ {spec.hi} 之间的数值")
        if isinstance(spec.default, int):
            num = int(round(num))
        old = comp.params.get(key)
        comp.params[key] = num
        linked = self._apply_links(comp, key, old, num)
        return {"id": cid, "key": key, "old": old, "new": num, "linked": linked}

    def _apply_links(self, src_comp, key, old, new):
        """执行硬联动：按 new/old 比例缩放关联参数。返回变更清单。"""
        try:
            old_f, new_f = float(old), float(new)
        except (TypeError, ValueError):
            return []
        if old_f == 0 or abs(new_f / old_f - 1.0) < 1e-9:
            return []
        k = new_f / old_f
        changes = []
        for rule in LINK_RULES:
            t_role, t_key = rule.trigger
            if t_role != src_comp.role or t_key != key:
                continue
            for (role, tkey) in rule.targets:
                spec = param_spec(role, tkey)
                if spec is None or spec.is_choice:
                    continue
                for comp in self.components:
                    if comp.role != role:
                        continue
                    cur = comp.params.get(tkey)
                    if not isinstance(cur, (int, float)):
                        continue
                    raw = float(cur) * k
                    val, clamped = _clamp(spec, raw)
                    if isinstance(spec.default, int):
                        val = int(round(val))
                    else:
                        val = round(float(val), 4)
                    if val != cur:
                        comp.params[tkey] = val
                        changes.append({
                            "id": comp.id, "name": comp.name, "role": role,
                            "key": tkey, "cn": spec.cn,
                            "old": cur, "new": val, "clamped": clamped,
                            "rule": rule.note,
                        })
        return changes

    def set_mass(self, cid, material=None, density=None, mass_mode=None,
                 areal_mass=None, clear_density=False, clear_areal=False):
        """质量属性录入（FR-MDL-09）。空值表示"不修改"；clear_* 表示恢复默认。"""
        comp = self.get(cid)
        if material is not None:
            if material and material not in MATERIALS:
                raise CommandError(
                    f"材料库中没有“{material}”", code="E_PARAM_RANGE",
                    detail={"material": material, "available": list(MATERIALS)},
                    fix="从内置材料库中选择，或直接填密度")
            comp.material = material
        if clear_density:
            comp.density = None
        elif density is not None:
            d = float(density)
            lo, hi = DENSITY_RANGE
            if not (lo <= d <= hi):
                raise CommandError(
                    f"密度应在 {lo:.0f} ~ {hi:.0f} kg/m³ 之间，当前 {d}",
                    code="E_PARAM_RANGE", detail={"density": d},
                    fix="铝合金约 2700、复合材料约 1600")
            comp.density = round(d, 3)
        if mass_mode is not None:
            if mass_mode not in MASS_MODES:
                raise CommandError(
                    f"未知的质量口径：{mass_mode}", code="E_PARAM_RANGE",
                    detail={"mass_mode": mass_mode, "choices": list(MASS_MODES)},
                    fix="可选：volume（体积密度）/ areal（单位面积质量）")
            comp.mass_mode = mass_mode
        if clear_areal:
            comp.areal_mass = None
        elif areal_mass is not None:
            a = float(areal_mass)
            lo, hi = AREAL_RANGE
            if not (lo <= a <= hi):
                raise CommandError(
                    f"单位面积质量应在 {lo} ~ {hi} kg/m² 之间，当前 {a}",
                    code="E_PARAM_RANGE", detail={"areal_mass": a},
                    fix="复合材料蒙皮约 8 kg/m²")
            comp.areal_mass = round(a, 3)
        return self.mass_view(comp)

    def mass_view(self, comp):
        """一个部件质量属性的展示口径（界面与报告共用）。"""
        rho, rho_src = comp.effective_density()
        areal, areal_src = comp.effective_areal_mass()
        return {
            "id": comp.id,
            "name": comp.name,
            "material": comp.material,
            "material_label": comp.material_label(),
            "density": comp.density,
            "density_effective": rho,
            "density_source": rho_src,
            "mass_mode": comp.mass_mode,
            "areal_mass": comp.areal_mass,
            "areal_mass_effective": areal,
            "areal_source": areal_src,
            "defaulted": rho_src == "default",
        }

    # ---------- 结构连接 ----------

    def add_connection(self, a, b, structural=True):
        ca, cb = self.get(a), self.get(b)
        if a == b:
            raise CommandError("部件不能与自己声明连接", code="E_PARAM_RANGE",
                               detail={"id": a}, fix="选择两个不同的部件")
        for c in self.connections:
            if {c.get("a"), c.get("b")} == {a, b}:
                raise CommandError("这两个部件已声明连接", code="E_STATE_CONFLICT",
                                   detail={"a": a, "b": b}, fix="无需重复声明")
        rec = {"a": a, "b": b, "structural": bool(structural),
               "a_name": ca.name, "b_name": cb.name}
        self.connections.append(rec)
        return rec

    def remove_connection(self, a, b):
        before = len(self.connections)
        self.connections = [c for c in self.connections
                            if {c.get("a"), c.get("b")} != {a, b}]
        if len(self.connections) == before:
            raise CommandError("没有找到这条连接声明", code="E_NOT_FOUND",
                               detail={"a": a, "b": b}, fix="刷新后重试")
        return {"removed": True}

    def connected_pairs(self):
        """返回已声明结构连接的部件对集合；旧文件无声明时回落到默认角色对。"""
        if self.connections:
            return {frozenset((c.get("a"), c.get("b"))) for c in self.connections}
        pairs = set()
        by_role = {}
        for c in self.components:
            by_role.setdefault(c.role, []).append(c.id)
        for ra, rb in DEFAULT_CONNECTIONS:
            for ia in by_role.get(ra, []):
                for ib in by_role.get(rb, []):
                    pairs.add(frozenset((ia, ib)))
        return pairs

    def set_visible(self, cid, visible):
        comp = self.get(cid)
        comp.visible = bool(visible)
        return comp

    def rename(self, cid, name):
        comp = self.get(cid)
        name = (name or "").strip()
        if not name:
            raise CommandError("名称不能为空", code="E_PARAM_RANGE",
                               detail={"id": cid}, fix="输入一个非空名称")
        comp.name = name
        for c in self.connections:          # 连接清单里冗余存了名字，改名要同步
            if c.get("a") == cid:
                c["a_name"] = name
            if c.get("b") == cid:
                c["b_name"] = name
        return comp

    # ---------- 序列化 ----------

    def to_dict(self):
        return {
            "schema_version": SCHEMA_VERSION,
            "revision": self.revision,
            "id": self.id,
            "name": self.name,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "app_version": self.app_version,
            "units": dict(self.units),
            "model": {
                "symmetry": self.symmetry,
                "components": [c.to_dict() for c in self.components],
                "connections": [dict(c) for c in self.connections],
            },
            "results": list(self.results),
            "assumptions": list(self.assumptions),
        }

    @classmethod
    def from_dict(cls, d):
        sv = d.get("schema_version", 1)
        if sv > SCHEMA_VERSION:
            raise CommandError(
                f"该算例由更新版本创建（文件格式 v{sv}，当前支持 v{SCHEMA_VERSION}）",
                code="E_IO", detail={"schema_version": sv},
                fix="升级到最新版本后打开")
        model = d.get("model", {})
        case = cls(
            id=d.get("id") or new_id("case"),
            name=d.get("name", "未命名算例"),
            created_at=d.get("created_at", ""),
            updated_at=d.get("updated_at", ""),
            app_version=d.get("app_version", APP_VERSION),
            revision=int(d.get("revision", 0)),
            units=d.get("units") or {"length": "m", "mass": "kg", "angle": "deg"},
            symmetry=model.get("symmetry", "xz"),
            components=[Component.from_dict(c) for c in model.get("components", [])],
            connections=[dict(c) for c in model.get("connections", [])],
            results=d.get("results", []),
            assumptions=d.get("assumptions", []),
        )
        return case


# ---------------------------------------------------------------- 内置模板（FR-MDL-21）

def template_blank():
    c = Case(name="空白算例")
    return c


def template_ga():
    """固定翼通用飞机：机身 + 主翼 + 平尾 + 垂尾 + 双发短舱（AC-GOLD 量级）。

    短舱左右各一个：只放一个的话，俯视图上整机明显不对称，
    用户第一眼就会觉得"画错了"。
    模板预置结构连接：部件必然相交，不预置会让新项目一开就满屏穿模告警。
    """
    c = Case(name="固定翼通用飞机")
    fus = c.add_component("fuselage", name="机身")
    wing = c.add_component("main_wing", parent=fus.id, name="主翼")
    ht = c.add_component("htail", parent=fus.id, name="平尾")
    vt = c.add_component("vtail", parent=fus.id, name="垂尾")
    left = c.add_component("pod", parent=wing.id, name="左短舱")
    left.params.update({"y_pos": 3.20, "x_pos": 3.00, "length": 1.80})
    right = c.add_component("pod", parent=wing.id, name="右短舱")
    right.params.update({"y_pos": -3.20, "x_pos": 3.00, "length": 1.80})
    for a, b in ((fus.id, wing.id), (fus.id, ht.id), (fus.id, vt.id),
                 (wing.id, left.id), (wing.id, right.id), (ht.id, vt.id)):
        c.add_connection(a, b)
    return c


TEMPLATES = {"blank": ("空白算例", template_blank), "ga": ("固定翼通用飞机", template_ga)}
