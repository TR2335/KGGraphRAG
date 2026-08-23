"""curated 安全清单 parser（C3.5）→ 禁忌边（安全红线，ADR-013）。

data/curated/ 四个清单（C2 人工结构化，C2.6 抽查前为 v0）：
- shiba_fan.csv       → CONTRAINDICATED_WITH（十八反，组内 subject × object 全配对）
- shijiu_wei.csv      → CONTRAINDICATED_WITH（十九畏；犀角对药典未收载 → 跳过）
- pregnancy_contra.csv→ PREGNANCY_CONTRA（Herb → Category('妊娠禁忌')，level 三级）
- toxic_exclusion.csv → 不产边（L1 过滤依据，由 C9 加载器消费）

异名归一：朴硝/牙硝→芒硝、官桂→肉桂（见 shijiu_wei.csv note 列）。
"""

import csv
from collections.abc import Iterator
from typing import Any, ClassVar

from tcm_kg.ontology import (
    PREGNANCY_CATEGORY_NAME,
    Category,
    ContraindicatedWith,
    ContraType,
    EntityType,
    NodeRef,
    PregnancyContra,
    PregnancyLevel,
    ProvenanceMethod,
    SourceType,
)
from tcm_kg.pipeline.parsers.base import (
    Envelope,
    SourceParser,
    entity_envelope,
    relation_envelope,
)

# 十九畏中的异名 → 图谱规范名
_NAME_NORMALIZE = {"朴硝": "芒硝", "牙硝": "芒硝", "官桂": "肉桂"}
# 犀角：药典未收载（1993 年起禁用），图谱不建节点 → 相关禁忌对仅存文档；
# 密陀僧虽药典未收载，但按 note 保留文献级禁忌边
_SKIP_HERBS = {"犀角"}


class CuratedParser(SourceParser):
    """C2 人工结构化清单（v0，双人核对 C2.6 通过后升 v1）。"""

    source_id = "src-curator-v0"
    source_name = "人工整理安全清单 v0（十八反/十九畏/妊娠禁忌）"
    source_type = SourceType.MANUALLY_CURATED
    citation = "药典2020【注意】项 + 国务院令第23号 + 高校教材《中药学》（C2.6 抽查待完成）"

    CURATED_DIR: ClassVar[str] = "curated"

    def parse(self, raw_dir: Any) -> Iterator[Envelope]:
        curated = raw_dir.parent / self.CURATED_DIR
        yield entity_envelope(self.source_entity())
        yield from self._parse_shiba_fan(curated / "shiba_fan.csv")
        yield from self._parse_shijiu_wei(curated / "shijiu_wei.csv")
        yield from self._parse_pregnancy(curated / "pregnancy_contra.csv")

    def _prov_curated(self) -> Any:
        return self._prov(method=ProvenanceMethod.CURATED, confidence=1.0)

    # ---------- 十八反 ----------

    def _parse_shiba_fan(self, path: Any) -> Iterator[Envelope]:
        if not path.exists():
            return
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        by_group: dict[str, dict[str, Any]] = {}
        for row in rows:
            group = by_group.setdefault(
                row["group"], {"subject": [], "object": [], "verse": row["verse"]}
            )
            group[row["role"]].append(row["name"])
        for members in by_group.values():
            for subject in members["subject"]:
                for obj in members["object"]:
                    yield relation_envelope(
                        ContraindicatedWith(
                            start=NodeRef(label=EntityType.HERB, name=subject),
                            end=NodeRef(label=EntityType.HERB, name=obj),
                            type=ContraType.EIGHTEEN_ANTAGONISMS,
                            verse=members["verse"],
                            provenance=self._prov_curated(),
                        )
                    )

    # ---------- 十九畏 ----------

    def _parse_shijiu_wei(self, path: Any) -> Iterator[Envelope]:
        if not path.exists():
            return
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        for row in rows:
            herb_a = _NAME_NORMALIZE.get(row["herb_a"], row["herb_a"])
            herb_b = _NAME_NORMALIZE.get(row["herb_b"], row["herb_b"])
            if herb_a in _SKIP_HERBS or herb_b in _SKIP_HERBS:
                continue
            yield relation_envelope(
                ContraindicatedWith(
                    start=NodeRef(label=EntityType.HERB, name=herb_a),
                    end=NodeRef(label=EntityType.HERB, name=herb_b),
                    type=ContraType.NINETEEN_INCOMPATIBILITIES,
                    verse=row["verse"],
                    provenance=self._prov_curated(),
                )
            )

    # ---------- 妊娠禁忌 ----------

    def _parse_pregnancy(self, path: Any) -> Iterator[Envelope]:
        if not path.exists():
            return
        # 双轨建模（§3）：PREGNANCY_CONTRA 指向 Category('妊娠禁忌') 节点
        yield entity_envelope(
            Category(
                name=PREGNANCY_CATEGORY_NAME,
                tree_path="safety.pregnancy",
                level=1,
                provenance=self._prov_curated(),
            )
        )
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        for row in rows:
            yield relation_envelope(
                PregnancyContra(
                    start=NodeRef(label=EntityType.HERB, name=row["name"]),
                    end=NodeRef(label=EntityType.CATEGORY, name=PREGNANCY_CATEGORY_NAME),
                    level=PregnancyLevel(row["level"]),
                    provenance=self._prov_curated(),
                )
            )
