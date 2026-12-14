#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TerraceMax 行业分类体系 v1.0 —— 唯一数据源

作者已于 2026-12-14 拍板五项，本文件为定稿实现：
  1. 一级目录 18 类（不合并）
  2. 安全鞋/工作靴归 HARD，打 safety 标签
  3. 包装制品归工业品
  4. 报告末页「行业校准」折中：不填可看总分，填了才看行业分位
  5. 三级产品名允许站主自写，每季度人工合并同义词

本模块不含任何第三方依赖，可直接被 audit.py / app.py / 本地服务 import。
"""

USAGE = {
    "consumer": "消费品",
    "industrial": "工业品",
    "commercial": "商业及专业设备",
}

# 用途域判定顺序（先命中先定），实现见 decide_usage()
USAGE_RULES = [
    ("consumer", "买去个人或家庭自用"),
    ("industrial", "买去投入生产、成为别人产品的一部分或用于制造"),
    ("commercial", "买去经营场所、提供服务但不参与制造"),
]

STATUS = ["candidate", "classified", "confirmed", "verified"]
# candidate  抓到但未读内容 / 置信度不足 / 待人工核实
# classified AI 已给主锚点与置信度，未获站主确认
# confirmed  站主确认或人工复核，可进分位数分母
# verified   已上传资质，可打「已认证供应商」

CONF_MIN = 0.60      # 低于此值一律留 candidate，页面不显示行业排名
BUCKET_PUBLISH = 30  # 样本 ≥30 才发布分位数
BUCKET_TIER = 10     # 10—29 只发布前/中/后三档

# R3：泛材料名词在 B2B 标题里多为定语（stainless steel work table / aluminum mosaic），
# 标题倍率下调，避免「材质压过品类」。专用短语（structural steel 等）不受影响。
GENERIC_ADJ = {"steel", "stainless", "metal", "aluminum", "钢", "金属", "wood", "paper",
               "plastic", "glass", "stone"}

# ---------------------------------------------------------------------------
# 一级目录：18 类
#   usage   用途域（默认值，可在个例上覆盖并记录 override 原因）
#   not     反例，没有这一列边界永远收不拢
#   level2  二级示例，允许站主扩充
#   kw      关键词权重，用于无 AI 时的兜底分类（title 命中 ×3）
#   fields  行业专属字段：(key, 中文标签)
# ---------------------------------------------------------------------------

GENERIC_FIELDS = [
    ("main_products", "主营产品"),
    ("founded", "成立年份"),
    ("capacity", "工厂面积 / 员工数"),
    ("markets", "主要出口市场"),
    ("oem", "OEM / ODM 能力"),
]

INDUSTRIES = {
    "FURN": {
        "cn": "家具与家居", "en": "Furniture & Home Furnishings", "usage": "consumer",
        "def": "供居住与商业空间使用的成品家具及家居用品",
        "not": ["建材与装饰贴片", "家用电器", "灯具（归 CELC）"],
        "level2": ["户外家具", "软体家具", "餐厅家具", "卧室家具", "收纳与家居用品"],
        "kw": {"furniture": 5, "家具": 5, "sofa": 4, "沙发": 4, "dining table": 5,
               "餐桌": 5, "chair": 3, "椅子": 3, "cabinet": 3, "outdoor furniture": 6,
               "户外家具": 6, "bed frame": 4, "床架": 4, "solid wood": 3, "实木": 3,
               "contract furniture": 6},
        "fields": [("material", "材质与饰面"), ("load_std", "承重标准 BIFMA / EN 12521"),
                   ("cbm", "包装体积 CBM"), ("loading", "柜货 or 散货"),
                   ("kd", "是否 KD 组装"), ("sample_lead", "打样周期")],
    },
    "APRL": {
        "cn": "服装鞋帽与纺织", "en": "Apparel, Footwear & Textiles", "usage": "consumer",
        "def": "穿着的成品及家用纺织品",
        "not": ["安全鞋与工装靴（归 HARD）", "箱包（归 PACK）", "服装机械（归 MACH）"],
        "level2": ["内衣与泳装", "女装", "男装", "童装", "家纺与毛巾", "袜类与配饰"],
        "kw": {"apparel": 5, "服装": 5, "garment": 4, "lingerie": 6, "内衣": 6,
               "underwear": 5, "panties": 5, "swimwear": 4, "泳装": 4, "textile": 4,
               "纺织": 4, "fabric": 3, "面料": 3, "oeko-tex": 4, "家纺": 5, "apparel manufacturer": 6},
        "fields": [("fabric", "面料成分与克重"), ("size_system", "尺码体系 US·EU·UK"),
                   ("color", "色卡与潘通号"), ("audit", "OEKO-TEX / BSCI"),
                   ("low_moq", "小单起订量"), ("lead_time", "交期")],
    },
    "CELC": {
        "cn": "消费电子与家电", "en": "Consumer Electronics & Appliances", "usage": "consumer",
        "def": "个人与家庭使用的电子、电器产品",
        "not": ["工业电气元件（归 ELEC）", "专业音响工程（归 ELEC）", "电子元器件（归 ELEC）"],
        "level2": ["小家电", "影音与耳机", "智能家居", "个护电器", "手机配件"],
        "kw": {"consumer electronics": 6, "消费电子": 6, "home appliance": 6, "家电": 6,
               "headphone": 5, "耳机": 5, "speaker": 4, "音箱": 4, "charger": 3, "充电器": 3,
               "smart home": 6, "智能家居": 6, "air fryer": 5, "blender": 4},
        "fields": [("cert", "CE / FCC / RoHS / UL"), ("battery", "电池 UN38.3 与 MSDS"),
                   ("plug", "插头标准"), ("warranty", "质保期"), ("moq", "MOQ")],
    },
    "BEAU": {
        "cn": "美妆个护与日化", "en": "Beauty, Personal Care & Household Chemicals", "usage": "consumer",
        "def": "涂抹于人体或用于居室清洁的日用化学品",
        "not": ["医美激光与诊疗设备（归 MEDI）", "日用美容仪（归 CELC）", "保健品（归 FOOD）"],
        "level2": ["护肤", "彩妆", "洗护发", "口腔护理", "家居清洁", "香氛"],
        "kw": {"cosmetic": 6, "化妆品": 6, "skincare": 6, "护肤": 6, "beauty": 3,
               "shampoo": 5, "洗发": 5, "personal care": 6, "个护": 6, "serum": 4,
               "面膜": 5, "makeup": 5, "彩妆": 5, "gmpc": 4},
        "fields": [("inci", "INCI 成分表"), ("eu_reg", "EU 1223/2009 合规"),
                   ("gmp", "GMPC / ISO 22716"), ("claim", "功效宣称证据"),
                   ("fill_moq", "灌装 MOQ")],
    },
    "BABY": {
        "cn": "母婴玩具与文教", "en": "Baby, Toys & Educational", "usage": "consumer",
        "def": "婴幼儿用品、玩具、文具与教具",
        "not": ["儿童家具（归 FURN，打 baby 标签）", "童装（归 APRL）", "儿童药品（归 MEDI）"],
        "level2": ["婴儿出行", "喂养用品", "益智玩具", "文具与教具", "婴童寝居"],
        "kw": {"baby": 5, "母婴": 6, "toy": 5, "玩具": 5, "stroller": 6, "婴儿车": 6,
               "diaper": 5, "尿不湿": 5, "educational toy": 6, "kids": 3, "儿童": 3,
               "stationery": 6, "文具": 6},
        "fields": [("age", "适用年龄段"), ("safety_std", "EN 71 / ASTM F963 / CPC"),
                   ("cpsia", "CPSIA 与邻苯"), ("small_part", "小零件测试"),
                   ("warning", "包装警示语")],
    },
    "PETS": {
        "cn": "宠物用品", "en": "Pet Supplies", "usage": "consumer",
        "def": "宠物用器物、食品、护理与出行用品",
        "not": ["宠物药品与诊疗设备（归 MEDI）", "宠物食品机械（归 MACH）"],
        "level2": ["宠物寝具", "牵引与项圈", "宠物出行", "洗护美容", "玩具与磨牙", "喂食器皿"],
        "kw": {"pet": 4, "宠物": 6, "dog bed": 6, "狗床": 6, "cat tree": 6, "猫爬架": 6,
               "leash": 5, "牵引": 5, "collar": 3, "项圈": 4, "pet carrier": 6,
               "宠物包": 6, "宠物用品": 6, "pet supplies": 6, "litter": 4},
        "fields": [("material_safe", "材质安全与可洗"), ("size_load", "尺寸与承重"),
                   ("design_ip", "外观专利"), ("moq", "MOQ"), ("season", "季节性开发")],
    },
    "FOOD": {
        "cn": "食品饮料与农产品", "en": "Food, Beverage & Agri Products", "usage": "consumer",
        "def": "可食用成品、原料、饮品及初级农产品",
        "not": ["食品加工机械（归 MACH）", "食品包材（归 PACK）", "保健品（另议，暂不入库）"],
        "level2": ["茶与植物粉", "预制与方便食品", "调味与酱料", "休闲零食", "饮料与浓缩液", "初级农产品"],
        "kw": {"food": 3, "食品": 4, "matcha": 6, "抹茶": 6, "tea": 4, "茶": 3,
               "beverage": 5, "饮料": 5, "snack": 5, "零食": 5, "prepared meal": 6,
               "预制": 6, "ready-to-eat": 6, "sauce": 5, "酱料": 5, "hojicha": 6,
               "powder": 3, "haccp": 4, "frozen food": 6},
        "fields": [("shelf_life", "保质期"), ("cert", "HACCP / BRC / FSSC 22000"),
                   ("ingredient", "配料与过敏原"), ("cold_chain", "冷链要求"),
                   ("organic", "有机 / 清真"), ("moq", "MOQ")],
    },
    "SPOR": {
        "cn": "运动户外与休闲", "en": "Sports, Outdoor & Leisure", "usage": "consumer",
        "def": "运动器材、户外装备与休闲用品",
        "not": ["工作靴与安全鞋（归 HARD）", "健身服（归 APRL）", "渔具船艇（另议）"],
        "level2": ["冲浪与板类配件", "露营装备", "骑行配件", "健身器材", "水上运动", "钓具"],
        "kw": {"surf": 6, "冲浪": 6, "sports": 4, "运动": 3, "outdoor gear": 6, "户外装备": 6,
               "camping": 6, "露营": 6, "yoga": 5, "瑜伽": 5, "fitness": 4, "健身": 4,
               "paddle": 5, "tent": 5, "帐篷": 5, "board bag": 5, "板套": 5},
        "fields": [("material", "材质与工艺"), ("waterproof", "防水等级"),
                   ("cert", "EN / CE 认证"), ("season", "季节与新色开发"), ("moq", "MOQ")],
    },
    "PACK": {
        "cn": "包装与印刷", "en": "Packaging & Printing", "usage": "industrial",
        "def": "包装制品、包装材料与印刷品（作者已拍板归工业品）",
        "not": ["包装机械（归 MACH，打 pack-mach 标签）", "标签打印机（归 CELC）"],
        "level2": ["纸袋与手提袋", "礼品盒与硬盒", "软包装与复合膜", "快递袋", "标签与贴纸", "纸箱与运输包装"],
        "kw": {"packaging": 5, "包装": 5, "paper bag": 6, "纸袋": 6, "gift box": 6, "礼品盒": 6,
               "rigid box": 6, "pouch": 5, "软包装": 6, "mailer": 5, "快递袋": 6,
               "label": 3, "标签": 3, "printing": 4, "印刷": 4, "carton": 4, "纸箱": 4,
               "die-cut": 4, "flexible packaging": 6},
        "fields": [("gsm", "材质克重"), ("print", "印刷工艺 胶印·凹印·柔印"),
                   ("tooling", "模具费与版费"), ("moq", "起订量"),
                   ("fsc", "FSC 认证"), ("lead_time", "交期")],
    },
    "MACH": {
        "cn": "工业机械与生产线", "en": "Industrial Machinery & Production Lines", "usage": "industrial",
        "def": "用于加工、成型、装配、包装的机械设备与整线",
        "not": ["手持电动工具（归 HARD）", "商用厨房设备（归 COMM）", "整机家电（归 CELC）"],
        "level2": ["塑料加工机械", "过滤与分离设备", "起重与吊装", "包装机械",
                   "食品加工机械", "木工机械", "装配与检测线"],
        "kw": {"machinery": 6, "机械": 4, "machine": 3, "extruder": 6, "挤出": 5,
               "extrusion line": 7, "production line": 6, "生产线": 6, "filter press": 7,
               "压滤机": 7, "crane": 6, "起重机": 6, "gantry crane": 7, "overhead crane": 7,
               "injection molding machine": 7, "注塑机": 7, "filling machine": 6,
               "灌装机": 6, "recycling": 3, "pelletizing": 6, "造粒": 6, "cnc machine": 7,
               # 整机短语：卖机器的不许被材料词抢走（见 v1.0 修订 R1）
               "cutting machine": 8, "laser cutting machine": 8, "making machine": 8,
               "machine tool": 7, "machine manufacturer": 7, "packaging machinery": 8,
               "food machinery": 8, "processing machine": 7, "设备制造": 5, "整机": 5},
        "fields": [("capacity", "产能与节拍"), ("power", "功率与电压"),
                   ("cert", "CE / UL"), ("oem", "OEM / ODM"), ("spare", "备件与售后"),
                   ("install", "安装调试"), ("accept", "FAT / SAT 验收")],
    },
    "METL": {
        "cn": "金属与金属制品", "en": "Metals & Metal Products", "usage": "industrial",
        "def": "钢材、型材、铸锻件、结构件与金属加工件",
        "not": ["紧固件与五金件（归 HARD）", "金属家具（归 FURN）", "矿产品原料（另议）"],
        "level2": ["钢材与型材", "钢结构件", "钣金加工件", "铸锻件", "精密机加工件", "金属表面处理"],
        "kw": {"steel": 5, "钢": 4, "metal": 3, "金属": 3, "stainless": 4, "不锈钢": 5,
               "aluminum": 3, "铝型材": 5, "profile": 3, "型材": 4, "structural steel": 7,
               "钢结构": 6, "sheet metal": 6, "钣金": 6, "casting": 4, "铸件": 5,
               "fabrication": 3, "machining": 3, "cnc": 3},
        "fields": [("grade", "牌号 304·316·Q235"), ("finish", "表面处理"),
                   ("tolerance", "公差"), ("std", "执行标准 ASTM·EN·JIS"),
                   ("process", "加工能力 切割·焊接·CNC"), ("mtc", "材质证明 MTC")],
    },
    "CHEM": {
        "cn": "化工、橡塑与工业材料", "en": "Chemicals, Plastics & Industrial Materials", "usage": "industrial",
        "def": "化工原料、塑料橡胶原料、复合材料与工业耗材",
        "not": ["塑料制品成品（按用途分）", "涂料成品（另议）", "医药原料（归 MEDI）"],
        "level2": ["塑料与橡胶原料", "树脂与助剂", "胶粘剂", "颜料与色母", "复合材料", "工业清洗与耗材"],
        "kw": {"chemical": 5, "化工": 6, "resin": 5, "树脂": 5, "polymer": 5, "聚合物": 5,
               "plastic raw material": 7, "塑料原料": 7, "additive": 4, "助剂": 5,
               "adhesive": 5, "胶粘": 5, "pigment": 5, "颜料": 5, "masterbatch": 6,
               "色母": 6, "compound": 3, "msds": 4, "reach": 4},
        "fields": [("cas", "CAS 与牌号"), ("docs", "MSDS / TDS"), ("purity", "纯度"),
                   ("pack", "包装规格 IBC·桶"), ("danger", "危险品运输"), ("reach", "REACH")],
    },
    "ELEC": {
        "cn": "电气、能源与自动化", "en": "Electrical, Energy & Automation", "usage": "industrial",
        "def": "输配电、储能、光伏、工业自动化与控制元件",
        "not": ["家用电器（归 CELC）", "电动车辆动力（归 AUTO）", "照明灯具（归 CELC）"],
        "level2": ["输配电设备", "光伏与储能", "工业自动化", "电缆与线束", "电机与驱动", "照明工程"],
        "kw": {"electrical": 4, "电气": 4, "transformer": 6, "变压器": 6, "solar": 5,
               "光伏": 6, "inverter": 6, "逆变器": 6, "switchgear": 7, "配电柜": 7,
               "automation": 4, "自动化": 4, "plc": 5, "cable": 4, "电缆": 5,
               "energy storage": 6, "储能": 6, "motor": 3, "电机": 4},
        "fields": [("voltage", "电压与频率"), ("ip", "防护等级 IP"),
                   ("cert", "CE / UL / CB"), ("efficiency", "能效等级"), ("wiring", "接线图")],
    },
    "AUTO": {
        "cn": "汽配与车辆", "en": "Auto Parts & Vehicles", "usage": "industrial",
        "def": "车辆零部件、总成、改装件及整车",
        "not": ["工程机械（归 MACH）", "汽车装饰件（按材质归）", "两轮车配件（另议）"],
        "level2": ["动力总成与电驱", "底盘与制动", "车身与内外饰", "电气与电子件", "改装件", "整车与专用车"],
        "kw": {"auto parts": 7, "汽配": 7, "automotive": 5, "汽车": 4, "vehicle": 3,
               "powertrain": 7, "动力总成": 7, "brake": 5, "刹车": 5, "e-drive": 6,
               "电驱": 6, "battery pack": 5, "电池包": 5, "oem number": 5, "适配车型": 6,
               "ev": 3, "chassis": 5, "底盘": 5, "tire": 4},
        "fields": [("oe", "OE 号与适配车型"), ("cert", "IATF 16949 / E-mark"),
                   ("material", "材质"), ("warranty_km", "质保里程"), ("moq", "MOQ")],
    },
    "CONS": {
        "cn": "建筑与装饰材料", "en": "Building & Decorative Materials", "usage": "industrial",
        "def": "结构材料、铺装材料、墙面与装饰材料",
        "not": ["家具（归 FURN）", "五金件（归 HARD）", "门窗整件（另议）"],
        "level2": ["装饰马赛克与贴片", "瓷砖与岩板", "墙板与吊顶", "地板", "石材", "保温与防水"],
        "kw": {"building material": 7, "建材": 6, "mosaic": 7, "马赛克": 7, "tile": 5,
               "瓷砖": 6, "wall panel": 6, "墙板": 6, "flooring": 5, "地板": 5,
               "stone": 4, "石材": 5, "decorative": 3, "装饰材料": 6, "insulation": 5,
               "保温": 5, "waterproof membrane": 6, "aluminum composite": 6},
        "fields": [("spec", "规格尺寸"), ("fire", "防火等级 A·B1"),
                   ("wear", "耐磨与防滑等级"), ("install", "铺贴方式"),
                   ("color_batch", "色差批号"), ("moq", "MOQ")],
    },
    "HARD": {
        "cn": "五金工具与工业零部件", "en": "Hardware, Tools & Components", "usage": "industrial",
        "def": "手工具、紧固件、轴承、液压气动、精密零件；含安全鞋与工装靴",
        "not": ["整机设备（归 MACH）", "金属原材料（归 METL）", "运动鞋（归 SPOR）"],
        "level2": ["手工具与电动工具", "紧固件", "轴承与传动", "液压与气动", "阀门与管件",
                   "精密机加工零件", "安全鞋与职业防护"],
        "kw": {"hardware": 4, "五金": 5, "fastener": 6, "紧固件": 6, "screw": 4, "螺丝": 4,
               "bearing": 6, "轴承": 6, "hand tool": 6, "手工具": 6, "tool": 3,
               "hydraulic fitting": 7, "液压接头": 7, "valve": 5, "阀门": 5,
               "safety shoe": 7, "安全鞋": 7, "work boot": 7, "工作靴": 7,
               "safety footwear": 7, "en iso 20345": 7, "precision part": 6, "精密零件": 6},
        "fields": [("material_hardness", "材质与硬度"), ("tolerance", "公差"),
                   ("finish", "表面处理"), ("std", "标准 DIN·ANSI"),
                   ("tooling", "模具费"), ("moq", "MOQ")],
    },
    "MEDI": {
        "cn": "医疗健康与专业美容设备", "en": "Medical, Health & Aesthetic Devices", "usage": "commercial",
        "def": "诊疗、康复、检测设备与专业医美设备",
        "not": ["日用美容仪（归 CELC）", "化妆品（归 BEAU）", "保健品（归 FOOD）"],
        "level2": ["医美激光与射频", "影像与诊断", "口腔设备", "康复与理疗", "手术器械", "实验室与检测"],
        "kw": {"medical": 5, "医疗": 5, "laser": 4, "激光": 4, "aesthetic": 6, "医美": 7,
               "clinic": 4, "诊所": 4, "diagnostic": 5, "诊断": 5, "rehabilitation": 6,
               "康复": 6, "dental": 6, "口腔": 5, "ultrasound": 6, "超声": 5,
               "surgical": 5, "手术": 5, "rf": 3, "ce mdr": 6, "510k": 6},
        "fields": [("reg", "注册证 / CE MDR / FDA 510(k)"), ("clinical", "临床数据"),
                   ("indication", "适应症"), ("service", "培训与售后"),
                   ("consumable", "耗材供应")],
    },
    "COMM": {
        "cn": "商用设备与酒店餐饮用品", "en": "Commercial Equipment & Hospitality", "usage": "commercial",
        "def": "餐饮、酒店、零售、办公场所使用的设备与用品",
        "not": ["食品加工机械（归 MACH）", "办公文具（归 BABY 文教）", "商用家具（归 FURN，打 contract 标签）"],
        "level2": ["商用厨房设备", "制冷与展示柜", "餐饮器皿", "酒店客房用品",
                   "零售陈列", "清洁与洗衣设备"],
        "kw": {"commercial kitchen": 7, "commercial kitchen equipment": 9,
               "商用厨房": 7, "restaurant equipment": 7, "kitchen equipment": 8,
               "catering equipment": 8, "hotel equipment": 7, "hotel supply": 7,
               "餐饮设备": 7, "酒店用品": 7, "hospitality": 6,
               "refrigeration": 5, "冷柜": 6, "display case": 6, "展示柜": 6,
               "catering": 5, "咖啡机": 6, "espresso": 6, "tableware": 5, "餐具": 5},
        "fields": [("size_capacity", "尺寸与容量"), ("power_gas", "电 / 燃气规格"),
                   ("hygiene", "卫生认证 NSF·CE"), ("install", "安装条件"),
                   ("service_net", "售后网点")],
    },
}

# ---------------------------------------------------------------------------
# 标签体系（多值，永不计入分位数）
# ---------------------------------------------------------------------------

TAG_GROUPS = {
    "material": "材质",
    "process": "工艺",
    "cert": "认证",
    "customer": "客户类型",
    "application": "应用场景",
}

TAGS = {
    "material": ["304 不锈钢", "316 不锈钢", "碳钢", "铝合金", "黄铜", "实木", "橡木", "松木",
                 "MDF", "竹材", "PET", "PP", "PE", "PVC", "ABS", "硅胶", "棉", "涤纶",
                 "真皮", "玻璃", "陶瓷", "石材", "纸板", "瓦楞纸"],
    "process": ["挤出", "注塑", "吹塑", "CNC 加工", "激光切割", "钣金折弯", "焊接", "压铸",
                "冲压", "胶印", "凹印", "柔印", "烫金", "模切", "涂布", "电镀", "阳极氧化",
                "喷涂", "缝制", "针织"],
    "cert": ["CE", "UL", "FCC", "RoHS", "FDA", "CE MDR", "ISO 9001", "ISO 13485",
             "IATF 16949", "BSCI", "OEKO-TEX", "FSC", "HACCP", "BRC", "FSSC 22000",
             "NSF", "EN 71", "ASTM F963", "EN ISO 20345", "REACH", "GS", "EMC"],
    "customer": ["品牌方", "经销商", "批发商", "工程商", "零售门店", "餐饮门店", "酒店",
                 "医院与诊所", "美容机构", "工厂", "贸易商"],
    "application": ["户外", "商用厨房", "洁净室", "船用", "车载", "医疗环境", "酒店客房",
                    "零售陈列", "工地", "冷链"],
}

# 特例覆盖：行业默认用途域之外的个例，必须写明原因，不许默默改
USAGE_OVERRIDES = {
    "FURN+contract": ("commercial", "酒店与工程定制家具，买家为工程商与酒店"),
    "HARD+safety": ("industrial", "安全鞋与工装靴，买家为工业采购与工地供应商"),
}


def decide_usage(industry_code, tags=None):
    """按判定顺序给出用途域。命中特例返回 override 原因，否则用行业默认值。"""
    tags = tags or []
    key = None
    if industry_code == "FURN" and "contract" in tags:
        key = "FURN+contract"
    if industry_code == "HARD" and "safety" in tags:
        key = "HARD+safety"
    if key and key in USAGE_OVERRIDES:
        usage, reason = USAGE_OVERRIDES[key]
        return usage, "override", reason
    ind = INDUSTRIES.get(industry_code)
    if not ind:
        return None, "unclassified", "无法判定：关键信息不足，保留 candidate 不猜"
    return ind["usage"], "default", ind["def"]


def form_schema(industry_code):
    """给表单用：通用 5 项 + 该行业专属字段。"""
    ind = INDUSTRIES.get(industry_code)
    if not ind:
        return {"code": None, "fields": list(GENERIC_FIELDS)}
    return {
        "code": industry_code,
        "name": ind["cn"],
        "usage": ind["usage"],
        "fields": list(GENERIC_FIELDS) + list(ind["fields"]),
    }


def level2_list(industry_code):
    return INDUSTRIES.get(industry_code, {}).get("level2", [])


def bucket_rule(n):
    """发布规则：样本量决定能发布什么。"""
    if n >= BUCKET_PUBLISH:
        return "percentile", "可发布分位数"
    if n >= BUCKET_TIER:
        return "tier", "仅发布前/中/后三档"
    return "absolute", "样本不足，不做横向对比"


def all_codes():
    return list(INDUSTRIES.keys())


if __name__ == "__main__":
    print("一级行业目录 v1.0：%d 类" % len(INDUSTRIES))
    for code, ind in INDUSTRIES.items():
        print("  %-5s %-14s %-10s 二级 %d 类 字段 %d 项" % (
            code, ind["cn"], USAGE[ind["usage"]], len(ind["level2"]), len(ind["fields"])))
    print("\n字段总数（通用 5 + 专属）：", sum(len(i["fields"]) for i in INDUSTRIES.values()) + 5)
