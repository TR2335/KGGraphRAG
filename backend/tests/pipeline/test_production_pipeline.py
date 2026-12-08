"""商用许可隔离、全量版本化入库、断点续跑防覆盖与向量索引构建单测。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel

from tcm_kg.pipeline.extract import Checkpoint, ExtractJob, HerbExtract, run_extraction
from tcm_kg.pipeline.load import (
    apply_safety,
    audit_envelopes,
    build_full_dataset,
    l1_strict_names,
    load_alignment_map,
    load_full,
)
from tcm_kg.pipeline.reindex import build_entity_text_card, reindex_graph
from tcm_kg.pipeline.sources import ALL_SOURCES, filter_sources_by_profile, is_source_allowed


class _FakeResult(BaseModel):
    data: BaseModel
    tokens: int | None = 10


class _FakeLLM:
    def __init__(self, responses: dict[str, BaseModel]) -> None:
        self._responses = responses

    async def extract(self, model_cls: type[BaseModel], system: str, user: str) -> _FakeResult:
        title = user.split("】")[1].split("\n")[0]
        return _FakeResult(data=self._responses[title])


class _FakeEmbedder:
    dim = 4

    def encode(self, texts: list[str]) -> np.ndarray:
        return np.ones((len(texts), self.dim), dtype=np.float32) * 0.5


class _FakeGraphRepo:
    def __init__(self) -> None:
        self.loaded: list[dict[str, Any]] = []
        self.version: str | None = None
        self.profile: str | None = None
        self.upserted: dict[str, list[dict[str, Any]]] = {}

    def load_envelopes(
        self,
        envelopes: Any,
        batch_size: int = 500,
        *,
        dataset_version: str | None = None,
        profile: str = "research",
    ) -> dict[str, int]:
        self.loaded = list(envelopes)
        self.version = dataset_version
        self.profile = profile
        return {
            "entities": sum(1 for e in self.loaded if e["kind"] == "entity"),
            "relations": sum(1 for e in self.loaded if e["kind"] == "relation"),
        }

    def counts_by_label(self) -> dict[str, int]:
        return {"Herb": 2}

    def counts_by_rel(self) -> dict[str, int]:
        return {"COMPOSED_OF": 1}

    def fetch_indexable_entities(
        self, labels: tuple[str, ...] | None = None
    ) -> list[dict[str, Any]]:
        return [
            {
                "label": "Herb",
                "name": "黄芪",
                "aliases": ["北芪"],
                "nature": "微温",
                "flavors": ["甘"],
                "meridians": ["脾", "肺"],
                "effects": ["补气固表"],
            }
        ]

    def upsert_embeddings(
        self, label: str, items: list[dict[str, Any]], batch_size: int = 500
    ) -> int:
        self.upserted[label] = items
        return len(items)


def test_commercial_license_profile_excludes_nc_sources() -> None:
    comm = filter_sources_by_profile(ALL_SOURCES, "commercial")
    names = {s.name for s in comm}
    assert "batman" not in names
    assert "symmap" not in names
    assert {"nmm", "openkg", "gbt15657"}.issubset(names)
    assert is_source_allowed("src-batman", "commercial") is False
    assert is_source_allowed("src-nmm", "commercial") is True
    assert is_source_allowed("src-batman", "research") is True


def test_extract_checkpoint_resume_preserves_prior_jsonl(tmp_path: Path) -> None:
    """回归测试：断点续跑不得用 'w' 模式清空此前已落盘的抽取结果。"""
    llm = _FakeLLM(
        {
            "黄芪": HerbExtract(name="黄芪", efficacy_terms=["补气"]),
            "人参": HerbExtract(name="人参", efficacy_terms=["大补元气"]),
        }
    )
    cp = Checkpoint(tmp_path / "checkpoint.json")
    asyncio.run(
        run_extraction(
            [ExtractJob(kind="herb", title="黄芪", text="正文1")],
            llm,
            tmp_path,
            checkpoint=cp,
        )
    )
    asyncio.run(
        run_extraction(
            [
                ExtractJob(kind="herb", title="黄芪", text="正文1"),
                ExtractJob(kind="herb", title="人参", text="正文2"),
            ],
            llm,
            tmp_path,
            checkpoint=cp,
        )
    )
    rows = [
        json.loads(line)
        for line in (tmp_path / "legacy_herb.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    herb_names = {r["record"]["name"] for r in rows if r.get("label") == "Herb"}
    assert herb_names == {"黄芪", "人参"}


def test_l1_strict_names_generates_raw_prefix_from_real_curated_schema() -> None:
    strict = l1_strict_names(
        {
            "川乌": {
                "name": "川乌",
                "is_raw": "true",
                "processed_variants": "制川乌",
                "l1_excluded": "true",
            },
            "砒石": {
                "name": "砒石",
                "is_raw": "true",
                "processed_variants": "",
                "l1_excluded": "true",
            },
        }
    )
    assert "生川乌" in strict
    assert "川乌" not in strict
    assert "砒石" in strict


def test_full_dataset_alignment_commercial_filter_and_audit(tmp_path: Path) -> None:
    parsed = tmp_path / "parsed"
    aligned = tmp_path / "aligned"
    parsed.mkdir()
    aligned.mkdir()

    envelopes = [
        {
            "kind": "entity",
            "label": "Herb",
            "record": {
                "name": "北芪",
                "provenance": {"source_id": "src-nmm", "confidence": 0.95, "method": "db_import"},
            },
        },
        {
            "kind": "entity",
            "label": "Herb",
            "record": {
                "name": "黄芪",
                "provenance": {
                    "source_id": "src-openkg",
                    "confidence": 0.95,
                    "method": "db_import",
                },
            },
        },
        {
            "kind": "entity",
            "label": "Formula",
            "record": {
                "name": "某NC复方",
                "provenance": {"source_id": "src-batman", "confidence": 0.9, "method": "db_import"},
            },
        },
    ]
    (parsed / "all.jsonl").write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in envelopes) + "\n",
        encoding="utf-8",
    )
    (aligned / "merge_candidates.jsonl").write_text(
        json.dumps(
            {
                "label": "Herb",
                "a": "黄芪",
                "b": "北芪",
                "a_source": "src-openkg",
                "b_source": "src-nmm",
                "verdict": "same",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    amap = load_alignment_map(aligned)
    assert amap[("Herb", "北芪")] == "黄芪"

    built, counts = build_full_dataset(parsed, aligned_dir=aligned, profile="commercial")
    assert counts["skipped_non_commercial"] == 1
    names = {e["record"]["name"] for e in built if e["kind"] == "entity"}
    assert "某NC复方" not in names
    assert "黄芪" in names

    safe, _, _ = apply_safety(built)
    report = audit_envelopes(safe, profile="commercial")
    assert report.passed is True

    repo = _FakeGraphRepo()
    res = load_full(
        parsed,
        repo,  # type: ignore[arg-type]
        tmp_path / "exclusion.csv",
        aligned_dir=aligned,
        profile="commercial",
        dataset_version="2.0.0",
    )
    assert res["dataset_version"] == "2.0.0"
    assert repo.version == "2.0.0"
    assert repo.profile == "commercial"


def test_reindex_graph_builds_cards_and_upserts_vectors() -> None:
    repo = _FakeGraphRepo()
    card = build_entity_text_card(
        {"label": "Herb", "name": "黄芪", "aliases": ["北芪"], "effects": ["补气固表"]}
    )
    assert "黄芪" in card and "补气固表" in card

    stats = reindex_graph(repo, _FakeEmbedder(), labels=("Herb",))
    assert stats.total_indexed == 1
    assert stats.by_label == {"Herb": 1}
    assert len(repo.upserted["Herb"][0]["embedding"]) == 4
