"""GB/T 15657-2021 PDF parser（C3.4）→ 病证分类树 + 疾病/证候/治法实体。

数据：中华中医药学会公开 PDF（204 页官方版，经 Internet Archive 快照获取）。
实测（scripts/probe_gbt.py 探测）：
- 疾病(A 码) 1369 = 官方数 ✓（第 10-62 页）
- 证候(B 码) 2060 = 官方数 ✓（第 63-141 页）
- 治法(C 码) 1168（附录 A，第 142-184 页）

PDF 文本形态（状态机解析）：
    A01.01.01          ← 码行（末尾带 . 为类目词）
        感冒            ← 名称行（首个为主名）
        伤风            ← 同码后续行为异名

产出：
- 类目词（码尾带 .）→ Category（name=主名, tree_path=码）——仅导航不建实体；
- A/B/C 术语 → DiseaseTCM / Pattern / TreatmentMethod（code=码, name=主名）；
- A/B 实体 → BELONGS_TO 最近类目祖先（Category）；
  治法（C）不建 BELONGS_TO：本体 §3.2 定义域为 Herb/Formula/Pattern/DiseaseTCM/Effect，
  TreatmentMethod 不在其列（零偏差原则，治法类目树仅作 Category 导航）；
- 限制：本体 DiseaseTCM/Pattern/TreatmentMethod 无 aliases 字段（设计如此），
  GB/T 同码异名暂不入库（MASTER_PLAN 记录；C6 对齐用名称+嵌入，不依赖之）。
"""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import pymupdf

from tcm_kg.ontology import (
    BelongsTo,
    Category,
    DiseaseTCM,
    EntityType,
    NodeRef,
    Pattern,
    ProvenanceMethod,
    SourceType,
    TreatmentMethod,
)
from tcm_kg.pipeline.parsers.base import (
    Envelope,
    SourceParser,
    entity_envelope,
    relation_envelope,
)

_CODE_RE = re.compile(r"^([ABC])(\d{2}(?:\.\d{2})*)\.?$")
# 码行（行首码 + 可选同行主名）："B03.01.01.02.02.04 气滞痰凝证"
_CODE_LINE_RE = re.compile(r"^([ABC]\d{2}(?:\.\d{2})*\.?)\s*(.*)$")
# 逐页重复的表头/页眉行（不作为名称行）
_NOISE_LINES = {
    "GB/T 15657—2021",
    "术语类目代码",
    "中医疾病名术语与分类",
    "中医证候名术语与分类",
    "中医治法名术语与分类",
}


def _entity_class(prefix: str) -> type[Any]:
    return {"A": DiseaseTCM, "B": Pattern, "C": TreatmentMethod}[prefix]


class Gbt15657Parser(SourceParser):
    """GB/T 15657-2021《中医病证分类与代码》（病证分类主骨架）。"""

    source_id = "src-gbt15657"
    source_name = "GB/T 15657-2021 中医病证分类与代码"
    source_type = SourceType.NATIONAL_STANDARD
    citation = (
        "GB/T 15657-2021《中医病证分类与代码》，"
        "国家市场监督管理总局、国家标准化管理委员会 2021 发布"
    )
    license_note = "国家标准（公开版 PDF，中华中医药学会官网/存档）"

    SUBDIR: ClassVar[str] = "gbt15657"
    FILE: ClassVar[str] = "gbt15657-2021.pdf"

    def parse(self, raw_dir: Any) -> Iterator[Envelope]:
        yield entity_envelope(self.source_entity())
        path = Path(raw_dir) / self.SUBDIR / self.FILE
        if not path.exists():
            return
        # (码, 主名, is_category) 按文档顺序
        entries = self._extract_entries(path)
        yield from self._emit(entries)

    # ---------- PDF 文本 → 条目 ----------

    def _extract_entries(self, path: Path) -> list[tuple[str, str, bool]]:
        """PDF → (码, 主名, is_category) 列表。

        使用 get_text(sort=True) 的阅读序输出（实测三表区均规整）：
        - 码行以码开头，主名跟在同一行（"B03.01.01.02.02.04 气滞痰凝证"）；
        - 后续缩进行为同码异名（视觉上位于主名行下方）；
        - 跨页孤名（上页码的主名/异名）自然归给延续的 current_code。
        """
        doc = pymupdf.open(path)  # type: ignore[no-untyped-call]
        entries: list[tuple[str, str, bool]] = []
        current_code: str | None = None
        names: list[str] = []
        for page in doc:  # type: ignore[attr-defined]
            for raw_line in page.get_text("text", sort=True).splitlines():
                line = raw_line.strip()
                if not line or line in _NOISE_LINES or line.isdigit():
                    continue
                matched = _CODE_LINE_RE.match(line)
                if matched:
                    if current_code is not None:
                        entries.append(self._entry(current_code, names))
                    current_code = matched.group(1)
                    rest = matched.group(2).strip()
                    names = [rest] if rest else []
                elif current_code is not None:
                    names.append(line)
        if current_code is not None:
            entries.append(self._entry(current_code, names))
        doc.close()  # type: ignore[no-untyped-call]
        # 去重（跨表重复表头理论不产生重复码，防御性保留）
        seen: set[str] = set()
        result = []
        for code, name, is_cat in entries:
            if code not in seen and name:
                seen.add(code)
                result.append((code, name, is_cat))
        return result

    @staticmethod
    def _entry(code: str, names: list[str]) -> tuple[str, str, bool]:
        is_category = code.endswith(".")
        primary = names[0] if names else ""
        return code, primary, is_category

    # ---------- 条目 → envelope ----------

    _LABEL_BY_PREFIX: ClassVar[dict[str, EntityType]] = {
        "A": EntityType.DISEASE_TCM,
        "B": EntityType.PATTERN,
        "C": EntityType.TREATMENT_METHOD,
    }

    def _emit(self, entries: list[tuple[str, str, bool]]) -> Iterator[Envelope]:
        prov = self._prov(method=ProvenanceMethod.CURATED, confidence=1.0)
        # 类目码 → Category 名（供 BELONGS_TO 溯父）
        category_names: dict[str, str] = {}
        for code, name, is_cat in entries:
            if is_cat:
                yield entity_envelope(
                    Category(
                        name=name,
                        tree_path=code,
                        level=code.count("."),
                        provenance=prov,
                    )
                )
                category_names[code] = name
        for code, name, is_cat in entries:
            if is_cat or not name:
                continue
            prefix = code[0]
            entity_cls = _entity_class(prefix)
            yield entity_envelope(entity_cls(name=name, code=code, provenance=prov))
            # 治法（C）不在 BELONGS_TO 定义域（§3.2），仅 A/B 挂分类
            if prefix == "C":
                continue
            parent = self._parent_category(code, category_names)
            if parent is not None:
                yield relation_envelope(
                    BelongsTo(
                        start=NodeRef(label=self._LABEL_BY_PREFIX[prefix], name=name),
                        end=NodeRef(label=EntityType.CATEGORY, name=parent),
                        provenance=prov,
                    )
                )

    @staticmethod
    def _parent_category(code: str, category_names: dict[str, str]) -> str | None:
        """最近类目祖先：逐段去尾（A01.01.01 → A01.01. → A01.）。"""
        parts = code.rstrip(".").split(".")
        while len(parts) > 1:
            parts.pop()
            parent_code = ".".join(parts) + "."
            if parent_code in category_names:
                return category_names[parent_code]
        return None
