"""Phase 2B/3 单测：SQLiteGraphStore、HybridReranker、中西药相互作用、原文检索与照片 OCR 核验。"""

from __future__ import annotations

import base64
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from tcm_kg.agent.graph import RuleBasedAgent
from tcm_kg.agent.tools import AgentTools
from tcm_kg.agent.vision import (
    PrescriptionOCRResult,
    parse_ocr_json,
    validate_image_payload,
)
from tcm_kg.api.app import create_app
from tcm_kg.api.contracts import Evidence
from tcm_kg.eval.runner import InMemoryClinicalRepo
from tcm_kg.graphdb.sqlite_store import SQLiteGraphStore
from tcm_kg.mcp_server import MCPServer
from tcm_kg.pipeline.parse import run_parser
from tcm_kg.pipeline.parsers.curated import CuratedParser
from tcm_kg.pipeline.reindex import reindex_graph
from tcm_kg.retrieval.reranker import HybridReranker


class _FakeEmbedder:
    dim = 4

    def encode(self, texts: list[str]) -> np.ndarray:
        vecs = []
        for t in texts:
            if "黄芪" in t or "补气" in t:
                vecs.append([1.0, 0.0, 0.0, 0.0])
            else:
                vecs.append([0.0, 1.0, 0.0, 0.0])
        return np.asarray(vecs, dtype=np.float32)


class _FakeVisionExtractor:
    def __init__(self, result: PrescriptionOCRResult) -> None:
        self._result = result

    async def extract(self, image_base64: str, mime_type: str) -> PrescriptionOCRResult:
        validate_image_payload(image_base64, mime_type)
        return self._result


def _valid_png_b64() -> str:
    # 合法 PNG 魔数头 + 最小占位字节
    raw = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    return base64.b64encode(raw).decode("ascii")


def test_sqlite_graph_store_end_to_end_with_vectors_and_agent_tools(tmp_path: Path) -> None:
    """零 Neo4j 许可的 SQLiteGraphStore 全流程：入库→版本→索引→混合检索→辨证→中西药核验。"""
    store = SQLiteGraphStore(str(tmp_path / "kg.db"))
    envelopes = [
        {
            "kind": "entity",
            "label": "Herb",
            "record": {
                "name": "黄芪",
                "aliases": ["北芪"],
                "nature": "微温",
                "toxicity": "无毒",
                "dose_range": "9-30g",
                "provenance": {"source_id": "src-nmm", "confidence": 0.95, "method": "db_import"},
            },
        },
        {
            "kind": "entity",
            "label": "Herb",
            "record": {
                "name": "丹参",
                "nature": "微寒",
                "toxicity": "无毒",
                "provenance": {"source_id": "src-nmm", "confidence": 0.95, "method": "db_import"},
            },
        },
        {
            "kind": "entity",
            "label": "DrugWM",
            "record": {
                "name": "华法林",
                "en_name": "Warfarin",
                "aliases": ["苄丙酮香豆素"],
                "provenance": {
                    "source_id": "src-curator-v0",
                    "confidence": 1.0,
                    "method": "curated",
                },
            },
        },
        {
            "kind": "entity",
            "label": "Effect",
            "record": {
                "name": "补气固表",
                "provenance": {"source_id": "src-nmm", "confidence": 0.95, "method": "db_import"},
            },
        },
        {
            "kind": "entity",
            "label": "Passage",
            "record": {
                "name": "passage:chp:huangqi",
                "source_title": "药典规范整理",
                "locator": "黄芪条目",
                "text": "黄芪味甘微温，补气固表，利尿托毒。",
                "provenance": {
                    "source_id": "src-curator-v0",
                    "confidence": 1.0,
                    "method": "curated",
                },
            },
        },
        {
            "kind": "relation",
            "type": "HAS_EFFECT",
            "record": {
                "start": {"label": "Herb", "name": "黄芪"},
                "end": {"label": "Effect", "name": "补气固表"},
                "provenance": {"source_id": "src-nmm", "confidence": 0.95, "method": "db_import"},
            },
        },
        {
            "kind": "relation",
            "type": "INTERACTS_WITH",
            "record": {
                "start": {"label": "Herb", "name": "丹参"},
                "end": {"label": "DrugWM", "name": "华法林"},
                "severity": "major",
                "mechanism": "抑制 CYP2C9 代谢并增强抗凝作用",
                "clinical_action": "避免联用或密切监测 INR",
                "provenance": {
                    "source_id": "src-curator-v0",
                    "confidence": 1.0,
                    "method": "curated",
                },
            },
        },
    ]

    with store:
        loaded = store.load_envelopes(envelopes, dataset_version="1.0.0", profile="commercial")
        assert loaded == {"entities": 5, "relations": 2}
        assert store.active_dataset_version() == "1.0.0"

        idx_stats = reindex_graph(store, _FakeEmbedder(), labels=("Herb", "Passage"))
        assert idx_stats.total_indexed == 3

        tools = AgentTools(store, embedder=_FakeEmbedder(), allow_raw_cypher=False)
        herb = tools.get_herb("北芪")
        assert herb is not None and herb["name"] == "黄芪"
        assert "补气固表" in herb["effects"]

        evs = tools.search_evidence("黄芪 补气", limit=5)
        assert evs and evs[0].entity_name in ("黄芪", "药典规范整理")

        inters = tools.check_herb_drug_interactions(["丹参"], ["Warfarin"])
        assert inters and inters[0]["severity"] == "major"


def test_hybrid_reranker_promotes_exact_and_authoritative_hit() -> None:
    reranker = HybridReranker()
    cands = [
        Evidence(
            evidence_id="e1",
            entity_name="无关药",
            text="某普通条目",
            source_id="src-batman",
            score=0.9,
        ),
        Evidence(
            evidence_id="e2",
            entity_name="丹参",
            text="丹参与华法林联用升高 INR 与出血风险",
            source_id="src-curator-v0",
            score=0.85,
        ),
    ]
    ranked = reranker.rerank("丹参 华法林 出血", cands, top_k=2)
    assert ranked[0].evidence_id == "e2"


def test_curated_parser_parses_drug_interactions_and_passages(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    curated = tmp_path / "curated"
    raw_dir.mkdir()
    curated.mkdir()
    curated_src = Path(__file__).resolve().parents[2] / "data" / "curated"
    for name in ("herb_drug_interactions.csv", "classic_passages.jsonl"):
        (curated / name).write_text(
            (curated_src / name).read_text(encoding="utf-8-sig"), encoding="utf-8-sig"
        )
    stats = run_parser(CuratedParser, raw_dir, tmp_path / "parsed")
    assert stats.quarantined == 0
    assert stats.entities["DrugWM"] >= 8
    assert stats.entities["Passage"] >= 5
    assert stats.relations["INTERACTS_WITH"] >= 18
    assert stats.relations["SUPPORTED_BY"] >= 5


def test_vision_validation_and_prescription_image_audit_endpoint() -> None:
    # 拒绝伪造图片与非法 MIME
    with pytest.raises(ValueError, match="不支持的图片格式"):
        validate_image_payload(_valid_png_b64(), "application/pdf")
    with pytest.raises(ValueError, match="魔数不匹配"):
        validate_image_payload(base64.b64encode(b"not-a-png").decode(), "image/png")

    parsed = parse_ocr_json('```json\n{"herbs":["丹参","附子"],"western_drugs":["华法林"]}\n```')
    assert parsed.herbs == ["丹参", "附子"]

    tools = AgentTools(InMemoryClinicalRepo(), allow_raw_cypher=False)
    vision = _FakeVisionExtractor(
        PrescriptionOCRResult(
            herbs=["丹参", "附子"],
            western_drugs=["胺碘酮"],
            patient_pregnant=False,
            raw_text="丹参 附子 并服胺碘酮",
            confidence=0.94,
        )
    )
    client = TestClient(create_app(tools, RuleBasedAgent(tools), vision_extractor=vision))
    resp = client.post(
        "/api/v1/audit/prescription-image",
        json={
            "image_base64": _valid_png_b64(),
            "mime_type": "image/png",
            "extra_western_drugs": ["华法林"],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ocr"]["herbs"] == ["丹参", "附子"]
    # 附子 + 胺碘酮 绝对禁忌 → blocked；同时检出 丹参 + 华法林 major
    assert body["audit"]["safety"]["level"] == "blocked"
    pairs = {(i["herb"], i["drug_wm"]) for i in body["audit"]["drug_interactions"]}
    assert ("附子", "胺碘酮") in pairs
    assert ("丹参", "华法林") in pairs


def test_mcp_exposes_herb_drug_interactions() -> None:
    tools = AgentTools(InMemoryClinicalRepo(), allow_raw_cypher=False)
    server = MCPServer(tools)
    res = server.handle_request(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {
                "name": "check_herb_drug_interactions",
                "arguments": {"herbs": ["丹参", "甘草"], "western_drugs": ["华法林", "地高辛"]},
            },
        }
    )
    assert res is not None
    text = res["result"]["content"][0]["text"]
    assert "华法林" in text and "地高辛" in text
