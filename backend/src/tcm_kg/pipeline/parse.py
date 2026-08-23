"""C3 编排：运行 parser → data/parsed/<source>.jsonl + 隔离清单 + 统计。"""

import json
from dataclasses import dataclass, field
from pathlib import Path

from tcm_kg.core.logging import get_logger
from tcm_kg.pipeline.parsers.base import SourceParser
from tcm_kg.pipeline.parsers.batman import BatmanParser
from tcm_kg.pipeline.parsers.curated import CuratedParser
from tcm_kg.pipeline.parsers.gbt import Gbt15657Parser
from tcm_kg.pipeline.parsers.nmm import NmmParser
from tcm_kg.pipeline.parsers.openkg import OpenKGParser
from tcm_kg.pipeline.parsers.symmap import SymMapParser

logger = get_logger(__name__)

PARSERS: dict[str, type[SourceParser]] = {
    "symmap": SymMapParser,
    "nmm": NmmParser,
    "openkg": OpenKGParser,
    "curated": CuratedParser,
    "batman": BatmanParser,
    "gbt15657": Gbt15657Parser,
}


@dataclass
class ParseStats:
    """单源解析统计（C3.6 验收口径）。"""

    source: str
    entities: dict[str, int] = field(default_factory=dict)
    relations: dict[str, int] = field(default_factory=dict)
    quarantined: int = 0

    @property
    def total_valid(self) -> int:
        return sum(self.entities.values()) + sum(self.relations.values())

    @property
    def validation_rate(self) -> float:
        total = self.total_valid + self.quarantined
        return self.total_valid / total if total else 1.0


def run_parser(parser_cls: type[SourceParser], raw_dir: Path, out_dir: Path) -> ParseStats:
    """运行单个 parser：产出 <source_id>.jsonl 与 .quarantine.jsonl。"""
    parser = parser_cls()
    stats = ParseStats(source=parser.source_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    main_path = out_dir / f"{parser.source_id}.jsonl"
    quarantine_path = out_dir / f"{parser.source_id}.quarantine.jsonl"

    with (
        main_path.open("w", encoding="utf-8") as main_fh,
        quarantine_path.open("w", encoding="utf-8") as quarantine_fh,
    ):
        for envelope in parser.parse(raw_dir):
            if envelope["kind"] == "quarantine":
                stats.quarantined += 1
                quarantine_fh.write(json.dumps(envelope, ensure_ascii=False, default=str) + "\n")
                continue
            main_fh.write(json.dumps(envelope, ensure_ascii=False) + "\n")
            if envelope["kind"] == "entity":
                label = envelope["label"]
                stats.entities[label] = stats.entities.get(label, 0) + 1
            else:
                rel_type = envelope["type"]
                stats.relations[rel_type] = stats.relations.get(rel_type, 0) + 1
    logger.info(
        "parse_done",
        source=parser.source_id,
        entities=stats.entities,
        relations=stats.relations,
        quarantined=stats.quarantined,
        rate=f"{stats.validation_rate:.2%}",
    )
    return stats


def run_all(sources: list[str], raw_dir: Path, out_dir: Path) -> list[ParseStats]:
    """按 key 运行若干 parser（'all' = 全部）。"""
    keys = list(PARSERS) if "all" in sources else sources
    unknown = [k for k in keys if k not in PARSERS]
    if unknown:
        raise ValueError(f"未知数据源：{unknown}（可选：{list(PARSERS)}）")
    return [run_parser(PARSERS[key], raw_dir, out_dir) for key in keys]


def format_report(stats_list: list[ParseStats]) -> str:
    """人类可读统计报告（含 C3 验收的校验率）。"""
    lines: list[str] = []
    for stats in stats_list:
        entity_text = ", ".join(f"{label} {count}" for label, count in stats.entities.items())
        relation_text = ", ".join(f"{t} {c}" for t, c in stats.relations.items())
        lines.append(
            f"[{stats.source}] 实体: {{{entity_text}}} 关系: {{{relation_text}}} "
            f"隔离: {stats.quarantined} 校验率: {stats.validation_rate:.2%}"
        )
    return "\n".join(lines)


def parse_cli(sources: list[str], raw_dir: Path, out_dir: Path) -> list[ParseStats]:
    """CLI 入口：解析并返回统计（打印由 CLI 层负责）。"""
    return run_all(sources, raw_dir, out_dir)
