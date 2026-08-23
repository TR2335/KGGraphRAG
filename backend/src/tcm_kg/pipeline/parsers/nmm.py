"""nmm-data parser（C3.5）→ Herb（药典 2020 目录对齐锚点）。

数据：shennong-program/nmm-data（CC-BY-4.0），616 条 2020 药典中药材目录。
角色：药材规范名的对齐锚点——SymMap 草药名与药典目录名在 C6 对齐时以本源为基准。
"""

from collections.abc import Iterator
from typing import Any, ClassVar

import pandas as pd

from tcm_kg.ontology import Herb, ProvenanceMethod, SourceType
from tcm_kg.pipeline.parsers.base import (
    Envelope,
    SourceParser,
    entity_envelope,
    iter_safe,
    records,
)
from tcm_kg.pipeline.parsers.symmap import _clean


class NmmParser(SourceParser):
    """Natural Materia Medica Catalogue（2020 药典目录）。"""

    source_id = "src-nmm"
    source_name = "nmm-data（2020 药典中药材目录）"
    source_type = SourceType.PHARMACOPOEIA
    citation = "shennong-program/nmm-data, CC-BY-4.0"
    license_note = "CC-BY-4.0"

    SUBDIR: ClassVar[str] = "nmm"
    FILE: ClassVar[str] = "nmm-chinese-pharmacopoeia-2020.csv"

    def parse(self, raw_dir: Any) -> Iterator[Envelope]:
        yield entity_envelope(self.source_entity())
        path = raw_dir / self.SUBDIR / self.FILE
        df = pd.read_csv(path)
        rows = records(df)
        seen: set[str] = set()
        for row in rows:
            yield from iter_safe(self.source_id, [row], lambda r: self._herb_records(r, seen))

    def _herb_records(self, row: dict[str, Any], seen: set[str]) -> Iterator[Envelope]:
        name = _clean(row.get("chinese_name"))
        if not name or name in seen:
            return
        seen.add(name)
        yield entity_envelope(
            Herb(
                name=name,
                latin=_clean(row.get("latin_name")),
                standard_ref="药典2020（nmm-data 目录）",
                provenance=self._prov(method=ProvenanceMethod.DB_IMPORT, confidence=0.95),
            )
        )
