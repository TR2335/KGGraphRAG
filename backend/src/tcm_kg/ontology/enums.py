"""本体枚举定义 —— 与 docs/ontology-design.md §4 零偏差。

约定：标识符英文、枚举值用中文规范术语；任何枚举值变更必须先改设计文档
（schema 变更流程见 ontology-design.md §6）。SourceType / ProvenanceMethod
分别来自设计文档 §2.11 与 §5。
"""

from enum import StrEnum


class Nature(StrEnum):
    """药性（§4：寒热温凉平八级）。"""

    COLD = "寒"
    SLIGHTLY_COLD = "微寒"
    COOL = "凉"
    NEUTRAL = "平"
    WARM = "温"
    SLIGHTLY_WARM = "微温"
    HOT = "热"
    EXTREMELY_HOT = "大热"


class Flavor(StrEnum):
    """药味（§4：酸苦甘辛咸涩淡）。"""

    SOUR = "酸"
    BITTER = "苦"
    SWEET = "甘"
    PUNGENT = "辛"
    SALTY = "咸"
    ASTRINGENT = "涩"
    BLAND = "淡"


class Meridian(StrEnum):
    """归经（§4：十二经）。"""

    LUNG = "肺"
    LARGE_INTESTINE = "大肠"
    STOMACH = "胃"
    SPLEEN = "脾"
    HEART = "心"
    SMALL_INTESTINE = "小肠"
    BLADDER = "膀胱"
    KIDNEY = "肾"
    PERICARDIUM = "心包"
    TRIPLE_ENERGIZER = "三焦"
    GALLBLADDER = "胆"
    LIVER = "肝"


class Toxicity(StrEnum):
    """毒性分级（§4：无毒/小毒/有毒/大毒）。

    rank 为毒性严重度序（供 L2 方剂分级与 L3 剂量隐藏判定使用，§7）；
    requires_dose_masking 直接实现 §7.4 剂量隐藏矩阵的药材判定条件。
    """

    NONE = "无毒"
    SLIGHT = "小毒"
    TOXIC = "有毒"
    HIGHLY_TOXIC = "大毒"

    @property
    def rank(self) -> int:
        """严重度序：无毒=0 < 小毒=1 < 有毒=2 < 大毒=3。"""
        return {"无毒": 0, "小毒": 1, "有毒": 2, "大毒": 3}[self.value]

    @property
    def requires_dose_masking(self) -> bool:
        """剂量隐藏判定（§7.4）：毒性 ∈ {有毒, 大毒} → True。"""
        return self.rank >= Toxicity.TOXIC.rank


class SafetyLevel(StrEnum):
    """方剂安全分级（§4 / §7.1 L2）。

    注意：不存在 high_risk——含毒性管理品种生品的方剂在 L1 数据层即被过滤，
    根本不入库（ADR-013）。
    """

    SAFE = "safe"
    CAUTION = "caution"


class PregnancyLevel(StrEnum):
    """妊娠禁忌分级（§4：药典"注意"项口径）。"""

    PROHIBITED = "禁用"
    AVOID = "忌用"
    CAUTION = "慎用"
    UNMARKED = "无标记"


class FormulaRole(StrEnum):
    """方剂配伍角色（§4：君臣佐使）。"""

    MONARCH = "君"
    MINISTER = "臣"
    ASSISTANT = "佐"
    ENVOY = "使"


class FormulaType(StrEnum):
    """方剂类型（§4；中成药以属性建模而非独立实体，ADR-011）。"""

    CLASSIC = "经方"
    LATER = "时方"
    PATENT = "中成药"


class DosageForm(StrEnum):
    """剂型（§4）。"""

    PILL = "丸"
    POWDER = "散"
    PASTE = "膏"
    ELIXIR = "丹"
    GRANULE = "颗粒"
    ORAL_LIQUID = "口服液"
    TABLET = "片"
    CAPSULE = "胶囊"


class DoseUnit(StrEnum):
    """剂量单位（§4：古典单位按换算表折算为 g 后入库，原文存 raw_dose）。"""

    GRAM = "g"
    MILLIGRAM = "mg"
    MILLILITER = "ml"


class SynonymType(StrEnum):
    """七情配伍类型（§4）。

    相反（十八反）走 CONTRAINDICATED_WITH；相恶暂不建模。
    """

    MUTUAL_REINFORCEMENT = "相须"
    MUTUAL_ASSISTANCE = "相使"
    MUTUAL_RESTRAINT = "相畏"
    MUTUAL_DETOXICATION = "相杀"


class ContraType(StrEnum):
    """配伍禁忌类型（§4）。"""

    EIGHTEEN_ANTAGONISMS = "十八反"
    NINETEEN_INCOMPATIBILITIES = "十九畏"


class PatternCategory(StrEnum):
    """证候分类（§4：8 类，排除韩医四象）。"""

    EIGHT_PRINCIPLES = "八纲证"
    ETIOLOGY = "病因证"
    QI_BLOOD_FLUID = "气血津液证"
    ZANG_FU = "脏腑证"
    MERIDIAN = "经络证"
    SIX_CHANNEL = "六经证"
    TRIPLE_ENERGIZER = "三焦证"
    WEI_QI_YING_XUE = "卫气营血证"


class SourceType(StrEnum):
    """知识来源类型（§2.11）。"""

    CLASSIC_TEXT = "典籍"
    NATIONAL_STANDARD = "国家标准"
    PHARMACOPOEIA = "药典"
    DATABASE = "数据库"
    MANUALLY_CURATED = "人工整理"


class ProvenanceMethod(StrEnum):
    """知识获取方式（§5）。

    置信度约定：curated=1.0；db_import=0.95；llm_extract=模型自评（默认 0.7）；
    manual_review 永远最高优先（多源冲突展示按 confidence 排序）。
    """

    CURATED = "curated"
    DB_IMPORT = "db_import"
    LLM_EXTRACT = "llm_extract"
    MANUAL_REVIEW = "manual_review"
