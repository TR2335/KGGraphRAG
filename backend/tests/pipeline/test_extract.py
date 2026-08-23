"""C4 LLM 抽取单测：FakeLLM 注入，验证转换/并发/断点/重试/统计（零网络）。"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from tcm_kg.ontology import ENTITY_MODELS, RELATION_MODELS, FormulaRole, Nature
from tcm_kg.pipeline.extract import (
    Checkpoint,
    ComponentExtract,
    ExtractJob,
    ExtractStats,
    FormulaExtract,
    HerbExtract,
    build_user_prompt,
    discover_legacy_jobs,
    extract_cli,
    format_extract_report,
    formula_to_envelopes,
    herb_to_envelopes,
    run_extraction,
)


class FakeResult(BaseModel):
    data: BaseModel
    tokens: int | None = None


class FakeLLM:
    """按标题返回预设结果；可注入异常序列模拟网关抖动。"""

    def __init__(
        self,
        responses: dict[str, Any],
        fail_first: dict[str, int] | None = None,
    ):
        self.responses: dict[str, Any] = responses
        self.fail_first = fail_first or {}
        self.calls: list[str] = []

    async def extract(self, model_cls: type[BaseModel], system: str, user: str) -> FakeResult:
        title = user.split("】")[1].split("\n")[0]
        self.calls.append(title)
        remaining = self.fail_first.get(title, 0)
        if remaining > 0:
            self.fail_first[title] = remaining - 1
            raise ConnectionError("gateway 503")
        if title not in self.responses:
            raise ValueError(f"no fixture for {title}")
        return FakeResult(data=self.responses[title], tokens=123)


def _herb_fixture() -> HerbExtract:
    return HerbExtract(
        name="黄芪",
        aliases=["北芪"],
        nature=Nature.SLIGHTLY_WARM,
        flavors=[],
        meridians=[],
        toxicity=None,
        dose_range="9-30g",
        efficacy_terms=["补气固表", "利尿托毒"],
    )


def test_herb_to_envelopes() -> None:
    """Herb 转换：1 Herb + 2 Effect + 2 HAS_EFFECT，provenance=llm_extract/0.7。"""
    envelopes = list(herb_to_envelopes(_herb_fixture()))
    labels = [e["label"] for e in envelopes if e["kind"] == "entity"]
    assert labels.count("Herb") == 1
    assert labels.count("Effect") == 2
    edges = [e for e in envelopes if e["kind"] == "relation"]
    assert {e["type"] for e in edges} == {"HAS_EFFECT"}
    herb = next(e for e in envelopes if e.get("label") == "Herb")["record"]
    assert herb["provenance"]["method"] == "llm_extract"
    assert herb["provenance"]["confidence"] == 0.7
    assert herb["provenance"]["source_id"] == "src-legacy-txt"
    assert herb["dose_range"] == "9-30g"
    # 全部 record 回验本体
    for e in envelopes:
        if e["kind"] == "entity":
            assert ENTITY_MODELS[e["label"]].model_validate(e["record"])
        else:
            assert RELATION_MODELS["HasEffect"].model_validate(e["record"])


def test_formula_to_envelopes() -> None:
    """Formula 转换：组成/主治证候/主治疾病 三类边 + raw_dose 保留原文。"""
    extract = FormulaExtract(
        name="四逆汤",
        source_book="伤寒论",
        efficacy="回阳救逆",
        usage="水煎服",
        components=[
            ComponentExtract(herb="附子", dose_text="生附子一枚", role=FormulaRole.MONARCH),
            ComponentExtract(herb="干姜", dose_text="一两五钱", role=FormulaRole.MINISTER),
            ComponentExtract(herb="炙甘草", dose_text=None, role=None),
        ],
        treats_patterns=["少阴病证"],
        treats_diseases=["寒厥"],
    )
    envelopes = list(formula_to_envelopes(extract))
    types = [e.get("type") for e in envelopes if e["kind"] == "relation"]
    assert types.count("COMPOSED_OF") == 3
    assert types.count("TREATS_PATTERN") == 1
    assert types.count("TREATS_DISEASE") == 1
    labels = [e.get("label") for e in envelopes if e["kind"] == "entity"]
    assert labels.count("Formula") == 1
    assert labels.count("Herb") == 3
    assert labels.count("Pattern") == 1
    composed = [e["record"] for e in envelopes if e.get("type") == "COMPOSED_OF"]
    assert composed[0]["raw_dose"] == "生附子一枚"
    assert composed[0]["role"] == "君"
    assert composed[0]["dose"] is None  # 折算属 C9 职责
    # 回验
    for e in envelopes:
        if e["kind"] == "entity":
            assert ENTITY_MODELS[e["label"]].model_validate(e["record"])
        else:
            cls_name = {
                "COMPOSED_OF": "ComposedOf",
                "TREATS_PATTERN": "TreatsPattern",
                "TREATS_DISEASE": "TreatsDisease",
            }[e["type"]]
            assert RELATION_MODELS[cls_name].model_validate(e["record"])


def test_run_extraction_concurrency_and_stats(tmp_path: Path) -> None:
    """并发批量抽取：成功/失败/token/字段覆盖率统计。"""
    responses = {
        "黄芪": _herb_fixture(),
        "人参": HerbExtract(name="人参", efficacy_terms=["大补元气"]),
    }
    llm = FakeLLM(responses, fail_first={"人参": 2})  # 人参前两次失败 → 重试成功
    jobs = [
        ExtractJob(kind="herb", title="黄芪", text="黄芪正文"),
        ExtractJob(kind="herb", title="人参", text="人参正文"),
        ExtractJob(kind="herb", title="断肠草", text="断肠草正文"),  # 无 fixture → 失败
    ]
    stats = asyncio.run(run_extraction(jobs, llm, tmp_path, concurrency=3))
    assert stats.total == 3
    assert stats.succeeded == 2
    assert stats.failed == 1
    assert stats.success_rate == pytest.approx(2 / 3)
    assert stats.tokens == 123 * 2
    # 输出文件含 envelope
    lines = (tmp_path / "legacy_herb.jsonl").read_text(encoding="utf-8").splitlines()
    assert any(json.loads(line).get("label") == "Herb" for line in lines)
    # 失败清单
    failures = (tmp_path / "failures.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(failures) == 1
    assert json.loads(failures[0])["title"] == "断肠草"
    # 人参经过 3 次调用（2 失败 + 1 成功）
    assert llm.calls.count("人参") == 3


def test_checkpoint_resume(tmp_path: Path) -> None:
    """C4.4 断点续跑：第二次运行跳过已完成的词条。"""
    llm = FakeLLM({"黄芪": _herb_fixture()})
    checkpoint = Checkpoint(tmp_path / "checkpoint.json")
    jobs = [ExtractJob(kind="herb", title="黄芪", text="正文")]
    first = asyncio.run(run_extraction(jobs, llm, tmp_path, checkpoint=checkpoint))
    second = asyncio.run(run_extraction(jobs, llm, tmp_path, checkpoint=checkpoint))
    assert first.succeeded == 1 and first.skipped == 0
    assert second.succeeded == 0 and second.skipped == 1
    assert llm.calls.count("黄芪") == 1  # 未重复调用


def test_retry_exhausted_fails(tmp_path: Path) -> None:
    """重试 2 次仍失败 → 计失败不中断其他任务。"""
    llm = FakeLLM({"黄芪": _herb_fixture()}, fail_first={"黄芪": 3})
    jobs = [
        ExtractJob(kind="herb", title="黄芪", text="正文"),
        ExtractJob(kind="herb", title="人参", text="正文"),
    ]
    llm.responses["人参"] = HerbExtract(name="人参")
    stats = asyncio.run(run_extraction(jobs, llm, tmp_path))
    assert stats.failed == 1
    assert stats.succeeded == 1
    assert llm.calls.count("黄芪") == 3  # 1 + 2 重试


def test_quarantine_on_invalid_entity(tmp_path: Path) -> None:
    """转换期本体校验失败 → 隔离计数（不产生输出行）。"""
    import tcm_kg.pipeline.extract as extract_mod

    original = extract_mod._CONVERTERS["herb"]

    def broken(_data: BaseModel) -> Any:
        raise ValueError("本体校验失败：name 长度不足")

    extract_mod._CONVERTERS["herb"] = broken
    try:
        llm = FakeLLM({"黄芪": _herb_fixture()})
        jobs = [ExtractJob(kind="herb", title="黄芪", text="正文")]
        stats = asyncio.run(run_extraction(jobs, llm, tmp_path))
    finally:
        extract_mod._CONVERTERS["herb"] = original
    assert stats.quarantined == 1
    assert stats.succeeded == 0


def test_discover_and_cli(tmp_path: Path) -> None:
    """legacy 目录发现 + extract_cli 端到端（FakeLLM）。"""
    raw = tmp_path / "raw"
    (raw / "legacy" / "zhongyao").mkdir(parents=True)
    (raw / "legacy" / "fangji").mkdir(parents=True)
    (raw / "legacy" / "zhongyao" / "黄芪.txt").write_text("黄芪正文", encoding="utf-8")
    (raw / "legacy" / "zhongyao" / "空.txt").write_text("   ", encoding="utf-8")  # 空文件跳过
    (raw / "legacy" / "fangji" / "四逆汤.txt").write_text("四逆汤正文", encoding="utf-8")

    jobs = discover_legacy_jobs(raw, "herb")
    assert [j.title for j in jobs] == ["黄芪"]
    assert discover_legacy_jobs(raw, "formula")[0].title == "四逆汤"

    llm = FakeLLM(
        {
            "黄芪": _herb_fixture(),
            "四逆汤": FormulaExtract(name="四逆汤", components=[ComponentExtract(herb="附子")]),
        }
    )
    out = tmp_path / "extracted"
    stats = asyncio.run(extract_cli(raw, out, llm, limit=2))
    assert stats.succeeded == 2
    assert (out / "legacy_herb.jsonl").exists()
    assert (out / "legacy_formula.jsonl").exists()
    assert (out / "checkpoint.json").exists()
    report = format_extract_report(stats)
    assert "成功 2" in report
    assert "字段覆盖率" in report


def test_prompt_and_models() -> None:
    """prompt 截断 + 抽取模型 schema 可导出（C4.1）。"""
    prompt = build_user_prompt("黄芪", "长文本" * 5000)
    assert "【词条标题】黄芪" in prompt
    assert len(prompt) < 7000
    schema = HerbExtract.model_json_schema()
    assert "efficacy_terms" in schema["properties"]
    assert FormulaExtract.model_json_schema()["properties"]["components"]


def test_extract_stats_defaults() -> None:
    stats = ExtractStats()
    assert stats.success_rate == 1.0
    assert stats.tokens is None
