"""C1 冷启动数据源注册表（URL 均经核实，版本/规模见 A1 调研报告 §3.1）。

核实记录（2026-08-23）：
- SymMap v2.0：http://www.symmap.org/download/ 七类描述文件直链；
- BATMAN-TCM 2.0：官网为 SPA 无直链，采用 HuggingFace 官方镜像
  f-galkin/batman2（CC BY-NC 4.0，Insilico Medicine 整理，DOI 10.57967/hf/3314）；
- nmm-data：GitHub shennong-program/nmm-data（CC-BY-4.0，2020 药典 616 条）；
- OpenKG 174 方剂：data.openkg.cn 数据集直链（君臣佐使+药典剂量）；
- GB/T 15657-2021：中华中医药学会官网公开 PDF（204 页官方版）。

GB/T 16751.2（证候主症/次症依据）无公开电子版，C2.4 人工结构化时按纸本/教材，
C1.8 仅登记获取途径，不入 data/raw。
"""

from tcm_kg.pipeline.download import FileSpec, SourceSpec

_SYMMAP_BASE = "http://www.symmap.org/static/download/V2.0"


def _symmap(name: str) -> FileSpec:
    """SymMap 描述文件 URL 模板（含空格需编码）。"""
    encoded = f"SymMap%20v2.0%2C%20{name}%20file.xlsx"
    return FileSpec(url=f"{_SYMMAP_BASE}/{encoded}", filename=f"symmap_v2_{name}.xlsx")


_SYM_MAP = SourceSpec(
    name="symmap",
    version="v2.0",
    subdir="symmap",
    files=(
        _symmap("SMHB"),  # Herb 698（含性味归经）
        _symmap("SMTS"),  # TCM symptom 2285
        _symmap("SMMS"),  # MM symptom 1148
        _symmap("SMIT"),  # Ingredient 26035（二阶段）
        _symmap("SMTT"),  # Target 20965（不入图谱，备查）
        _symmap("SMDE"),  # Disease 14086
        _symmap("SMSY"),  # Syndrome 233
    ),
)

_BATMAN_BASE = "https://huggingface.co/datasets/f-galkin/batman2/resolve/main/data"

BATMAN_TCM = SourceSpec(
    name="batman",
    version="2.0",
    subdir="batman",
    files=(
        FileSpec(
            url=f"{_BATMAN_BASE}/batman_formulas.csv",
            filename="batman_formulas.csv",
        ),  # 54832 复方（C1.2）
        FileSpec(url=f"{_BATMAN_BASE}/batman_herbs.csv", filename="batman_herbs.csv"),
        # batman_ingredients.csv（>1GB）：Component 属二阶段加载，推迟到需要时再取
    ),
)

NMM_DATA = SourceSpec(
    name="nmm",
    version="2020-chp",
    subdir="nmm",
    files=(
        FileSpec(
            url=(
                "https://raw.githubusercontent.com/shennong-program/nmm-data/main/"
                "data/nmm-chinese-pharmacopoeia-2020.csv"
            ),
            filename="nmm-chinese-pharmacopoeia-2020.csv",
        ),  # 616 条药典目录（对齐锚点，C1.3）
    ),
)

OPENKG_174 = SourceSpec(
    name="openkg",
    version="174-formulas",
    subdir="openkg",
    files=(
        FileSpec(
            url=(
                "http://data.openkg.cn/dataset/f9eb2263-f600-45e8-9ddb-a33596647b5d/"
                "resource/4eb4c798-1b23-44eb-a7ad-713c26b7cdeb/download/174.xlsx"
            ),
            filename="openkg_174_formulas.xlsx",
        ),  # 174 经典方剂：君臣佐使+药典标准化剂量（配伍金标准，C1.4）
    ),
)

GBT_15657 = SourceSpec(
    name="gbt15657",
    version="2021",
    subdir="gbt15657",
    files=(
        FileSpec(
            # 原址 cacm.org.cn/wp-content/uploads/2022/03/ 已 404，
            # 经 Internet Archive 固定快照获取（内容为 204 页官方 PDF）
            url=(
                "https://web.archive.org/web/2024/"
                "https://www.cacm.org.cn/wp-content/uploads/2022/03/"
                "%E4%B8%AD%E5%8C%BB%E7%97%85%E8%AF%81%E5%88%86%E7%B1%BB%E4%B8%8E%E4%BB%A3%E7%A0%81.pdf"
            ),
            filename="gbt15657-2021.pdf",
        ),  # 1369 病 + 2060 证候 + 附录 A 治法（分类树骨架，C1.5）
    ),
)

ALL_SOURCES: tuple[SourceSpec, ...] = (_SYM_MAP, BATMAN_TCM, NMM_DATA, OPENKG_174, GBT_15657)
