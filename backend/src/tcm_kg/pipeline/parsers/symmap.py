"""SymMap v2.0 parser（C3.2）→ Herb / SymptomTCM / SymptomWM / Pattern。

文件与映射（data/raw/symmap/，来源 symmap.org v2.0 下载页）：
- SMHB → Herb（698 行有效；性味串内嵌毒性标记，如"辛,苦,温,有小毒"）
- SMTS → SymptomTCM（仅 Ontological terms；Synonymous terms 为异名，本文件无
  归属目标，留待 C6 对齐阶段处理）
- SMMS → SymptomWM（英文名，SymMap 口径即英文 UMLS 系）
- SMSY → Pattern（233 证候）
- SMDE（西医疾病）暂缓：SymMap 提供 ICD-10 码，而本体 DiseaseWM 必填 ICD-11，
  需 ICD-API 桥接后入库（C6/二阶段），本阶段不产出。

行过滤：Suppress != 0 的行为官方废弃术语，一律跳过。
"""

from collections.abc import Iterator
from typing import Any, ClassVar

import pandas as pd

from tcm_kg.ontology import (
    Flavor,
    Herb,
    Meridian,
    Nature,
    Pattern,
    SourceType,
    SymptomTCM,
    SymptomWM,
    Toxicity,
)
from tcm_kg.pipeline.parsers.base import (
    Envelope,
    SourceParser,
    entity_envelope,
    iter_safe,
    records,
)

_NATURES = {n.value for n in Nature}
_FLAVORS = {f.value for f in Flavor}
_MERIDIANS = {m.value for m in Meridian}
# 性味串中的毒性标记 → 本体 Toxicity
_TOXICITY_TOKENS = {
    "有毒": Toxicity.TOXIC,
    "有小毒": Toxicity.SLIGHT,
    "有大毒": Toxicity.HIGHLY_TOXIC,
}


def parse_properties(raw: str | None) -> tuple[list[Flavor], Nature | None, Toxicity | None]:
    """性味串 → (药味, 药性, 毒性)。

    样例：
        "辛,微苦,平"       → ([辛, 苦], 平, None)
        "辛,苦,温,有小毒"  → ([辛, 苦], 温, 小毒)
        "辛,热,有大毒"     → ([辛], 热, 大毒)
    规则：毒性标记（有毒/有小毒/有大毒）单独识别；"微X"药味归一为 X
    （本体 Flavor 无微味档，微寒/微温为药性不受影响）；无法识别的 token 丢弃。
    """
    flavors: list[Flavor] = []
    nature: Nature | None = None
    toxicity: Toxicity | None = None
    if not raw or pd.isna(raw):
        return flavors, nature, toxicity
    for token in str(raw).replace("、", ",").replace("；", ",").split(","):
        token = token.strip()
        if not token:
            continue
        if token in _TOXICITY_TOKENS:
            toxicity = _TOXICITY_TOKENS[token]
            continue
        if token in _NATURES:
            nature = Nature(token)
            continue
        if token in _FLAVORS:
            flavors.append(Flavor(token))
            continue
        if token.startswith("微") and token[1:] in _FLAVORS:
            flavors.append(Flavor(token[1:]))
    return flavors, nature, toxicity


def parse_meridians(raw: str | None) -> list[Meridian]:
    """归经串 → [Meridian]；无法识别的 token 丢弃。"""
    if not raw or pd.isna(raw):
        return []
    result: list[Meridian] = []
    for token in str(raw).replace("、", ",").split(","):
        token = token.strip().rstrip("经")
        if token in _MERIDIANS:
            result.append(Meridian(token))
    return result


def _clean(value: object) -> str | None:
    """pandas 单元格 → 干净字符串（NaN/空 → None）。"""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    text = str(value).strip()
    return text or None


class SymMapParser(SourceParser):
    """SymMap v2.0（症状映射整合数据库，NAR 2019）。"""

    source_id = "src-symmap"
    source_name = "SymMap v2.0"
    source_type = SourceType.DATABASE
    citation = (
        "Wu Y, Zhang F, Yang K, et al. SymMap: an integrative database of traditional "
        "Chinese medicine enhanced by symptom mapping. Nucleic Acids Research. "
        "2019;47(D1):D1110-D1117."
    )
    license_note = "机构版权（北中医/中科院计算所/北交大），学术引用使用"

    SUBDIR: ClassVar[str] = "symmap"
    FILE_HERB: ClassVar[str] = "symmap_v2_SMHB.xlsx"
    FILE_TCM_SYMPTOM: ClassVar[str] = "symmap_v2_SMTS.xlsx"
    FILE_MM_SYMPTOM: ClassVar[str] = "symmap_v2_SMMS.xlsx"
    FILE_SYNDROME: ClassVar[str] = "symmap_v2_SMSY.xlsx"

    def parse(self, raw_dir: Any) -> Iterator[Envelope]:
        base = raw_dir / self.SUBDIR
        yield entity_envelope(self.source_entity())
        yield from self._parse_herbs(base / self.FILE_HERB)
        yield from self._parse_tcm_symptoms(base / self.FILE_TCM_SYMPTOM)
        yield from self._parse_mm_symptoms(base / self.FILE_MM_SYMPTOM)
        yield from self._parse_syndromes(base / self.FILE_SYNDROME)

    # ---------- SMHB → Herb ----------

    def _parse_herbs(self, path: Any) -> Iterator[Envelope]:
        df = pd.read_excel(path)
        active = df[df["Suppress"] == 0]
        rows = records(active)
        seen: set[str] = set()
        for row in rows:
            yield from iter_safe(self.source_id, [row], lambda r: self._herb_records(r, seen))

    def _herb_records(self, row: dict[str, Any], seen: set[str]) -> Iterator[Envelope]:
        name = _clean(row["Chinese_name"])
        if not name:
            return
        if name in seen:
            return
        seen.add(name)
        flavors, nature, toxicity = parse_properties(row.get("Properties_Chinese"))
        alias_raw = _clean(row.get("Alias"))
        yield entity_envelope(
            Herb(
                name=name,
                aliases=[a.strip() for a in alias_raw.replace("、", ",").split(",") if a.strip()]
                if alias_raw
                else [],
                pinyin=_clean(row.get("Pinyin_name")),
                latin=_clean(row.get("Latin_name")),
                nature=nature,
                flavors=flavors,
                meridians=parse_meridians(row.get("Meridians_Chinese")),
                toxicity=toxicity,
                standard_ref="SymMap v2.0",
                provenance=self._prov(),
            )
        )

    # ---------- SMTS → SymptomTCM ----------

    def _parse_tcm_symptoms(self, path: Any) -> Iterator[Envelope]:
        df = pd.read_excel(path)
        # 仅本义术语建实体；同义术语（Synonymous terms）为异名，本文件无归属目标
        active = df[(df["Suppress"] == 0) & (df["Type"] == "Ontological terms")]
        rows = records(active)
        seen: set[str] = set()
        for row in rows:
            yield from iter_safe(
                self.source_id, [row], lambda r: self._symptom_tcm_records(r, seen)
            )

    def _symptom_tcm_records(self, row: dict[str, Any], seen: set[str]) -> Iterator[Envelope]:
        name = _clean(row["TCM_symptom_name"])
        if not name or name in seen:
            return
        seen.add(name)
        yield entity_envelope(
            SymptomTCM(
                name=name,
                pinyin=_clean(row.get("Symptom_pinYin")),
                provenance=self._prov(),
            )
        )

    # ---------- SMMS → SymptomWM ----------

    def _parse_mm_symptoms(self, path: Any) -> Iterator[Envelope]:
        df = pd.read_excel(path)
        active = df[df["Suppress"] == 0]
        rows = records(active)
        seen: set[str] = set()
        for row in rows:
            yield from iter_safe(self.source_id, [row], lambda r: self._symptom_wm_records(r, seen))

    def _symptom_wm_records(self, row: dict[str, Any], seen: set[str]) -> Iterator[Envelope]:
        name = _clean(row["MM_symptom_name"])
        if not name or name in seen:
            return
        seen.add(name)
        yield entity_envelope(SymptomWM(name=name, en_name=name, provenance=self._prov()))

    # ---------- SMSY → Pattern ----------

    def _parse_syndromes(self, path: Any) -> Iterator[Envelope]:
        df = pd.read_excel(path)
        active = df[df["Suppress"] == 0]
        rows = records(active)
        seen: set[str] = set()
        for row in rows:
            yield from iter_safe(self.source_id, [row], lambda r: self._pattern_records(r, seen))

    def _pattern_records(self, row: dict[str, Any], seen: set[str]) -> Iterator[Envelope]:
        name = _clean(row["Syndrome_name"])
        if not name or name in seen:
            return
        seen.add(name)
        yield entity_envelope(Pattern(name=name, provenance=self._prov()))
