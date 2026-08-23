"""OpenKG 174 方剂 parser（C3.5）→ Formula + COMPOSED_OF（配伍金标准）。

数据：中国中医科学院《174首中医经典方剂结构化数据集》（君臣佐使 + 药典标准化剂量）。
表结构为"方剂 × 药味"展开行（1249 行）：每行一味药，剂量可空（如蜂蜜作引）。
"""

from collections.abc import Iterator
from typing import Any, ClassVar

import pandas as pd

from tcm_kg.ontology import (
    ComposedOf,
    DoseUnit,
    EntityType,
    Formula,
    FormulaRole,
    NodeRef,
    ProvenanceMethod,
    SourceType,
)
from tcm_kg.pipeline.parsers.base import (
    Envelope,
    SourceParser,
    entity_envelope,
    iter_safe,
    records,
    relation_envelope,
)
from tcm_kg.pipeline.parsers.symmap import _clean

_ROLES = {
    "君": FormulaRole.MONARCH,
    "臣": FormulaRole.MINISTER,
    "佐": FormulaRole.ASSISTANT,
    "使": FormulaRole.ENVOY,
}
_UNITS = {
    "克": DoseUnit.GRAM,
    "g": DoseUnit.GRAM,
    "毫克": DoseUnit.MILLIGRAM,
    "mg": DoseUnit.MILLIGRAM,
    "ml": DoseUnit.MILLILITER,
}


class OpenKGParser(SourceParser):
    """174 首经典方剂（OpenKG，配伍金标准）。"""

    source_id = "src-openkg"
    source_name = "OpenKG 174首中医经典方剂结构化数据集"
    source_type = SourceType.DATABASE
    citation = (
        "李园白、杨阳. 174首中医经典方剂结构化数据集. OpenKG, 2025. "
        "（中国中医科学院创新工程 CI2021A00508）"
    )
    license_note = "OpenKG 共享协议（非商用）"

    SUBDIR: ClassVar[str] = "openkg"
    FILE: ClassVar[str] = "openkg_174_formulas.xlsx"

    def parse(self, raw_dir: Any) -> Iterator[Envelope]:
        yield entity_envelope(self.source_entity())
        path = raw_dir / self.SUBDIR / self.FILE
        df = pd.read_excel(path)
        rows = records(df)
        seen_formulas: set[str] = set()
        for row in rows:
            yield from iter_safe(
                self.source_id, [row], lambda r: self._row_records(r, seen_formulas)
            )

    def _row_records(self, row: dict[str, Any], seen_formulas: set[str]) -> Iterator[Envelope]:
        formula_name = _clean(row.get("方剂名称"))
        herb_name = _clean(row.get("中药名称规范后"))
        if not formula_name or not herb_name:
            return
        if formula_name not in seen_formulas:
            seen_formulas.add(formula_name)
            yield entity_envelope(Formula(name=formula_name, provenance=self._prov()))
        yield relation_envelope(
            ComposedOf(
                start=NodeRef(label=EntityType.FORMULA, name=formula_name),
                end=NodeRef(label=EntityType.HERB, name=herb_name),
                dose=_dose(row.get("核对后的中药剂量")),
                unit=_unit(row.get("核对后的剂量单位")),
                role=_role(row.get("地位（君臣佐使）")),
                provenance=self._prov(method=ProvenanceMethod.DB_IMPORT, confidence=0.95),
            )
        )


def _dose(value: object) -> float | None:
    """剂量 → float（克）；空/非法 → None。"""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    try:
        result = float(str(value))  # str() 兼容 numpy 标量
    except (TypeError, ValueError):
        return None
    return result if result > 0 else None


def _unit(value: object) -> DoseUnit | None:
    text = _clean(value)
    return _UNITS.get(text) if text else None


def _role(value: object) -> FormulaRole | None:
    text = _clean(value)
    return _ROLES.get(text) if text else None
