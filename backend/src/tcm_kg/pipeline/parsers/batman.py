"""BATMAN-TCM 2.0 parser（C3.3）→ Formula + COMPOSED_OF（方剂层规模主力）。

数据（HF 镜像 f-galkin/batman2，CC BY-NC 4.0）：
- batman_herbs.csv：草药表（pref_name 为全大写拼音，synonyms 含中文名）；
- batman_formulas.csv：54832 方（pref_name 拼音，synonyms 含中文名，herbs 为拼音列表）。

策略（关键决策，与 ADR-013 联动）：
1. 规范名取中文（synonyms 首个中文项）；无中文的方剂用拼音名（少见）。
2. herb 拼音 → 中文映射（实测 2053 味可映射）；**映射不到的组成边进隔离清单**
   （不建拼音 Herb 节点，避免污染中文规范名空间、阻碍 C6 对齐）。
3. 实测边命中率约 70% → BATMAN 方剂组成普遍不完整。**安全后果**：C9 加载时
   BATMAN 源方剂一律按 safety_level=caution 处理（无法证明组成完整即无法
   证明安全，保守分级触发剂量隐藏 §7.4）——在 C9 落地，此处记录决策依据。
4. 流式 csv 读取（525MB，csv.field_size_limit 放宽，不整载 pandas）。
"""

import ast
import csv
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

from tcm_kg.ontology import (
    ComposedOf,
    EntityType,
    Formula,
    NodeRef,
    ProvenanceMethod,
    SourceType,
)
from tcm_kg.pipeline.parsers.base import (
    Envelope,
    SourceParser,
    entity_envelope,
    relation_envelope,
)

_HAS_CJK = re.compile(r"[\u4e00-\u9fff]")
# 中文名允许的字符（含括号、·、空格等常见形态）
_ZH_NAME = re.compile(r"^[\u4e00-\u9fff（）()\[\]、·\s]+$")


def is_chinese(text: str) -> bool:
    """是否为中文名（含 CJK 且仅含中文标点集）。"""
    return bool(_HAS_CJK.search(text)) and bool(_ZH_NAME.fullmatch(text))


def first_chinese(synonyms: list[str]) -> str | None:
    """synonyms 列表中首个中文项。"""
    for s in synonyms:
        s = s.strip()
        if is_chinese(s):
            return s
    return None


def _parse_list(raw: str) -> list[str]:
    """Batman 的 Python list 字面量字符串 → list（坏行返回空）。"""
    try:
        result = ast.literal_eval(raw)
    except (ValueError, SyntaxError):
        return []
    return result if isinstance(result, list) else []


class BatmanParser(SourceParser):
    """BATMAN-TCM 2.0（成分-靶点数据库，NAR 2024；经 HF 镜像获取）。"""

    source_id = "src-batman"
    source_name = "BATMAN-TCM 2.0"
    source_type = SourceType.DATABASE
    citation = (
        "Kong X, Liu C, Zhang Z, et al. BATMAN-TCM 2.0: an enhanced integrative "
        "database for known and predicted interactions between traditional Chinese "
        "medicine ingredients and target proteins. Nucleic Acids Research. "
        "2024;52(D1):D1110-D1120."
    )
    license_note = "CC BY-NC 4.0（禁商用）；镜像 f-galkin/batman2"

    SUBDIR: ClassVar[str] = "batman"
    FILE_HERBS: ClassVar[str] = "batman_herbs.csv"
    FILE_FORMULAS: ClassVar[str] = "batman_formulas.csv"

    def parse(self, raw_dir: Any) -> Iterator[Envelope]:
        csv.field_size_limit(sys.maxsize)
        base = Path(raw_dir) / self.SUBDIR
        yield entity_envelope(self.source_entity())
        pinyin2zh = self._load_herb_map(base / self.FILE_HERBS)
        yield from self._parse_formulas(base / self.FILE_FORMULAS, pinyin2zh)

    def _load_herb_map(self, path: Path) -> dict[str, str]:
        """herbs.csv → {拼音 pref_name: 中文名}（首个中文 synonym）。"""
        mapping: dict[str, str] = {}
        if not path.exists():
            return mapping
        with path.open(encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f, delimiter="\t"):
                chinese = first_chinese(_parse_list(row.get("synonyms", "[]")))
                if chinese:
                    mapping[row["pref_name"]] = chinese
        return mapping

    def _parse_formulas(self, path: Path, pinyin2zh: dict[str, str]) -> Iterator[Envelope]:
        if not path.exists():
            return
        seen_formulas: set[str] = set()
        with path.open(encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f, delimiter="\t"):
                yield from self._formula_records(row, pinyin2zh, seen_formulas)

    def _formula_records(
        self, row: dict[str, str], pinyin2zh: dict[str, str], seen: set[str]
    ) -> Iterator[Envelope]:
        synonyms = _parse_list(row.get("synonyms", "[]"))
        chinese_name = first_chinese(synonyms)
        pinyin = (row.get("pref_name") or "").strip()
        formula_name = chinese_name or pinyin
        if not formula_name:
            return
        if formula_name not in seen:
            seen.add(formula_name)
            yield entity_envelope(
                Formula(
                    name=formula_name,
                    aliases=[s.strip() for s in synonyms if s.strip() and s != chinese_name],
                    pinyin=pinyin or None,
                    provenance=self._prov(method=ProvenanceMethod.DB_IMPORT, confidence=0.95),
                )
            )
        # 组成边：仅映射到中文规范名的药；未映射进隔离（见模块 docstring 决策 2）
        for herb_pinyin in _parse_list(row.get("herbs", "[]")):
            herb_zh = pinyin2zh.get(herb_pinyin)
            if herb_zh is None:
                yield {
                    "kind": "quarantine",
                    "source": self.source_id,
                    "reason": f"unmapped_pinyin_herb:{herb_pinyin}",
                    "raw": {"formula": formula_name, "herb": herb_pinyin},
                }
                continue
            yield relation_envelope(
                ComposedOf(
                    start=NodeRef(label=EntityType.FORMULA, name=formula_name),
                    end=NodeRef(label=EntityType.HERB, name=herb_zh),
                    provenance=self._prov(method=ProvenanceMethod.DB_IMPORT, confidence=0.95),
                )
            )
