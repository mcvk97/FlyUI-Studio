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

import os
import re

import uuid
from dataclasses import dataclass, field
from typing import NamedTuple

from core.errors import CommandError

SCHEMA_VERSION = 2

# Windows 文件名禁用字符（与界面层 safe_dirname 同一口径）
_ILLEGAL_CHARS = '<>:"/\\|?*'


def safe_filename(name):
    """把算例名变成合法文件名（不含扩展名）。

    算例名同时是目录名与核心 vsp3 文件名（FR-PRJ-04），所以清洗规则
    必须只有一份实现：界面用它预览目录，命令层用它拼 vsp3 路径。
    """
    out = "".join("_" if (c in _ILLEGAL_CHARS or ord(c) < 32) else c
                  for c in (name or "")).strip()
    out = out.rstrip(". ")
    return out or "未命名算例"


# 产品版本：与 flyui/VERSION 的 VERSION= 保持一致（领域层不做 IO，故用常量）
APP_VERSION = "0.2.0"

# 部件原型：机身 / 翼面 / 短舱 / 螺旋桨（旋翼 rotor 保留枚举，V1.5 实现）
MODULES = ("fuselage", "wing", "pod", "prop")

# 翼面按 role 区分主翼/平尾/垂尾
ROLES = ("main_wing", "htail", "vtail")

# 构型边界：**已取消数量限制**（2026-11-07 用户要求）。
# 原来这里是 FR-MDL-20R 的"1 机身 + 1 主翼 + ≤2 尾翼 + ≤4 短舱"，
# 同类部件加第二个就报 E_PARAM_RANGE。现在同类部件可任意添加、任意复制，
# 实例参数互相独立。界面只显示"已用 N 个"，不再显示"N/上限"、不再置灰。
# 注意：校验与规则库目前只取同类部件的**第一个**做组合判定
# （check_param_sanity / interference），多实例的校验收敛是后续工作。

ROLE_LABELS = {
    "fuselage": "机身",
    "main_wing": "主翼",
    "htail": "平尾",
    "vtail": "垂尾",
    # pod 是 OpenVSP 的 POD 原型（只有长度 + 长径比，外形被锁成椭球），
    # 留给"吊舱/整流罩"这类不需要细调外形的件。
    "pod": "吊舱",
    # nacelle 是发动机短舱：唇口 / 最大直径 / 尾喷 三段可调的回转体。
    # 2026-11-16 新增——模板里的 Duct（脚本自定义几何）需要它来承载。
    "nacelle": "发动机短舱",
    "propeller": "螺旋桨",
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
    # kind="choice" 但允许手输（2026-11-14 用户确认：翼型要支持任意 NACA 四位）。
    # choices 从此只是**常用预设**，不再是白名单——模板要忠实还原原模型的
    # 0005/0010/0015/0018 这些翼型，靠 4 个预设必然被替换掉。
    free: bool = False

    @property
    def is_choice(self):
        return self.kind == "choice"


# 参数元数据：一处声明，四处受益（校验 / 表单 / 文档 / Agent）
# 分组用于面板折叠（FR-MDL-03）；impact 为"改它会牵连什么"（FR-MDL-10 的基础）
PARAM_SPECS = {
    "main_wing": [
        ParamSpec("span", "翼展", "m", 1.0, 80.0, 11.0,
                  "左右翼尖之间的总距离", "总体参数",
                  "决定升力面积与展弦比；同时带动短舱展向位置按比例跟随"),
        ParamSpec("root_chord", "根弦长", "m", 0.1, 20.0, 1.60,
                  "翼根处的前后长度", "总体参数",
                  "与梢弦长共同决定机翼面积、平均气动弦长与尾翼力臂起算点"),
        ParamSpec("tip_chord", "梢弦长", "m", 0.05, 20.0, 0.90,
                  "翼尖处的前后长度", "总体参数",
                  "影响梢根比与失速先从翼根还是翼尖开始"),
        ParamSpec("sweep", "后掠角", "deg", -30.0, 60.0, 3.0,
                  "前缘向后倾斜的角度", "总体参数",
                  "影响气动中心前后位置，尾翼力臂需随之复核"),
        ParamSpec("twist", "扭转角", "deg", -10.0, 10.0, 0.0,
                  "翼尖相对翼根的几何扭转", "总体参数",
                  "改变展向升力分布，不改变外形尺寸"),
        ParamSpec("dihedral", "上反角", "deg", -10.0, 15.0, 5.0,
                  "翼面向上抬起的角度", "总体参数",
                  "影响横滚稳定性与翼尖离地高度，会改变整机总高"),
        ParamSpec("incidence", "安装角", "deg", -5.0, 10.0, 2.0,
                  "相对机身基准线的安装角度", "总体参数",
                  "决定巡航时机身俯仰姿态，与平尾安装角需配套"),
        ParamSpec("airfoil", "翼型", "", 0, 0, "NACA 2412",
                  "NACA 四位翼型，可选预设也可手输", "总体参数",
                  "改变厚度与弯度：厚度影响内部容积，弯度影响零升力矩",
                  kind="choice", free=True,
                  choices=("NACA 0012", "NACA 2412", "NACA 4412", "NACA 2415")),
        ParamSpec("x_pos", "X 位置（纵向）", "m", 0.0, 40.0, 3.30,
                  "翼根前缘距机头顶点的距离", "位置",
                  "机长变化时按比例跟随；改它等于整体前后移动机翼"),
        # 「Y 位置（横向）」已删（2026-11-14 用户确认）：
        # 主翼左右两片由**镜像**生成，平移 Y 只会让两半分开、中间裂缝
        # （实测 span=11、y=2 时 Y 范围 -7.5~7.5，中间空 4 m）。
        # 要双垂尾那种偏移件请用「垂尾」角色（它本来就单侧）。
        ParamSpec("z_pos", "Z 位置（垂向）", "m", -2.0, 3.0, -0.35,
                  "翼根高度（相对基准线）", "位置",
                  "决定上单翼 / 中单翼 / 下单翼，影响短舱离地间隙"),
    ],
    "htail": [
        ParamSpec("span", "翼展", "m", 0.5, 20.0, 4.10,
                  "平尾左右翼尖间距", "总体参数",
                  "决定纵向静稳定裕度，与尾容量相关"),
        ParamSpec("root_chord", "根弦长", "m", 0.1, 10.0, 1.10,
                  "平尾根部弦长", "总体参数",
                  "与梢弦长共同决定平尾面积"),
        ParamSpec("tip_chord", "梢弦长", "m", 0.05, 10.0, 0.70,
                  "平尾翼尖弦长", "总体参数",
                  "影响梢根比与尾翼失速特性"),
        ParamSpec("sweep", "后掠角", "deg", -10.0, 45.0, 8.0,
                  "平尾前缘后掠", "总体参数",
                  "影响平尾气动中心前后位置，进而改变力臂"),
        ParamSpec("dihedral", "上反角", "deg", -10.0, 10.0, 0.0,
                  "平尾上反", "总体参数",
                  "通常为 0；非零会带来轻微横航向耦合"),
        ParamSpec("incidence", "安装角", "deg", -6.0, 6.0, -1.0,
                  "相对机身基准线", "总体参数",
                  "与主翼安装角之差决定巡航配平所需的平尾偏度"),
        # 「尾部力臂」已改为**绝对 X 位置**（2026-11-14 用户要求）：
        # 力臂是"到主翼气动中心"的相对量，主翼一平移平尾就跟着走，
        # 用户要的是"各管各的"。改成前缘绝对坐标后，改主翼不再影响平尾。
        ParamSpec("x_pos", "X 位置（纵向）", "m", 0.0, 60.0, 7.63,
                  "平尾根前缘距机头顶点的距离", "位置",
                  "机长变化时按比例跟随；改它等于整体前后移动平尾"),
        # 「Y 位置（横向）」已删：平尾同样是镜像件，见 main_wing 的说明。
        ParamSpec("z_pos", "Z 位置（垂向）", "m", -2.0, 3.0, 0.15,
                  "平尾高度", "总体参数",
                  "决定 T 尾 / 常规尾，影响垂尾受平尾下洗"),
        ParamSpec("airfoil", "翼型", "", 0, 0, "NACA 0012",
                  "NACA 四位翼型，可选预设也可手输", "总体参数",
                  "对称翼型零升力矩为零，配平更简单",
                  kind="choice", free=True,
                  choices=("NACA 0012", "NACA 0009", "NACA 2412")),
    ],
    "vtail": [
        ParamSpec("height", "垂尾高度", "m", 0.3, 8.0, 1.60,
                  "垂尾从根部到顶端的高度", "总体参数",
                  "决定航向静稳定裕度，同时影响整机总高"),
        ParamSpec("root_chord", "根弦长", "m", 0.1, 10.0, 1.30,
                  "垂尾根部弦长", "总体参数",
                  "与梢弦长共同决定垂尾面积"),
        ParamSpec("tip_chord", "梢弦长", "m", 0.05, 10.0, 0.70,
                  "垂尾顶端弦长", "总体参数",
                  "影响梢根比与方向舵有效面积"),
        ParamSpec("sweep", "后掠角", "deg", -10.0, 60.0, 22.0,
                  "垂尾前缘后掠", "总体参数",
                  "影响垂尾气动中心高度与尾旋改出特性"),
        ParamSpec("x_pos", "X 位置（纵向）", "m", 0.0, 60.0, 7.78,
                  "垂尾根前缘距机头顶点的距离", "位置",
                  "机长变化时按比例跟随；与平尾各自独立"),
        # 布局（2026-11-14）：垂尾可能是单片（常规）也可能是**左右对称两片**
        # （双垂尾 / V 尾）。以前写死"关镜像"，双垂尾只能靠 y 偏移硬凑，
        # 结果半片都建不出来（y 偏移写不进几何）。
        ParamSpec("sym", "布局", "", 0, 0, "单侧",
                  "单片垂尾还是左右对称两片", "总体参数",
                  "「左右对称」= 以机身中心线镜像出另一片（双垂尾）；"
                  "单片就选「单侧」",
                  kind="choice", choices=("单侧", "左右对称")),
        ParamSpec("y_pos", "Y 位置（横向）", "m", -10.0, 10.0, 0.0,
                  "垂尾所在的横向位置", "位置",
                  "单侧：整片垂尾的横向偏移（双垂尾机型给 ± 两个部件）；"
                  "左右对称：镜像基准到中心线的距离"),
        ParamSpec("z_pos", "Z 位置（根部高度）", "m", -1.0, 2.0, 0.10,
                  "垂尾根部离基准线的高度", "位置",
                  "上移可避开平尾下洗，但增加整机高度"),
        ParamSpec("airfoil", "翼型", "", 0, 0, "NACA 0012",
                  "NACA 四位翼型，可选预设也可手输", "总体参数",
                  "对称翼型零升力矩为零",
                  kind="choice", free=True,
                  choices=("NACA 0012", "NACA 0009")),
    ],
    "fuselage": [
        ParamSpec("length", "机身长度", "m", 1.0, 60.0, 8.50,
                  "机头顶点到机尾末端的总长", "总体参数",
                  "硬联动：机翼纵向位置、尾翼力臂、短舱纵向位置按比例跟随"),
        # 2026-11-14：机身位置参数（用户对比 F-16 时提的"部件数不全"）。
        # 以前删掉这一组是因为"改了包围盒不动"——**那是写错了模式**：
        # OpenVSP 机身只有在 `Abs_Or_Relitive_flag=0`（相对模式）下才认 X_Location，
        # 默认的绝对模式（1）对机身无效。实测 flag=0 + X_Location=10 → 包围盒 10..14。
        # 有了位置，进气道/座舱盖/发动机吊挂这些"附属机身件"才摆得回机身中段。
        ParamSpec("x_pos", "X 位置（纵向）", "m", -20.0, 60.0, 0.0,
                  "机身原点（机头顶点）距整机基准的距离", "位置",
                  "多机身件（机身/进气道/座舱盖）靠它各就各位"),
        ParamSpec("y_pos", "Y 位置（横向）", "m", -10.0, 10.0, 0.0,
                  "机身轴线相对对称面的横向偏移", "位置",
                  "双机身布局用；单机身恒为 0"),
        ParamSpec("z_pos", "Z 位置（垂向）", "m", -3.0, 6.0, 0.0,
                  "机身轴线相对基准线的高度", "位置",
                  "上单翼/背负式进气道这类布局会用到"),
        # 「最大宽度 / 最大高度」已删（2026-11-07 用户确认）：机身形面**完全由截面决定**，
        # 这两个数只当"给新截面铺初值的基准"，而它当参数存在时改了整体几何不动
        # （实测 1.15→4.00，包围盒恒 1.1500×1.5500），属于典型空转参数。
        # 现在它们是内部常量（DEFAULT_FUSELAGE_WIDTH/HEIGHT + fuselage_size_fallback）。
        # 头部/尾部比例、整体截面形状/圆角半径也都已删，理由同上。
    ],
    "pod": [
        ParamSpec("length", "短舱长度", "m", 0.5, 12.0, 2.60,
                  "短舱总长", "总体参数",
                  "决定短舱长径比，影响进气与尾喷整流"),
        ParamSpec("max_diameter", "最大直径", "m", 0.2, 5.0, 0.85,
                  "短舱包络直径", "总体参数",
                  "影响短舱与机翼的安装间距（需 ≥ 直径 5%）"),
        ParamSpec("x_pos", "X 位置（纵向）", "m", 0.0, 60.0, 3.60,
                  "短舱前端距机头顶点的距离", "总体参数",
                  "机长变化时按比例跟随；相对机翼前缘的位置受其影响"),
        ParamSpec("y_pos", "Y 位置（横向）", "m", -20.0, 20.0, 3.20,
                  "短舱中心距对称面的距离（负值为右侧）", "位置",
                  "翼展变化时按比例跟随；超出半翼展会给出越界提示"),
        ParamSpec("z_pos", "Z 位置（垂向）", "m", -3.0, 3.0, -0.15,
                  "短舱中心高度", "总体参数",
                  "负值往下挂；过低会与地面或翼下起落架冲突"),
        ParamSpec("mount", "安装方式", "", 0, 0, "翼吊",
                  "用于报告与连接判定，不改变几何", "总体参数",
                  "机身两侧或尾部安装时，与机翼的连接关系应改为不声明",
                  kind="choice",
                  choices=("翼吊", "机身两侧", "尾部")),
    ],
    # 发动机短舱（2026-11-16 新增）：唇口 / 最大直径 / 尾喷 三段回转体。
    # 与 pod 的分工：pod 只有长度 + 长径比，外形被内核锁成椭球，做不出"唇口细、
    # 中段粗、尾喷收"的短舱感；短舱也挂得上螺旋桨（同一 x 位置）。
    # 内核实现见 worker.build_nacelle（复用机身多截面放样器，三截面全为「圆」）。
    "nacelle": [
        ParamSpec("length", "短舱长度", "m", 0.5, 12.0, 3.80,
                  "唇口前缘到尾喷后缘的总长", "总体参数",
                  "真实涡扇短舱的长径比约 1.5~1.8；过短会显得像吊舱"),
        ParamSpec("max_diameter", "最大直径", "m", 0.2, 5.0, 2.20,
                  "中段最大直径（一般位于唇口之后 30% 处）", "总体参数",
                  "决定短舱包络与离地间隙；应略大于螺旋桨直径"),
        ParamSpec("lip_diameter", "唇口直径", "m", 0.1, 5.0, 1.65,
                  "进气唇口的外径", "总体参数",
                  "比螺旋桨直径略大即可；大于最大直径时内核会夹到最大直径"),
        ParamSpec("exit_diameter", "尾喷直径", "m", 0.1, 5.0, 1.20,
                  "尾喷口外径", "总体参数",
                  "体现涵道比：大涵道比短舱的尾喷口明显细于最大直径"),
        ParamSpec("sym", "布局", "", 0, 0, "单侧",
                  "只画一片，还是以机身中心线镜像出左右两片", "总体参数",
                  "「左右对称」= 翼吊双发的常见情形（一件管左右两个短舱）",
                  kind="choice", choices=("单侧", "左右对称")),
        ParamSpec("x_pos", "X 位置（纵向）", "m", 0.0, 60.0, 3.60,
                  "唇口前缘距机头顶点的距离", "总体参数",
                  "机长变化时按比例跟随；应与机翼前缘错开一点"),
        ParamSpec("y_pos", "Y 位置（横向）", "m", -20.0, 20.0, 3.20,
                  "短舱轴线距对称面的距离（负值为右侧）", "位置",
                  "翼展变化时按比例跟随；「左右对称」时这里取正的一侧"),
        ParamSpec("z_pos", "Z 位置（垂向）", "m", -3.0, 3.0, -0.15,
                  "短舱轴线高度", "总体参数",
                  "负值往下挂；过低会与地面或翼下起落架冲突"),
    ],
    # 螺旋桨（2026-11-07 新增）。映射路径全部实测过，见 worker.build_prop：
    # 直径 → Design.Diameter（半径 = D/2）、叶片数 → Design.NumBlade、
    # 桨距角 → Design.Beta34、预锥角 → Design.Precone、首叶方位 → Design.Rotate、
    # 旋转方向 → Design.ReverseFlag。
    # ⚠ 内核口径：PROP 的几何只在**首次 Update** 时按参数生成，之后改参数不重建；
    # 所以本软件每次都从零建模型（ClearVSPModel → 设参 → 一次 Update），天然正确。
    "propeller": [
        # 上限 25 m（原 10）：直升机旋翼直径普遍 10~20 m（S-97 主旋翼 10.36、
        # CH-53K 24 m），10 这个数会直接把旋翼夹小（2026-11-15）。
        ParamSpec("max_diameter", "螺旋桨直径", "m", 0.2, 25.0, 1.90,
                  "桨叶扫掠圆的直径（半径 = 直径/2）", "总体参数",
                  "决定桨盘面积与离地间隙；短舱直径要与之匹配"),
        ParamSpec("num_blade", "叶片数", "片", 2, 12, 3,
                  "桨叶数量", "总体参数",
                  "影响实度与噪声；每片桨叶是独立曲面，数量直接改面数"),
        ParamSpec("beta34", "桨距角（0.75R）", "deg", -20.0, 90.0, 25.0,
                  "在 0.75 倍半径处的桨叶安装角", "总体参数",
                  "决定吸收功率与拉力；定距桨的设计点参数"),
        ParamSpec("precone", "预锥角", "deg", -15.0, 15.0, 0.0,
                  "桨叶相对旋转平面的前后倾角", "总体参数",
                  "用于调桨尖与机身的间距，会小幅改变桨盘轴向长度"),
        # 桨盘朝向（2026-11-14）：一条参数救活/旋翼类模板（S-97、倾斜翼）。
        # OpenVSP 的 PROP 原生桨盘在 Y-Z 平面（轴线沿 X = 螺旋桨朝前），
        # 绕 Y 转 90° 才是水平桨盘（直升机旋翼）。实测包围盒
        # (0.2, 3.11, 3.59) → (3.59, 3.11, 0.2)，与源文件 Y_Rotation 一致。
        # 布局（2026-11-15）：源文件里的螺旋桨常是**镜像件**（JOBY 的三个桨
        # Sym_Planar_Flag 都是 2，左右各一片）。以前写死单侧，翼展差 11.5%。
        ParamSpec("sym", "布局", "", 0, 0, "单侧",
                  "整桨只画一片，还是以机身中心线镜像出左右两片", "总体参数",
                  "「左右对称」= 镜像（eVTOL 的翼尖桨、双侧推进桨）；"
                  "单片就选「单侧」",
                  kind="choice", choices=("单侧", "左右对称")),
        ParamSpec("disc_tilt", "桨盘倾角", "deg", 0.0, 90.0, 0.0,
                  "桨盘相对机身轴线的倾斜角", "总体参数",
                  "0° = 竖直（螺旋桨朝前，固定翼用）；90° = 水平（旋翼朝上，"
                  "直升机/eVTOL 用）。中间值可用于倾转旋翼"),
        ParamSpec("rotate", "首叶方位角", "deg", 0.0, 360.0, 0.0,
                  "第 1 片桨叶的周向位置", "总体参数",
                  "只改周向摆放，便于与机身/短舱对齐，不改尺寸"),
        ParamSpec("reverse", "旋转方向", "", 0, 0, "正向",
                  "正视前方时的旋转方向", "总体参数",
                  "反向用于对转桨或修正扭矩方向；不改变外形尺寸",
                  kind="choice",
                  choices=("正向", "反向")),
        ParamSpec("x_pos", "X 位置（纵向）", "m", 0.0, 60.0, 3.60,
                  "桨盘中心距机头顶点的距离", "总体参数",
                  "机长变化时按比例跟随；应与短舱前端衔接"),
        ParamSpec("y_pos", "Y 位置（横向）", "m", -20.0, 20.0, 3.20,
                  "桨盘中心距对称面的距离（负值为右侧）", "总体参数",
                  "翼展变化时按比例跟随；超出半翼展会给出越界提示"),
        ParamSpec("z_pos", "Z 位置（垂向）", "m", -3.0, 3.0, -0.15,
                  "桨盘中心高度", "总体参数",
                  "负值往下挂；过低会与地面冲突"),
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
# ---- 参数分组归口（2026-11-08 用户要求）----
# 设计参数统一成三类：位置 / 总体参数 / 截面编辑。
#   · 位置：三向坐标（按坐标轴方向命名），平尾/垂尾的「力臂」也是纵向定位，一并归入
#   · 总体参数：其余全部（尺寸、角度、翼型、安装方式…）
#   · 截面编辑：逐截面/逐段的字段，由「截面编辑」区单独呈现，不在这里
# 用一次归口而不是逐条手改：参数表是数据，靠字面量维护迟早又出现
# "同一个概念两种分组名"（之前就有 总体/平面形状/安装/翼型与网格 四套并存）。
POSITION_CN = {"x_pos": "X 位置（纵向）",
               "y_pos": "Y 位置（横向）",
               "z_pos": "Z 位置（垂向）"}
# 「力臂」(arm) 已并入 x_pos（2026-11-14），旧算例在 _drop_deprecated_params
# 里换算成绝对 X，不留第二种纵向口径。


def _normalize_param_groups():
    for role, specs in list(PARAM_SPECS.items()):
        fixed = []
        for spec in specs:
            if spec.key in POSITION_CN:
                fixed.append(spec._replace(group="位置", cn=POSITION_CN[spec.key]))
            else:
                fixed.append(spec._replace(group="总体参数"))
        PARAM_SPECS[role] = fixed


_normalize_param_groups()


DEFAULT_MATERIAL = {"fuselage": "复合材料", "wing": "复合材料", "pod": "铝合金",
                    "prop": "铝合金"}

# 部件的三向位置参数（绝对坐标，单位 m，原点在机头顶点、对称面、机身基准高度）
POSITION_KEYS = ("x_pos", "y_pos", "z_pos")


def ref_point(role, params):
    """部件**自身原点**（父子"相对位置"的基准），绝对坐标系。

    口径（2026-11-07 用户确认"父件自身原点"）：
        机身      → 机头顶点，即坐标原点 (0,0,0)
        翼面/垂尾 → 前缘根部中点 (x_pos, 0, z_pos)：与"纵向位置"同一个量
        短舱      → 几何中心 (x_pos + 长度/2, y_pos, z_pos)：短舱从 x_pos 向后长
        螺旋桨    → 桨盘中心 (x_pos, y_pos, z_pos)

    为什么基准跟着 role 走而不是一律取包围盒中心：
        机身用"机头顶点"才和全机坐标一致（用户心里的 x=0 就是机头），
        翼面用"前缘根部"才和它自己的 x_pos 一致。统一取中心反而处处要换算。
    """
    p = params or {}
    x = float(p.get("x_pos") or 0.0)
    y = float(p.get("y_pos") or 0.0)
    z = float(p.get("z_pos") or 0.0)
    if role == "fuselage":
        return (0.0, 0.0, 0.0)
    if role in ("main_wing", "htail", "vtail"):
        return (x, 0.0, z)
    if role == "pod":
        return (x + float(p.get("length") or 0.0) / 2.0, y, z)
    if role == "nacelle":
        # 短舱从唇口（x_pos）往后长，基准与吊舱同一套口径
        return (x + float(p.get("length") or 0.0) / 2.0, y, z)
    return (x, y, z)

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
             (("main_wing", "x_pos"), ("htail", "x_pos"),
              ("vtail", "x_pos"), ("pod", "x_pos"), ("nacelle", "x_pos")),
             "机长变化 → 机翼/尾翼/短舱纵向位置按比例跟随"),
    LinkRule(("main_wing", "span"),
             (("pod", "y_pos"), ("nacelle", "y_pos")),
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
    # 用户显式改过的参数键（FR-IO-07 覆盖层合并依据）。
    # 只有它里面列出的键才有资格盖掉 vsp3 反解值：没改过的参数必须跟随几何文件，
    # 否则"在 OpenVSP 里改了翼展、回 FlyUI 却还是旧值"。
    touched: list = field(default_factory=list)

    @property
    def module(self):
        """原型类型（fuselage / wing / pod / prop），由 role 派生，不单独存储。"""
        if self.role == "fuselage":
            return "fuselage"
        if self.role in ("pod", "nacelle"):
            return "pod"
        if self.role == "propeller":
            return "prop"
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
        if self.touched:
            d["touched"] = sorted(set(self.touched))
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
            touched=list(d.get("touched") or []),
        )


# 中文名 → 内部名 的反查（保证界面永不出现英文参数名）
CN_ALIAS = {}
for _role, _specs in PARAM_SPECS.items():
    for _spec in _specs:
        CN_ALIAS.setdefault(_spec[1], _spec[0])


# 逐截面/逐段的分组名（"第1截面""第3段"）。界面据此把这些行交给「截面编辑」区，
# 不再混进整体参数分组。**必须用正则**：按前缀 + rstrip 判断会在术语
# 从"第1站位"改成"第1截面"后失效（rstrip("站位段") 削不掉"面"），
# 结果是逐截面参数又冒出来一遍，与截面编辑区完全重复。
SECTION_GROUP_RE = re.compile(r"^第\d+(截面|段|站位)$")


def is_section_group(name):
    return bool(SECTION_GROUP_RE.match(name or ""))


# 已废弃的参数键：打开旧算例时直接删除（2026-11-07 参数整理）。
DEPRECATED_PARAMS = (
    # 2026-11-07 第一次整理：空转参数
    "n_sections", "xsec_width", "xsec_height",
    # 2026-11-07 第二次整理：头尾比例（改由逐截面宽高决定）、
    # 整体截面形状/圆角（改由逐截面 shape + 各形状自己的圆角字段决定）
    "nose_ratio", "tail_ratio", "xsec_shape", "fillet",
    # 2026-11-07 第三次整理（实测为空转/重复）：
    #   max_width / max_height —— 只在"新建截面"时当基准，改它整体几何不动
    #   radius_tr —— 内核没有独立的 TR 圆角参数，与 corner_radius 写同一个
    #                RoundRectXSec_Radius（实测枚举无 RadiusTR），是重复参数
    "max_width", "max_height", "radius_tr",
    # 2026-11-08：展向/弦向分段数从"部件参数"改成"显示区→网格密度"档位
    # （它本来就空转；现在由 Tess 真正生效，且是整机级设置，不该按部件存）
    "spar_segments", "chord_segments",
)

# 机身"基准宽高"：机身形面由逐截面参数决定，这两个数只剩两个用途——
#   ① 新建截面时铺初值；② 旧算例缺某截面宽高时兜底。
# 所以它们是内部常量，不是用户参数（删参数的原因见 PARAM_SPECS["fuselage"]）。
DEFAULT_FUSELAGE_WIDTH = 1.15
DEFAULT_FUSELAGE_HEIGHT = 1.55


def fuselage_size_fallback(params):
    """缺截面尺寸时用的基准宽高：取现有截面里**最宽/最高**的那一截。

    为什么不用平均值：新建截面要跟"最粗的一截"对齐，看起来才是同一个机身；
    取平均会让新截面比现有最宽处细一截，重建后像被掐了一刀。
    参数里一个截面尺寸都没有时（老算例/手工构造）才退回默认常量。
    """
    ws, hs = [], []
    for k, v in (params or {}).items():
        if not isinstance(v, (int, float)):
            continue
        if k.endswith("_width"):
            ws.append(float(v))
        elif k.endswith("_height"):
            hs.append(float(v))
    return (max(ws) if ws else DEFAULT_FUSELAGE_WIDTH,
            max(hs) if hs else DEFAULT_FUSELAGE_HEIGHT)


# ---------------------------------------------------------------- 逐段 / 逐截面

# 截面参数：**一个概念只有一个键**（sec_count）。
#
# 术语（2026-11-07 统一）：
#   截面 = OpenVSP 的 XSec，一个横剖面；机身的一串截面叫"站位"，但界面上统一叫"截面"
#   段   = 翼面上相邻两个截面之间的区间；n 段 = n+1 个截面，交界截面被两段共用
# 所以翼面用"段数"，机身用"截面数"——两者是同一个键，只是量纲含义不同。
# 键名沿用既有约定：翼面已有 spar_segments（展向分段数，网格密度用），
# 所以这里叫 sec_count，不叫 n_sections。
SEG_COUNT_SPEC = {
    "main_wing": ParamSpec("sec_count", "段数", "", 1, 6, 1,
                           "机翼分成几段（内段/外段…）。n 段 = n+1 个截面，交界截面共用",
                           "分段",
                           "加段后每段默认继承整体参数，可在下方逐段微调"),
    "htail": ParamSpec("sec_count", "段数", "", 1, 6, 1,
                       "平尾分成几段（n 段 = n+1 个截面）", "分段",
                       "加段后每段默认继承整体参数，可在下方逐段微调"),
    "vtail": ParamSpec("sec_count", "段数", "", 1, 6, 1,
                       "垂尾分成几段（n 段 = n+1 个截面）", "分段",
                       "加段后每段默认继承整体参数，可在下方逐段微调"),
    # 机身的默认值是 3 —— OpenVSP 原生就是 3 个中间截面（加首尾两个尖头共 5 个）。
    # 默认值必须与内核原生一致，否则每次重建都会多插站位，白白多花时间、
    # 还会把机身长度算错。
    # 机身的"截面数"不在参数分组里出现——它直接在「截面编辑」区由
    # 「＋新增截面 / ×删除截面」控制（2026-11-22 取消了那个数字框）。
    # 上限 24（原 12）：F-16 机身中间就有 11 个站位，12 这个数眼看要被顶住；
    # 真实机型（轰炸机/运输机）机身站位常到 15~20，反解时被截断就是"少截面"。
    # 下限 0（2026-11-22 用户要求，与 OpenVSP 一致）：删到 0 时只剩机头点与
    # 机尾点两个截面，仍能放样（外形退化成直筒），OpenVSP 也允许。
    # 之前写 3 的顾虑是保真度——F-16 座舱盖源文件只有 1 个中间截面，
    # 按 1 个重建时三点放样会外鼓（体积差 17%），所以旧反解会自动补到 3。
    # 那是**反解策略**，不该变成界面上的硬下限；用户自己删截面是明确意图，
    # 现在放开。反解侧仍在 vsp3_map 里保留"<3 按 3 补齐并记 notes"的做法。
    "fuselage": ParamSpec("sec_count", "截面数", "", 0, 24, 3,
                           "沿机身长度排列几个控制截面（不含首尾两个端点）",
                           "截面编辑",
                           "改数量后每个截面可单独给宽高与形状；位置按等分排布，可拖动调整"),
}

# 翼段逐段参数模板。键 = 段内字段名，最终键 = `sec{段号}_{字段}`。
# 字段名不带"段"字——显示时统一拼成"第N段X"，重复会变成"第1段段展长"。
WING_SECTION_FIELDS = (
    ("span", "展长", "m", 0.2, 40.0, "该段从根到梢的展向长度"),
    ("root_chord", "根弦", "m", 0.05, 20.0, "该段起始处的弦长"),
    ("tip_chord", "梢弦", "m", 0.05, 20.0, "该段结束处的弦长"),
    ("sweep", "后掠", "deg", -30.0, 60.0, "该段前缘后掠角"),
    ("dihedral", "上反", "deg", -10.0, 15.0, "该段的上反角"),
    ("twist", "扭转", "deg", -10.0, 10.0, "该段相对根部的几何扭转"),
)

# 机身每个截面都有两个"共性"字段：位置与垂向偏心。
# 宽/高/圆角/指数这些**取决于形状**，见下面的 FUSELAGE_SHAPE_FIELDS。
# 两个"聚类"参数直接对应 OpenVSP 每个 XSec 上的 Fwd. Cluster / Aft. Cluster：
# 控制本截面到相邻截面之间的曲面过渡是"贴着一侧走"还是"均匀过渡"。
# 它们与"头部/尾部长度比例"不是一回事——后者是整机级的收缩比例（已删），
# 这里是逐截面的曲面形状参数（保留）。
FUSELAGE_COMMON_FIELDS = (
    ("xloc", "X 轴位置（占机身长）", "", 0.0, 1.0,
     "该截面在机身上的相对位置：0 = 机头，1 = 机尾"),
    # 横向偏心（2026-11-22 用户要求："所有截面都要有 x、y、z"）。
    # 与 zoff 同一口径：存米，内核按"占机身长百分比"折算后写 YLocPercent。
    ("yoff", "Y 轴位置", "m", -3.0, 3.0,
     "该截面中心相对机身轴线的横向偏移（正值向右）"),
    ("zoff", "Z 轴位置", "m", -3.0, 3.0,
     "该截面中心相对机身轴线的高度偏移（正值向上）"),
    ("fwd_cluster", "前段聚拢", "", 0.001, 1.0,
     "本截面与前一截面之间的曲面过渡：1 = 均匀过渡，越小越贴近前一截面"),
    ("aft_cluster", "后段聚拢", "", 0.001, 1.0,
     "本截面与后一截面之间的曲面过渡：1 = 均匀过渡，越小越贴近后一截面"),
)

# 按形状区分的截面参数（2026-11-07）。
#
# 依据是 OpenVSP 各 XSec 形状的真实参数集（逐个探测过）：
#   点 XS_POINT          —— 没有任何尺寸参数
#   圆 XS_CIRCLE         —— 只有一个 Circle_Diameter
#   椭圆 XS_ELLIPSE      —— Ellipse_Width / Ellipse_Height
#   超椭圆 XS_SUPER_ELLIPSE —— 宽/高 + Super_M / Super_N（还有上下分开的指数）
#   圆角矩形 XS_ROUNDED_RECTANGLE —— 宽/高 + 四角圆角 + 斜切/梯形度
# 以前不管什么形状都只给"宽/高"两个值：选圆时用同一参数写两遍（后写的赢）、
# 选超椭圆时缺 M/N（等于退化成椭圆）、选圆角矩形时圆角是整机一个。
#
# 字段格式：(键, 中文名, 单位, 最小, 最大, 说明, 高级?)
# "高级"字段默认折叠，避免一屏几十个滑杆。
FUSELAGE_SHAPE_FIELDS = {
    "点": (),
    # 2026-11-14：通用机身截面（XS_GENERAL_FUSE）。F-16 这类机身的 11 个中间截面
    # 全是这个类型——除了宽高，上下左右各有一条独立曲线，所以能做出"扁机身 + 边条"。
    # 只开放 10 个主控参数：四组曲线各 40 多个细参数不摊到界面上，反解时按原值写入。
    "通用": (
        ("width", "宽", "m", 0.05, 20.0, "截面的最大宽度", False),
        ("height", "高", "m", 0.05, 20.0, "截面的最大高度", False),
        ("top_str", "上部丰满度", "", 0.0, 2.0,
         "0=贴近顶部尖形，1=饱满（默认）", True),
        ("bot_str", "下部丰满度", "", 0.0, 2.0, "0=扁平底，1=饱满", True),
        ("low_str", "下侧丰满度", "", 0.0, 2.0, "下半部左右两侧的过渡", True),
        ("up_str", "上侧丰满度", "", 0.0, 2.0, "上半部左右两侧的过渡", True),
        ("corner_radius", "切角半径", "", 0.0, 1.0, "侧边与上下表面的过渡圆角", True),
        ("max_width_loc", "最宽处位置", "", -1.0, 1.0,
         "最宽处相对中心的高度比例，0=居中，负值偏下", True),
        ("top_tan_angle", "顶部切线角", "deg", 0.0, 90.0,
         "顶面在侧边的切线角：90=竖直过渡，越小越像边条", True),
        ("bot_tan_angle", "底部切线角", "deg", 0.0, 90.0,
         "底面在侧边的切线角：90=竖直过渡，越小越扁平", True),
    ),
    "圆": (
        ("diameter", "直径", "m", 0.05, 20.0, "圆形截面的直径", False),
    ),
    "椭圆": (
        ("width", "宽", "m", 0.05, 20.0, "椭圆截面的宽度", False),
        ("height", "高", "m", 0.05, 20.0, "椭圆截面的高度", False),
    ),
    "超椭圆": (
        ("width", "宽", "m", 0.05, 20.0, "截面的宽度", False),
        ("height", "高", "m", 0.05, 20.0, "截面的高度", False),
        ("m_exp", "M 指数", "", 2.0, 10.0, "上下方向的方度：2=椭圆，4≈圆角方，越大越接近矩形", False),
        ("n_exp", "N 指数", "", 2.0, 10.0, "左右方向的方度：2=椭圆，越大越方", False),
        ("m_exp_bot", "M 指数（下）", "", 2.0, 10.0, "下半部的 M 指数；仅当上下不对称时生效", True),
        ("n_exp_bot", "N 指数（下）", "", 2.0, 10.0, "下半部的 N 指数", True),
        ("max_width_loc", "最宽处位置", "", -1.0, 1.0, "最宽处相对中心的高度比例，0=居中", True),
        ("top_bot_sym", "上下对称", "", 0.0, 1.0, "1=上下对称（默认）；0=上下分别用各自指数", True),
    ),
    "圆角矩形": (
        ("width", "宽", "m", 0.05, 20.0, "矩形截面的宽度", False),
        ("height", "高", "m", 0.05, 20.0, "矩形截面的高度", False),
        ("corner_radius", "圆角半径", "m", 0.0, 5.0, "四个角的统一圆角半径", False),
        # 右上角原来有独立的 radius_tr，但内核没有 TR 参数（只有 BR/BL/TL），
        # 它和 corner_radius 写的是同一个 RoundRectXSec_Radius —— 已删（2026-11-07）。
        ("radius_br", "右下圆角", "m", 0.0, 5.0, "右下角单独圆角", True),
        ("radius_bl", "左下圆角", "m", 0.0, 5.0, "左下角单独圆角", True),
        ("radius_tl", "左上圆角", "m", 0.0, 5.0, "左上角单独圆角", True),
        ("radius_sym", "圆角对称类型", "", 0.0, 3.0, "0=各角独立，1/2=部分对称，3=四角相同（默认）", True),
        ("skew", "水平斜切", "", 0.0, 1.0, "顶边相对底边的水平偏移，0=不斜切", True),
        ("vskew", "垂直斜切", "", -1.0, 1.0, "左右边相对的高度偏移，0=不斜切", True),
        ("keystone", "梯形度", "", 0.0, 1.0, "顶边宽度相对底边的比例，0.5=矩形", True),
        ("key_corner", "梯形角点", "", 0.0, 1.0, "梯形收窄发生在哪个角", True),
    ),
}

# 逐站位的截面形状（机身专用）。
#
# 为什么单列：截面形状是**枚举**不是数值，不能塞进上面的数值字段模板。
# 它也是本轮新增的关键能力——此前机身只有"整体截面形状"一个选项，
# 所有中间截面一起切，做不出真实的机身型面（座舱段方圆、尾段椭圆）。
# 内核侧已实测：`ChangeXSecShape(sid, index, code)` 只改指定截面，其余不变。
FUSELAGE_SECTION_SHAPES = ("椭圆", "通用", "圆", "圆角矩形", "超椭圆", "点")

# 机身收缩曲线：只用于**给新截面铺初始宽高**，不再是可编辑参数。
# 数值沿用删掉参数前的默认值（头部 0.18 / 尾部 0.30），所以默认构型外形不变。
FUSELAGE_TAPER = (0.18, 0.30)


def _taper_scale(t, nose=FUSELAGE_TAPER[0], tail=FUSELAGE_TAPER[1]):
    """t∈[0,1] 处的截面尺寸系数（0=机头，1=机尾，中段最宽=1）。"""
    if t <= 0.5:
        head = 0.30 + nose * 1.5
        return head + (1.0 - head) * (t / 0.5)
    tailv = 0.20 + tail * 1.1
    return 1.0 + (tailv - 1.0) * ((t - 0.5) / 0.5)


def shape_fields(shape):
    """某形状下的字段元组（未知形状按椭圆）。"""
    return FUSELAGE_SHAPE_FIELDS.get(shape or "椭圆", FUSELAGE_SHAPE_FIELDS["椭圆"])


def ensure_section_shape_fields(params, idx, shape, base=None):
    """补齐某个截面在**当前形状**下需要的字段。

    切换形状时不能把旧形状的字段删掉（切回来还要用），只补缺的。
    缺省值按现有宽高推算：直径取宽高平均、圆角取短边的 15%、
    超椭圆指数取 2（=椭圆）、梯形度 0.5（=矩形）。
    """
    fields = shape_fields(shape)
    if not fields:
        return
    key = lambda f: _section_key("fuselage", idx, f)      # noqa: E731
    w = params.get(key("width"))
    h = params.get(key("height"))
    d = params.get(key("diameter"))
    if base:
        w = base[0] if w is None else w
        h = base[1] if h is None else h
    if w is None or h is None:
        fw, fh = fuselage_size_fallback(params)
        if w is None:
            w = d if d is not None else fw
        if h is None:
            h = d if d is not None else fh
    w, h = float(w), float(h)
    radius = round(min(w, h) * 0.15, 4)
    defaults = {
        "width": w, "height": h, "diameter": round((w + h) / 2.0, 4),
        "m_exp": 2.0, "n_exp": 2.0, "m_exp_bot": 2.0, "n_exp_bot": 2.0,
        "max_width_loc": 0.0, "top_bot_sym": 1.0,
        "corner_radius": radius,
        "radius_br": radius,
        "radius_bl": radius, "radius_tl": radius,
        "radius_sym": 3.0, "skew": 0.0, "vskew": 0.0,
        "keystone": 0.5, "key_corner": 1.0,
    }
    for f, _cn, _u, lo, _hi, _desc, _adv in fields:
        k = key(f)
        if k not in params:
            params[k] = round(float(defaults.get(f, lo)), 4)


# 逐翼段的翼型（翼面专用）。
#
# 内核侧已实测：每个翼段各有独立的 XSecCurve 参数组（组名 XSecCurve_N）。
# 但**按组名写入是陷阱**——值能读回但几何不动（实测厚度恒为 0.19984）；
# 真正生效的是按**参数 ID 顺序**定位（第 k 个 ThickChord 对应第 k 段）。
# 详见 infra/kernel/worker.py 的 _set_segment_airfoil。
WING_SECTION_AIRFOILS = ("NACA 0012", "NACA 2412", "NACA 4412", "NACA 2415")

# NACA 四位的定义域：弯度 1 位、弯度位置 1 位、厚度 2 位。
# 用户手输时统一成 "NACA 2412" 这种带空格的大写形式，好歹让参数表整齐。
NACA4_RE = re.compile(r"^\s*(?:NACA)?\s*(\d)\s*(\d)\s*(\d{2})\s*$", re.IGNORECASE)


def normalize_airfoil(text):
    """手输翼型 → (规范名, None) 或 (None, 错误说明)。

    只认 NACA 四位：内核 `parse_naca4` 就是按弯度/弯度位置/厚度三个连续量
    写进 OpenVSP 的 XSecCurve，别的系列（六系列、CST、翼型文件）没有对应
    参数，收进来只会静默变形。
    """
    m = NACA4_RE.match(str(text or ""))
    if not m:
        return None, "翼型应写成 NACA 四位数字，例如 NACA 2412"
    camber, loc, thick = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1 <= thick <= 40):
        return None, "相对厚度应在 1 ~ 40 之间（写成两位，如 12 表示 12%）"
    if camber == 0:
        loc = 0        # 对称翼型没有弯度位置，拼出 "0412" 是不存在的型号
    return "NACA %d%d%02d" % (camber, loc, thick), None


def _fuselage_all_fields():
    """机身截面的全部字段名（公共 + 所有形状的并集）。

    增删截面时要把这些键整段搬迁，所以必须覆盖**所有形状**，
    否则只搬当前形状的字段，切回别的形状会丢值。
    """
    names = [f for f, _cn, _u, _lo, _hi, _d in FUSELAGE_COMMON_FIELDS]
    names.append("shape")
    for shape in FUSELAGE_SHAPE_FIELDS.values():
        for f, _cn, _u, _lo, _hi, _d, _adv in shape:
            if f not in names:
                names.append(f)
    return names


def section_count(role, params):
    """该部件当前分几段（翼段 / 机身站位）。"""
    spec = SEG_COUNT_SPEC.get(role)
    if spec is None:
        return 0
    try:
        n = int(params.get(spec.key, spec.default))
    except (TypeError, ValueError):
        n = spec.default
    return max(spec.lo, min(spec.hi, n))


def _section_key(role, index, field):
    return "sec%d_%s" % (index, field)


def _dynamic_spec(role, key, params=None):
    """按键名反查逐段参数的规格（`sec2_span` → 第 2 段的展长）。

    机身字段**取决于该截面的形状**（圆只有直径、超椭圆有 M/N…），
    所以要把 params 传进来才能确定范围。不传时退化为在所有形状里找同名字段。

    除数值字段外，还认两类**枚举**逐段参数：
      sec{n}_shape   机身第 n 个截面的形状
      sec{n}_airfoil 翼面第 n 段的翼型
    它们不是数值，范围用 0/0 占位，取值由 choices 约束。
    """
    if not key.startswith("sec"):
        return None
    rest = key[3:]
    idx_str, _, field = rest.partition("_")
    if not idx_str.isdigit() or not field:
        return None
    idx = int(idx_str)
    if role in ("main_wing", "htail", "vtail"):
        for f, cn, unit, lo, hi, desc in WING_SECTION_FIELDS:
            if f == field:
                return ParamSpec(key, "第%d段%s" % (idx, cn), unit, lo, hi, 0.0,
                                 desc, "第%d段" % idx,
                                 "只影响第 %d 段，其余段不变" % idx)
        if field == "airfoil":
            return ParamSpec(key, "第%d段翼型" % idx, "", 0, 0, "NACA 2412",
                             "该段使用的翼型", "第%d段" % idx,
                             "只影响第 %d 段的翼型，其余段不变" % idx,
                             kind="choice", choices=WING_SECTION_AIRFOILS,
                             free=True)
        return None
    if role == "fuselage":
        for f, cn, unit, lo, hi, desc in FUSELAGE_COMMON_FIELDS:
            if f == field:
                return ParamSpec(key, "第%d截面%s" % (idx, cn), unit, lo, hi, 0.0,
                                 desc, "第%d截面" % idx,
                                 "只影响第 %d 个截面，其余截面不变" % idx)
        if field == "shape":
            return ParamSpec(key, "第%d截面形状" % idx, "", 0, 0, "椭圆",
                             "该截面的形状", "第%d截面" % idx,
                             "换形状后参数集随之变化（圆只有直径、超椭圆有 M/N…）",
                             kind="choice", choices=FUSELAGE_SECTION_SHAPES)
        # 形状相关字段：先按当前形状找，找不到再在各形状里搜同名（用于校验旧键）
        cur = "椭圆"
        if params:
            cur = params.get(_section_key(role, idx, "shape"), "椭圆")
        for shape_name in ([cur] + [x for x in FUSELAGE_SHAPE_FIELDS if x != cur]):
            for f, cn, unit, lo, hi, desc, _adv in shape_fields(shape_name):
                if f == field:
                    return ParamSpec(key, "第%d截面%s" % (idx, cn), unit, lo, hi, 0.0,
                                     desc, "第%d截面" % idx,
                                     "只影响第 %d 个截面，其余截面不变" % idx)
        return None
    return None


def dynamic_rows(role, params):
    """生成逐段/逐站位的参数行（界面表格用）。

    除了数值字段，逐段/逐站位还有两类**枚举**字段：
      sec{n}_shape   机身第 n 站位的截面形状
      sec{n}_airfoil 翼面第 n 段的翼型
    它们的 kind 是 "choice"，界面渲染成下拉而不是数字框。
    """
    rows = []
    count_spec = SEG_COUNT_SPEC.get(role)
    if count_spec is None:
        return rows
    n = section_count(role, params)
    is_wing = role in ("main_wing", "htail", "vtail")
    fields = (WING_SECTION_FIELDS if is_wing
              else FUSELAGE_COMMON_FIELDS if role == "fuselage" else ())
    unit_word = "段" if is_wing else "截面"
    for idx in range(1, n + 1):
        def _row(f, cn, unit, lo, hi, desc, kind="num", choices=(), advanced=False,
                 free=False):
            key = _section_key(role, idx, f)
            return {
                "key": key, "cn": "第%d%s%s" % (idx, unit_word, cn),
                "unit": unit, "min": lo, "max": hi,
                "default": params.get(key, 0.0),
                "desc": desc, "group": "第%d%s" % (idx, unit_word),
                "impact": "只影响第 %d %s，其余不变" % (idx, unit_word),
                "kind": kind, "choices": list(choices), "advanced": advanced,
                "free": free,
            }

        for f, cn, unit, lo, hi, desc in fields:
            # 翼面第 2 段起没有独立根弦（交界弦长 = 上一段梢弦），不出这一行
            if is_wing and f == "root_chord" and idx >= 2:
                continue
            rows.append(_row(f, cn, unit, lo, hi, desc))
        # 枚举逐段字段
        if is_wing:
            rows.append(_row("airfoil", "翼型", "", 0, 0, "该段使用的翼型",
                             kind="choice", choices=WING_SECTION_AIRFOILS,
                             free=True))
        elif role == "fuselage":
            # 形状先出现，后面跟着**该形状专属**的尺寸字段
            # （圆=直径、椭圆=宽/高、超椭圆=宽/高+M/N、圆角矩形=宽/高+圆角…）
            rows.append(_row("shape", "形状", "", 0, 0, "该截面的形状",
                             kind="choice", choices=FUSELAGE_SECTION_SHAPES))
            shape = params.get(_section_key(role, idx, "shape"), "椭圆")
            for f, cn, unit, lo, hi, desc, adv in shape_fields(shape):
                rows.append(_row(f, cn, unit, lo, hi, desc, advanced=adv))
    return rows


def user_params(params):
    """对外暴露的参数（去掉内部元数据）。

    `sec_touched` 记录"用户改过哪些逐段键"，是内部机制，
    不能出现在参数表、算例文件或几何参数里。
    """
    return {k: v for k, v in (params or {}).items() if k != "sec_touched"}


def param_spec(role, key, params=None):
    """按内部参数名查规格。

    逐段/逐站位参数（键名形如 `sec2_span`）不在静态 PARAM_SPECS 里，
    它们由 `dynamic_specs` 按当前段数动态生成。这里一并处理，
    否则界面上改了段数后参数行就找不到规格、无法校验。
    """
    for spec in PARAM_SPECS.get(role, []):
        if spec.key == key:
            return spec
    # 段数参数既不在 PARAM_SPECS 也不在逐段参数里，是独立的一档
    count_spec = SEG_COUNT_SPEC.get(role)
    if count_spec is not None and count_spec.key == key:
        return count_spec
    spec = _dynamic_spec(role, key, params)
    if spec is not None:
        return spec
    return None


def default_params(role):
    """新部件的默认参数。

    逐段参数不进这里：段的默认值由 `seed_section_params` 按整机
    基准值铺开（每个新段继承整体参数的值），保证加段后几何连续。
    但 `sec_count`（段数/站位数）要进——它是段数的唯一来源，
    不落盘的话下次打开算例就不知道该铺几段。
    """
    params = {spec.key: spec.default for spec in PARAM_SPECS.get(role, [])}
    count_spec = SEG_COUNT_SPEC.get(role)
    if count_spec is not None:
        params[count_spec.key] = count_spec.default
    return params


def param_table(role, params=None):
    """给界面用的参数表：中文名 + 单位 + 范围 + 说明 + 分组 + 影响提示。

    params 为该部件当前参数（可为 None）。传了就带上逐段/逐站位参数行——
    这些行的数量取决于段数，所以参数表必须跟着实际参数走，
    不能是静态表。
    """
    rows = []
    for spec in PARAM_SPECS.get(role, []):
        rows.append({
            "key": spec.key, "cn": spec.cn, "unit": spec.unit,
            "min": spec.lo, "max": spec.hi, "default": spec.default,
            "desc": spec.desc, "group": spec.group, "impact": spec.impact,
            "kind": spec.kind, "choices": list(spec.choices), "free": spec.free,
        })
    # 段数/截面数：插到它所属分组的**第一位**。
    # 机身"截面"分组里先说"几个截面"、再说形状/圆角，读起来才是由粗到细；
    # 直接 append 会排到"圆角半径"后面，看着像补丁。
    count_spec = SEG_COUNT_SPEC.get(role)
    if count_spec is not None:
        _row = {
            "key": count_spec.key, "cn": count_spec.cn, "unit": count_spec.unit,
            "min": count_spec.lo, "max": count_spec.hi, "default": count_spec.default,
            "desc": count_spec.desc, "group": count_spec.group,
            "impact": count_spec.impact, "kind": count_spec.kind,
            "choices": list(count_spec.choices),
        }
        pos = next((i for i, r in enumerate(rows)
                    if r["group"] == count_spec.group), None)
        if pos is None:
            rows.append(_row)
        else:
            rows.insert(pos, _row)
    rows.extend(dynamic_rows(role, params or {}))
    return rows


def param_groups(role, params=None):
    """按声明顺序返回 [(分组名, [参数行...])]，界面据此折叠。"""
    order, buckets = [], {}
    for row in param_table(role, params):
        g = row["group"]
        if g not in buckets:
            buckets[g] = []
            order.append(g)
        buckets[g].append(row)
    return [(g, buckets[g]) for g in order]


def seed_section_params(role, params, count):
    """按新的段数铺开/收缩逐段参数。

    **加段**时新段继承整体参数（翼展、根弦…），保证加段瞬间几何连续、
    不出现"突然多出一块"或"外形突变"。**减段**时直接丢掉超出范围的键，
    不留孤儿参数（留了会在参数表里变成看不见的脏数据）。

    铺开的值是"建议值"：它们只是把界面上的格子填上，让用户知道每段
    当前是多少。内核侧**只在用户显式改过某个键时**才采用逐段值，
    否则仍走整体参数推导的默认外形——否则铺开值和整体参数会打架，
    改一下整体参数却不生效。

    逐段参数的默认值由整机基准推算，不是拍脑袋的常数：
    翼段按展向等分，弦长按梢根比线性过渡；机身站位按长度等分，
    宽高按头尾收缩曲线取值——与内核侧的默认外形一致。
    """
    fields = (WING_SECTION_FIELDS if role in ("main_wing", "htail", "vtail")
              else FUSELAGE_COMMON_FIELDS if role == "fuselage" else ())
    if not fields:
        return

    if role in ("main_wing", "htail", "vtail"):
        total_span = float(params.get("span", params.get("height", 10.0)))
        root = float(params.get("root_chord", 1.5))
        tip = float(params.get("tip_chord", 0.8))
        sweep = float(params.get("sweep", 0.0))
        dihedral = float(params.get("dihedral", 0.0))
        twist = float(params.get("twist", 0.0))
        # 展向按等分铺开：每段承担 1/count 的半展（OpenVSP 的 Span 是半展）
        seg_span = max(0.05, total_span / 2.0 / count)
        for idx in range(1, count + 1):
            # 弦长按梢根比线性过渡：第 1 段根弦=整体根弦，末段梢弦=整体梢弦
            t0 = (idx - 1) / count
            t1 = idx / count
            chord_root = root + (tip - root) * t0
            chord_tip = root + (tip - root) * t1
            seed = {
                "span": seg_span,
                "root_chord": chord_root,
                "tip_chord": chord_tip,
                "sweep": sweep,
                "dihedral": dihedral,
                "twist": twist,
            }
            for f, _cn, _u, _lo, _hi, _d in fields:
                # 第 2 段起不铺根弦：交界截面的弦长与"上一段的梢弦"是同一个量，
                # 两处都给值只会打架（内核里后写的赢，前者等于空转）
                if f == "root_chord" and idx >= 2:
                    params.pop(_section_key(role, idx, f), None)
                    continue
                key = _section_key(role, idx, f)
                if key not in params:
                    params[key] = round(seed[f], 4)
            # 新段的翼型继承整体翼型（不铺一个写死的 NACA，
            # 否则整体翼型改了、新段的建议值还停在旧值，两边打架）
            key = _section_key(role, idx, "airfoil")
            if key not in params:
                params[key] = params.get("airfoil", "NACA 2412")
    else:
        w, h = fuselage_size_fallback(params)
        for idx in range(1, count + 1):
            # 初始宽高按内部收缩曲线铺开（机头细、中段最宽、尾部收）。
            # 这条曲线只在"新建截面"时用一次，之后完全由逐截面参数说了算。
            t = (idx - 1) / max(1, count - 1) if count > 1 else 0.5
            scale = _taper_scale(t)
            seed = {
                "xloc": round(idx / (count + 1.0), 4),
                "width": round(w * scale, 4),
                "height": round(h * scale, 4),
                "yoff": 0.0,
                "zoff": 0.0,
                # OpenVSP 原生默认就是 1.0（均匀过渡）
                "fwd_cluster": 1.0,
                "aft_cluster": 1.0,
            }
            for f, _cn, _u, _lo, _hi, _d in FUSELAGE_COMMON_FIELDS:
                key = _section_key(role, idx, f)
                if key not in params:
                    params[key] = seed[f]
            shape_key = _section_key(role, idx, "shape")
            if shape_key not in params:
                params[shape_key] = "椭圆"
            ensure_section_shape_fields(params, idx, params[shape_key],
                                        base=(seed["width"], seed["height"]))

    # 收缩：丢掉超出段数的键。
    # 机身的机头/机尾用 0 与 count+1 两个特殊索引；"旧机尾"的索引会随段数变化，
    # 所以要连它一起清掉（下面会按新段数重新铺），否则会留下以旧索引命名的脏键。
    for key in list(params.keys()):
        if not key.startswith("sec"):
            continue
        idx_str = key[3:].partition("_")[0]
        if not idx_str.isdigit():
            continue
        idx = int(idx_str)
        if idx == 0:
            continue                     # 机头：索引固定，保留
        if idx > count:
            del params[key]

    # 机头/机尾端截面（2026-11-08）：**放在收缩之后**铺。
    # 否则"旧机尾"那些键（站位占比/聚类/宽高）会被留下来当新机尾，
    # 机尾就莫名其妙继承了一个中间截面的椭圆形状。
    if role == "fuselage":
        for cap_idx, t in ((0, 0.0), (count + 1, 1.0)):
            shape_key = _section_key(role, cap_idx, "shape")
            if shape_key not in params:
                params[shape_key] = "点"
            # 端截面的 Y/Z 位置（2026-11-22 用户要求）：默认为 0，铺出来界面
            # 才画这两行。X 不给——OpenVSP 里端截面的 X 是派生量（机头恒 0、
            # 机尾恒 100%，写 XLocPercent 会被直接抹回，实测），界面只读展示。
            for pos_field in ("yoff", "zoff"):
                params.setdefault(_section_key(role, cap_idx, pos_field), 0.0)
            # 端面尺寸基准取"头/尾附近那一截"的量级，不是机身最宽处，
            # 否则一选椭圆就冒出一个和机头一样粗的钝头
            fw, fh = fuselage_size_fallback(params)
            sc = _taper_scale(t)
            ensure_section_shape_fields(params, cap_idx, params[shape_key],
                                        base=(fw * sc, fh * sc))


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
    # 「模板自带的相交」（2026-11-15）：机舱盖压在机身背脊上、进气道贴着机身
    # 侧下方——这些在原模型里就是插在一起的独立几何，不是用户改错的。
    # 结构是 [["机身", "座舱盖"], …]（**部件名对**，id 每次载入都变，不能用 id）。
    # 校验里把匹配的干涉降级成「提示」，树上不再亮红点。
    known_pairs: list = field(default_factory=list)
    # 核心 vsp3（v1.5 算例包口径）：算例根目录下与算例同名的成对文件。
    # core_vsp3 空表示"沿用 <算例名>.vsp3"，便于旧算例不写这个字段也能用。
    core_vsp3: str = ""
    vsp3_sha256: str = ""          # 上次写回时核心文件的 SHA-256（识别外部修改）
    geom_hash: str = ""            # 上次写回时的几何快照哈希（决定保存是否重建）
    # 运行期字段，不入盘
    saved_revision: int = field(default=-1, repr=False)
    # "清洁基线"：载入/新建/打开/保存那一刻的 revision。
    # 判断"用户有没有改过东西"要用它，不能用 saved_revision——
    # 从模型库载入一架飞机还没动参数时，saved_revision 是 -1（确实没落盘），
    # 但那不叫"用户修改"，切下一个机型不该被拦（2026-11-14 用户反馈）。
    baseline_revision: int = field(default=-1, repr=False)
    source_path: str = field(default=None, repr=False)

    def is_known_pair(self, a, b):
        """这两个部件的相交是不是"模板自带"的。"""
        for p in self.known_pairs:
            if (p[0] == a and p[1] == b) or (p[0] == b and p[1] == a):
                return True
        return False

    def mark_baseline(self):
        """把当前 revision 记为清洁基线（载入 / 新建 / 打开 / 保存后调用）。"""
        self.baseline_revision = self.revision

    def edited_since_baseline(self):
        """用户在这个算例上有没有做过修改（相对载入/保存那一刻）。"""
        base = self.baseline_revision if self.baseline_revision >= 0 else self.saved_revision
        return self.revision != base

    # ---------- 核心文件 ----------

    def core_vsp3_file(self):
        """核心 vsp3 文件名（不含目录）。"""
        return self.core_vsp3 or (safe_filename(self.name) + ".vsp3")

    def core_vsp3_path(self):
        """核心 vsp3 绝对路径；算例尚未落盘时返回 None。"""
        if not self.source_path:
            return None
        return os.path.join(self.source_path, self.core_vsp3_file())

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
        # 数量不设上限（2026-11-07）：只保证名称不重名，方便在树上区分
        comp = Component(
            id=new_id(role),
            role=role,
            name=name or self._next_name(role),
            parent=parent,
            params=default_params(role),
            # 螺旋桨默认按**单位面积质量**算（2026-11-07 实测）：桨叶是开放曲面，
            # CompGeom 给它的体积是 0，用体积密度会算出"重量为零的螺旋桨"。
            mass_mode="areal" if role == "propeller" else "volume",
        )
        # 逐段/逐站位参数：按当前段数铺开初值
        seed_section_params(role, comp.params,
                            section_count(role, comp.params))
        self.components.append(comp)
        return comp

    def _next_name(self, role):
        """同类部件的下一个不重名名称。

        不能直接用 `count_role + 1`：删掉"机身2"再加一个，新件又叫"机身2"，
        树上就分不清哪个是新的。先试不带编号的名字，被占用再往后找空号。
        """
        base = ROLE_LABELS[role]
        used = {c.name for c in self.components if c.role == role}
        if base not in used:
            return base
        i = 2
        while f"{base}{i}" in used:
            i += 1
        return f"{base}{i}"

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
        """复制部件（FR-MDL-22）：参数独立，改副本不影响原件。

        数量不设上限（2026-11-07）：机身也可以复制了，副本是一个独立的
        机身实例，参数与原件无关。
        """
        src = self.get(cid)
        used = {c.name for c in self.components}
        base = name or f"{src.name} 副本"
        new_name = base
        i = 2
        while new_name in used:
            new_name = f"{base} {i}"
            i += 1
        comp = Component(
            id=new_id(src.role),
            role=src.role,
            name=new_name,
            parent=src.parent,
            visible=src.visible,
            params=dict(src.params),
            material=src.material,
            density=src.density,
            mass_mode=src.mass_mode,
            areal_mass=src.areal_mass,
            touched=list(src.touched),
        )
        self.components.append(comp)
        return comp

    def _mark_section_touched(self, comp, key):
        """记下用户显式改过的逐段键。

        内核侧只对"用户改过的"逐段参数生效，没改过的仍按整体参数推导的
        默认外形——否则界面上的建议值会把整体参数的效果盖掉，
        出现"改机长却不生效"。

        逐段键的格式是 `sec{数字}_{字段}`。段数参数 `sec_count` 也是
        "sec" 开头，但它不是逐段键（段数变了所有逐段值都要重铺），
        所以必须按"数字 + 下划线"精确判定，不能只看前缀。
        """
        if not key.startswith("sec"):
            return
        rest = key[3:]
        idx_str, sep, _field = rest.partition("_")
        if not sep or not idx_str.isdigit():
            return
        touched = set(comp.params.get("sec_touched") or [])
        touched.add(key)
        comp.params["sec_touched"] = sorted(touched)

    def _mark_touched(self, comp, key):
        """记下用户显式改过的参数键（FR-IO-07 覆盖层合并的唯一依据）。

        与 `sec_touched` 的区别：那个是给内核看的"逐段生效白名单"，
        这个给上层看的"哪些键能盖掉 vsp3 反解值"。联动与父子跟随
        直接改 params、不经过 set_param，所以不会被误记成用户意图。
        """
        if key not in comp.touched:
            comp.touched.append(key)

    # ---------- 父子级与相对位置（2026-11-07） ----------

    def ref_of(self, comp):
        """部件自身原点（绝对坐标），父子相对位置的基准。"""
        return ref_point(comp.role, comp.params)

    def abs_pos(self, comp):
        p = comp.params
        return (float(p.get("x_pos") or 0.0),
                float(p.get("y_pos") or 0.0),
                float(p.get("z_pos") or 0.0))

    def rel_pos(self, comp):
        """相对父件的偏移；**没有父件时返回 None**。

        设计口径（用户确认）：相对位置只存在于"父-子"之间。
        主翼与平尾这类同级部件之间不存在相对关系，各自独立按绝对坐标摆放。
        """
        if not comp.parent:
            return None
        try:
            parent = self.get(comp.parent)
        except CommandError:
            return None
        pr = self.ref_of(parent)
        a = self.abs_pos(comp)
        return tuple(round(a[i] - pr[i], 4) for i in range(3))

    def descendants(self, cid):
        """cid 的全部后代（宽度优先），不含自己。"""
        out = []
        frontier = [cid]
        seen = {cid}
        while frontier:
            cur = frontier.pop(0)
            for c in self.components:
                if c.parent == cur and c.id not in seen:
                    seen.add(c.id)
                    out.append(c)
                    frontier.append(c.id)
        return out

    def set_parent(self, cid, parent):
        """设置/解除父部件。**几何位置不动**——只改层级与相对口径。

        不动的理由：用户点"设为机翼的子件"时，期望的是把短舱组织到机翼下面，
        而不是让短舱瞬移到别处。要挪位置请改"相对位置"参数。
        """
        comp = self.get(cid)
        if not parent:
            old = comp.parent
            comp.parent = None
            return {"id": cid, "old": old, "parent": None}
        if parent == cid:
            raise CommandError("不能把部件设为自己的父级", code="E_PARAM_RANGE",
                               detail={"id": cid, "parent": parent},
                               fix="换一个父部件，或用「解除父级」清空层级")
        self.get(parent)                       # 父件不存在 → E_NOT_FOUND
        if parent in {d.id for d in self.descendants(cid)}:
            raise CommandError("父子关系不能成环（对方是它的子件）",
                               code="E_PARAM_RANGE",
                               detail={"id": cid, "parent": parent},
                               fix="先解除对方的父级，再改这里")
        old = comp.parent
        comp.parent = parent
        return {"id": cid, "old": old, "parent": parent}

    def shift_descendants(self, cid, delta, skip=()):
        """父件参考点移动后，把全部后代按同一位移搬走（子件跟随父件）。

        skip：**已经被硬联动搬过的部件 id**，不再重复位移。
        为什么需要它：改机长时 LINK_RULES 会按比例缩放机翼与短舱的 x，
        如果父件跟随再把短舱搬一次，短舱会跑两倍距离。实测就是靠这条兜住的。

        返回被搬动的 [(部件, 新绝对位置)]，供台账写明"谁跟着动了"。
        位置一律夹到参数声明的范围内：父件挪得很远时，子件宁可停在边界上，
        也不要带着一个越界值让后面重建直接报错。
        """
        if not any(abs(d) > 1e-9 for d in delta):
            return []
        skip = set(skip or ())
        moved = []
        for d in self.descendants(cid):
            if d.id in skip:
                continue
            p = d.params
            for i, k in enumerate(POSITION_KEYS):
                if k not in p:
                    continue
                spec = param_spec(d.role, k)
                cur = float(p.get(k) or 0.0)
                raw = cur + float(delta[i])
                if spec is not None:
                    raw, _clamped = _clamp(spec, raw)
                p[k] = round(float(raw), 4)
            moved.append((d, self.abs_pos(d)))
        return moved

    def set_param(self, cid, key, value):
        """改一个参数，并执行硬联动。

        返回值除本条变更外，还带 linked 列表（每次联动都进台账，
        否则"我只改了机长，机翼怎么自己跑了"会成为最难解释的问题）。
        """
        comp = self.get(cid)
        spec = param_spec(comp.role, key, comp.params)
        if spec is None:
            raise CommandError(
                f"部件“{comp.name}”没有参数“{key}”", code="E_PARAM_UNKNOWN",
                detail={"id": cid, "key": key}, fix="查看参数面板中可用的参数")

        if spec.is_choice:
            text = str(value)
            if text not in spec.choices:
                if not spec.free:
                    raise CommandError(
                        f"参数“{spec.cn}”只能是：{' / '.join(spec.choices)}",
                        code="E_PARAM_RANGE",
                        detail={"id": cid, "key": key, "choices": list(spec.choices)},
                        fix="从下拉列表中选择")
                # 自由项（翼型）：预设之外允许手输，但必须落在定义域内
                text, why = normalize_airfoil(text)
                if text is None:
                    raise CommandError(
                        f"参数“{spec.cn}”的值“{value}”不可用：{why}",
                        code="E_PARAM_RANGE",
                        detail={"id": cid, "key": key, "value": str(value),
                                "presets": list(spec.choices)},
                        fix="输入形如 NACA 2412 的四位翼型，或从预设中选")
            old = comp.params.get(key)
            if old == text:
                return {"id": cid, "key": key, "old": old, "new": text, "linked": []}
            comp.params[key] = text
            # 换机身截面形状后，新形状要用的字段（直径/圆角/M/N…）可能还不存在，
            # 按现有宽高就地补出来，否则切过去界面是空的、内核也读不到值。
            if comp.role == "fuselage" and key.endswith("_shape"):
                idx_str = key[3:].partition("_")[0]
                if idx_str.isdigit():
                    idx = int(idx_str)
                    count = section_count("fuselage", comp.params)
                    base = None
                    if idx == 0 or idx == count + 1:
                        # 机头/机尾：尺寸基准取头尾那一截的量级，
                        # 不能拿机身最宽处，否则一选椭圆就是个大钝头
                        fw, fh = fuselage_size_fallback(comp.params)
                        sc = _taper_scale(0.0 if idx == 0 else 1.0)
                        base = (fw * sc, fh * sc)
                    ensure_section_shape_fields(comp.params, idx, text, base=base)
            # 逐段的枚举（形状/翼型）同样要记 touched，否则内核不认它
            self._mark_section_touched(comp, key)
            self._mark_touched(comp, key)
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
        before_ref = self.ref_of(comp)
        old = comp.params.get(key)
        comp.params[key] = num

        # 记下用户显式改过的逐段键：内核侧只对"用户改过的"逐段参数生效，
        # 没改过的仍按整体参数推导的默认外形。少了这一步，界面上的
        # 建议值会把整体参数的效果盖掉——改机长却不生效。
        self._mark_section_touched(comp, key)
        self._mark_touched(comp, key)

        # 段数变化 → 重新铺开逐段参数（加段继承整体值，减段丢弃多余键）
        count_spec = SEG_COUNT_SPEC.get(comp.role)
        if count_spec is not None and key == count_spec.key:
            seed_section_params(comp.role, comp.params, int(num))
            # 段数变了，旧的逐段值不再对应当前段序，清掉改动标记
            comp.params["sec_touched"] = []

        linked = self._apply_links(comp, key, old, num)
        # 尾翼已改用绝对 X 位置（2026-11-14），主翼平移不再影响机尾，
        # 原来的"力臂反向补偿"随之作废。
        # 父子跟随：父件参考点移动了，全部后代按同一位移搬走。
        # 参考点变化不只来自 x/y/z，短舱改长度时中心点也会动（半个长度）。
        # 已经进了 linked 的部件说明硬联动搬过它了，这里跳过，避免搬两次。
        after_ref = self.ref_of(comp)
        touched = {ch.get("id") for ch in linked}
        moved = self.shift_descendants(
            cid, tuple(after_ref[i] - before_ref[i] for i in range(3)),
            skip=touched)
        if moved:
            delta_txt = "%+.3f, %+.3f, %+.3f" % tuple(
                after_ref[i] - before_ref[i] for i in range(3))
            # 条目结构与 _apply_links 保持一致（name/cn/old/new/clamped），
            # 否则台账拼字符串时会 KeyError，整个改参命令失败。
            linked = list(linked) + [
                {"id": d.id, "name": d.name, "role": d.role, "key": "pos",
                 "cn": "位置（跟随父件）", "old": None, "new": delta_txt,
                 "clamped": False, "rule": "子件跟随父件移动"}
                for d, _pos in moved]
        return {"id": cid, "key": key, "old": old, "new": num, "linked": linked}

    # ---------- 逐段/逐站位操作（截面编辑面板用） ----------

    def section_count_of(self, comp):
        return section_count(comp.role, comp.params)

    def insert_section(self, cid, after=None):
        """在第 after 段之后插入一个新段（after=None 表示插到最后）。

        返回 (新段号, 结果字典)。段号从 1 起，与界面上的 #1/#2 一致。

        插入后**后面所有段的参数整体后移**——否则"第 3 段"会突然变成
        原来的第 2 段，用户会发现改了 A 段，B 段也跟着变了。
        """
        comp = self.get(cid)
        count_spec = SEG_COUNT_SPEC.get(comp.role)
        if count_spec is None:
            raise CommandError(
                f"部件“{comp.name}”不支持分段", code="E_PARAM_UNKNOWN",
                detail={"id": cid}, fix="只有机身与翼面支持分段编辑")
        n = self.section_count_of(comp)
        if n >= count_spec.hi:
            msg = (f"{comp.name}最多 {count_spec.hi} 个中间截面"
                   if comp.role == "fuselage"
                   else f"{comp.name}最多分 {count_spec.hi} 段")
            raise CommandError(
                msg, code="E_PARAM_RANGE",
                detail={"id": cid, "max": count_spec.hi},
                fix="先合并或减少段数再试")
        pos = n if after is None else max(0, min(int(after), n))
        # 机尾端截面的位置（yoff/zoff）要跟着索引一起搬：端截面的键是
        # sec{n+1}_*，加一个中间截面之后就该变成 sec{n+2}_*。
        # 不搬的话每加一次截面，机尾的 Y/Z 位置就被铺回 0（2026-11-22 实测）。
        cap_pos = {}
        if comp.role == "fuselage":
            for f in ("yoff", "zoff"):
                k = _section_key(comp.role, n + 1, f)
                if k in comp.params:
                    cap_pos[f] = comp.params[k]
        # 后移：把 pos+1..n 段的键整体挪一位
        for idx in range(n, pos, -1):
            for field in self._section_fields_of(comp.role):
                src = _section_key(comp.role, idx, field)
                dst = _section_key(comp.role, idx + 1, field)
                if src in comp.params:
                    comp.params[dst] = comp.params.pop(src)
        # 新段继承相邻段的设置（与加段的既有语义一致：继承整体参数）
        new_idx = pos + 1
        self.set_param(cid, count_spec.key, n + 1)
        comp = self.get(cid)
        # 铺开后再把新段填成"邻段的样子"（新段默认继承整体值，
        # 这里再改成继承邻段，用户加段后能立刻看出插入位置）
        template_idx = pos if pos >= 1 else 1
        for field in self._section_fields_of(comp.role):
            key = _section_key(comp.role, new_idx, field)
            tmpl = _section_key(comp.role, template_idx, field)
            if tmpl in comp.params:
                comp.params[key] = comp.params[tmpl]

        # 机身站位：新截面落在**前后两段的中点**（2026-11-22 用户反馈）。
        # 原来直接继承邻段的 xloc，新截面和老截面停在同一站位——默认机身
        # 加一个就是 0.75 / 0.75，两个截面挤在一起，放样出一个台阶，
        # 看起来像"贴在机尾后面加了一刀"。
        # 新截面永远不会落在端点上（pos 已夹在 0..n），所以"新增 = 加中间截面"。
        if comp.role == "fuselage":
            left = 0.0                                # 机头端
            if pos >= 1:
                v = comp.params.get(_section_key(comp.role, pos, "xloc"))
                if isinstance(v, (int, float)):
                    left = float(v)
            right = 1.0                               # 机尾端
            nxt = comp.params.get(_section_key(comp.role, pos + 2, "xloc"))
            if isinstance(nxt, (int, float)):
                right = float(nxt)
            comp.params[_section_key(comp.role, new_idx, "xloc")] = round(
                (left + right) / 2.0, 4)
            # 机尾端截面的 Y/Z 位置搬到新索引（端截面索引 = 中间截面数 + 1）
            for f, val in cap_pos.items():
                comp.params[_section_key(comp.role, n + 2, f)] = val
        # 新段是用户显式创建的，标记为已改（否则内核不认它）
        for field in self._section_fields_of(comp.role):
            self._mark_section_touched(
                comp, _section_key(comp.role, new_idx, field))
        return new_idx, {"id": cid, "count": n + 1, "inserted": new_idx}

    def remove_section(self, cid, index):
        """删除第 index 段（1 起）。后面所有段的参数整体前移。

        至少保留 `count_spec.lo` 段：翼面是 1 段（根 + 梢），机身是 0 段
        （只剩机头点与机尾点两个截面，与 OpenVSP 允许的最小规模一致，
        2026-11-22 用户要求）。删光了就没有可编辑的对象了。
        """
        comp = self.get(cid)
        count_spec = SEG_COUNT_SPEC.get(comp.role)
        if count_spec is None:
            raise CommandError(
                f"部件“{comp.name}”不支持分段", code="E_PARAM_UNKNOWN",
                detail={"id": cid}, fix="只有机身与翼面支持分段编辑")
        n = self.section_count_of(comp)
        if n <= count_spec.lo:
            msg = (f"{comp.name}只剩机头与机尾两个截面，没有中间截面可删了"
                   if comp.role == "fuselage"
                   else f"{comp.name}至少保留 {count_spec.lo} 段")
            raise CommandError(
                msg, code="E_PARAM_RANGE",
                detail={"id": cid, "min": count_spec.lo}, fix="无法再删")
        idx = max(1, min(int(index), n))
        # 机尾端截面的 Y/Z 位置：端截面索引会从 n+1 变成 n，不搬就归零
        cap_pos = {}
        if comp.role == "fuselage":
            for f in ("yoff", "zoff"):
                k = _section_key(comp.role, n + 1, f)
                if k in comp.params:
                    cap_pos[f] = comp.params[k]
        # 前移：把 idx+1..n 段的键挪到前一位
        for i in range(idx, n):
            for field in self._section_fields_of(comp.role):
                src = _section_key(comp.role, i + 1, field)
                dst = _section_key(comp.role, i, field)
                if src in comp.params:
                    comp.params[dst] = comp.params.pop(src)
        # 丢掉最后一段的键
        for field in self._section_fields_of(comp.role):
            comp.params.pop(_section_key(comp.role, n, field), None)
        self.set_param(cid, count_spec.key, n - 1)
        comp = self.get(cid)
        for f, val in cap_pos.items():
            comp.params[_section_key(comp.role, n, f)] = val
        # 段数变了，剩下的段要重新标记（否则内核退回整体推导值）
        for i in range(1, n):
            for field in self._section_fields_of(comp.role):
                self._mark_section_touched(
                    comp, _section_key(comp.role, i, field))
        return {"id": cid, "count": n - 1, "removed": idx}

    def copy_section(self, cid, src_index, dst_indices):
        """把第 src_index 段的设置复制到 dst_indices 里的各段。

        只复制**形状/翼型与尺寸**这类逐段字段，不复制"站位"——
        站位是段在空间中的位置，复制过去会让两段挤在一起。
        """
        comp = self.get(cid)
        n = self.section_count_of(comp)
        src = max(1, min(int(src_index), n))
        fields = [f for f in self._section_fields_of(comp.role)
                  if f not in ("xloc",)]
        copied = []
        for d in dst_indices:
            d = max(1, min(int(d), n))
            if d == src:
                continue
            for field in fields:
                skey = _section_key(comp.role, src, field)
                dkey = _section_key(comp.role, d, field)
                if skey in comp.params:
                    comp.params[dkey] = comp.params[skey]
                    self._mark_section_touched(comp, dkey)
            copied.append(d)
        return {"id": cid, "from": src, "copied": copied}

    def _section_fields_at(self, role, index):
        """该 (角色, 段号) 真正存在的逐段字段。

        翼面第 2 段起**没有根弦**——交界弦长就是前一段的梢弦，内核也只写
        第 1 段的根弦。复制/粘贴时若把 root_chord 一起搬过去，
        会留下一个没人读的 `sec2_root_chord` 脏键。
        """
        fields = [f for f in self._section_fields_of(role) if f != "xloc"]
        if role in ("main_wing", "htail", "vtail") and int(index) > 1:
            fields = [f for f in fields if f != "root_chord"]
        return fields

    def section_settings(self, cid, index):
        """取某一个截面/段的**可复制设置**（形状/翼型 + 尺寸 + 高级项）。

        不含"位置占比"——那是截面在空间里的位置，复制过去两截会挤在一起。
        """
        comp = self.get(cid)
        n = self.section_count_of(comp)
        idx = self._clamp_index(comp, index)
        out = {}
        for f in self._section_fields_at(comp.role, idx):
            key = _section_key(comp.role, idx, f)
            if key in comp.params:
                out[f] = comp.params[key]
        return {"id": cid, "role": comp.role, "index": idx,
                "count": n, "fields": out}

    def apply_section_settings(self, cid, index, fields):
        """把一份截面设置**只写到当前这一个截面**（粘贴）。

        与 copy_section 的区别：那个是"复制到其余全部"，一次动一片；
        粘贴是用户自己切到目标截面后按一下，只作用于当前截面。
        """
        comp = self.get(cid)
        idx = self._clamp_index(comp, index)
        allowed = set(self._section_fields_at(comp.role, idx))
        # 机头/机尾只有"形状 + 该形状的尺寸 + Y/Z 位置"，没有站位占比/聚类——
        # 往端截面写那些键不会报错，但会留下没人读的脏参数。
        n_cap = self.section_count_of(comp)
        if comp.role == "fuselage" and idx in (0, n_cap + 1):
            shape = (fields or {}).get("shape") or comp.params.get(
                _section_key("fuselage", idx, "shape"), "点")
            allowed = {"shape"} | {"yoff", "zoff"} | {
                f for f, _c, _u, _lo, _hi, _d, _a
                in FUSELAGE_SHAPE_FIELDS.get(shape, ())}
        changed = {}
        for field, raw in (fields or {}).items():
            if field not in allowed:
                continue                   # 跨部件粘贴时字段对不上就跳过
            spec = param_spec(comp.role, field)
            val = raw
            if spec is not None and getattr(spec, "kind", "number") == "number":
                try:
                    val = float(raw)
                except (TypeError, ValueError):
                    continue
                if spec.lo is not None and spec.hi is not None:
                    val = max(float(spec.lo), min(float(spec.hi), val))
                if isinstance(spec.default, int):
                    val = int(round(val))
            key = _section_key(comp.role, idx, field)
            comp.params[key] = val
            self._mark_section_touched(comp, key)
            # 形状/翼型变了要按新形状铺该形状自己的字段
            if field == "shape" and comp.role == "fuselage":
                base = None
                n = self.section_count_of(comp)
                if idx == 0 or idx == n + 1:
                    fw, fh = fuselage_size_fallback(comp.params)
                    sc = _taper_scale(0.0 if idx == 0 else 1.0)
                    base = (fw * sc, fh * sc)
                ensure_section_shape_fields(comp.params, idx, str(val), base=base)
            changed[key] = val
        return {"id": cid, "index": idx, "applied": sorted(changed)}

    def _clamp_index(self, comp, index):
        """把索引夹到该部件的合法范围（机身含机头 0 与机尾 n+1）。"""
        n = self.section_count_of(comp)
        idx = int(index)
        if comp.role == "fuselage":
            return max(0, min(idx, n + 1))
        return max(1, min(idx, n))

    @staticmethod
    def _section_fields_of(role):
        """该部件的逐段字段名列表（含枚举字段）。"""
        if role in ("main_wing", "htail", "vtail"):
            return [f for f, _cn, _u, _lo, _hi, _d in WING_SECTION_FIELDS] \
                + ["airfoil"]
        if role == "fuselage":
            return _fuselage_all_fields() \
                + ["shape"]
        return []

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
                "known_pairs": [list(p) for p in self.known_pairs],
            },
            "results": list(self.results),
            "assumptions": list(self.assumptions),
            "core_vsp3": self.core_vsp3,
            "vsp3_sha256": self.vsp3_sha256,
            "geom_hash": self.geom_hash,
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
            known_pairs=[[str(x) for x in p] for p in (model.get("known_pairs") or [])
                         if isinstance(p, (list, tuple)) and len(p) == 2],
            results=d.get("results", []),
            assumptions=d.get("assumptions", []),
            core_vsp3=d.get("core_vsp3") or "",
            vsp3_sha256=d.get("vsp3_sha256") or "",
            geom_hash=d.get("geom_hash") or "",
        )
        case._drop_deprecated_params()
        return case

    def _drop_deprecated_params(self):
        """清掉已废弃的参数键（2026-11-07 参数整理）。

        用户明确：旧键**直接删掉**，不做提示、不留脏数据。
        但有一个例外必须保：老算例的机身截面数只存在 `n_sections` 里，
        删之前先落到 `sec_count`，否则打开就退回默认 3 个截面、外形跟着变。
        其余（xsec_width/xsec_height、第 2 段起的根弦）本来就不生效，删了不影响几何。
        """
        # 尾翼的「力臂」→ 绝对 X（2026-11-14）。换算必须在遍历前先拿到主翼
        # 气动中心；没有主翼时按默认机翼位置兜底（与内核早先的 fallback 一致）。
        _wing_ac = 3.3 + 0.25 * 1.6
        for comp in self.components:
            if comp.role == "main_wing":
                _wing_ac = (float(comp.params.get("x_pos") or 3.3)
                            + 0.25 * float(comp.params.get("root_chord") or 1.6))
                break
        for comp in self.components:
            if comp.role in ("htail", "vtail") and "arm" in comp.params \
                    and "x_pos" not in comp.params:
                try:
                    arm = float(comp.params["arm"])
                    rc = float(comp.params.get("root_chord") or 1.0)
                    comp.params["x_pos"] = round(_wing_ac + arm - 0.25 * rc, 4)
                except (TypeError, ValueError):
                    pass
                comp.params.pop("arm", None)

        for comp in self.components:
            params = comp.params
            if "n_sections" in params and "sec_count" not in params:
                try:
                    params["sec_count"] = max(3, min(12, int(params["n_sections"])))
                except (TypeError, ValueError):
                    pass
            # 整机圆角半径 → 逐截面圆角：删之前先把值落到圆角矩形的截面上，
            # 否则老算例的圆角会退回"短边 15%"的默认值
            if "fillet" in params:
                try:
                    fr = round(float(params["fillet"]), 4)
                except (TypeError, ValueError):
                    fr = None
                if fr is not None:
                    for k, v in list(params.items()):
                        if k.endswith("_shape") and v == "圆角矩形":
                            idx = k[3:].partition("_")[0]
                            if idx.isdigit():
                                params.setdefault("sec%s_corner_radius" % idx, fr)
            for key in DEPRECATED_PARAMS:
                params.pop(key, None)
            for key in list(params):
                if key.startswith("sec") and key.endswith("_root_chord"):
                    head = key[3:].split("_")[0]
                    if head.isdigit() and int(head) >= 2:
                        params.pop(key, None)
            if "sec_touched" in params:
                params["sec_touched"] = [k for k in (params["sec_touched"] or [])
                                         if k in params]
            if comp.touched:
                # touched 里可能留着已废弃的键：留着会在合并时把不存在的参数
                # 塞回模型，等于凭旧账造数据
                comp.touched = [k for k in comp.touched if k in params]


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
