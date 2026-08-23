"""C3 解析归一管线：每源一个 parser → 统一中间 JSONL（对齐 A8 本体模型）。"""

from tcm_kg.pipeline.parsers.batman import BatmanParser
from tcm_kg.pipeline.parsers.curated import CuratedParser
from tcm_kg.pipeline.parsers.nmm import NmmParser
from tcm_kg.pipeline.parsers.openkg import OpenKGParser
from tcm_kg.pipeline.parsers.symmap import SymMapParser

__all__ = [
    "BatmanParser",
    "CuratedParser",
    "NmmParser",
    "OpenKGParser",
    "SymMapParser",
]
