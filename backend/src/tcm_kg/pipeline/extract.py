"""C4 LLM 结构化抽取：legacy txt（中药/方剂百科）→ 本体 envelope。

流程（MASTER_PLAN C4.1-C4.7）：
- C4.1 prompt：system 注入抽取模型 JSON Schema（Pydantic 反射）+ 领域规则；
- C4.2 Extractor：StructuredLLM（原生 structured output）→ HerbExtract/FormulaExtract；
- C4.3 并发：asyncio + Semaphore（settings.pipeline.llm_concurrency，默认 5）；
- C4.4 断点续跑：checkpoint 记录入参 sha256，重跑跳过已处理文件；
- C4.5 失败处理：重试 2 次 → failures.jsonl；
- C4.6 输出 data/extracted/legacy_{herb,formula}.jsonl（envelope + provenance llm_extract 0.7）；
- C4.7 统计报告：成功率/字段覆盖率/耗时/token。

转换语义：
- HerbExtract → Herb + Effect×n + HAS_EFFECT×n；
- FormulaExtract → Formula + Herb(仅 NodeRef 引用) + COMPOSED_OF（raw_dose 保留原文，
  剂量折算属 C9 加载前的 D2 换算表职责）+ Pattern×n + TREATS_PATTERN×n
  + DiseaseTCM×n + TREATS_DISEASE×n；
- 转换期的本体校验失败（如枚举越界）→ quarantine 行，不计 LLM 失败。
"""

import asyncio
import hashlib
import json
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, Field

from tcm_kg.core.logging import get_logger
from tcm_kg.ontology import (
    ComposedOf,
    DiseaseTCM,
    Effect,
    EntityType,
    Flavor,
    Formula,
    FormulaRole,
    HasEffect,
    Herb,
    Meridian,
    Nature,
    NodeRef,
    Pattern,
    Provenance,
    ProvenanceMethod,
    Toxicity,
    TreatsDisease,
    TreatsPattern,
)
from tcm_kg.pipeline.parsers.base import (
    Envelope,
    entity_envelope,
    relation_envelope,
)

logger = get_logger(__name__)

HERB_SOURCE_ID = "src-legacy-txt"
CONFIDENCE_LLM = 0.7
RETRIES = 2  # 首次 + 2 次重试（C4.5）
MAX_TEXT_CHARS = 6000  # legacy txt 截断上限（百科文本头部信息最密）


# ---------- 抽取模型（LLM 输出目标，C4.1 schema 注入源） ----------


class ComponentExtract(BaseModel):
    """方剂组成中的单味药。"""

    herb: str = Field(description="中药规范名")
    dose_text: str | None = Field(default=None, description="剂量原文，如 三两 / 9g；缺失留空")
    role: FormulaRole | None = Field(default=None, description="君/臣/佐/使；未明示留空")


class HerbExtract(BaseModel):
    """中药百科文本结构化抽取目标。"""

    name: str = Field(description="中药规范名（词条标题）")
    aliases: list[str] = Field(default_factory=list, description="别名/异名")
    nature: Nature | None = Field(default=None, description="药性；未明示留空")
    flavors: list[Flavor] = Field(default_factory=list, description="药味列表")
    meridians: list[Meridian] = Field(default_factory=list, description="归经列表")
    toxicity: str | None = Field(
        default=None, description='毒性："无毒/小毒/有毒/大毒"；未明示留空'
    )
    dose_range: str | None = Field(default=None, description="常用剂量区间原文")
    efficacy_terms: list[str] = Field(
        default_factory=list, description="功效术语列表（短词，如 补气固表）"
    )


class FormulaExtract(BaseModel):
    """方剂百科文本结构化抽取目标。"""

    name: str = Field(description="方剂规范名（词条标题）")
    source_book: str | None = Field(default=None, description="出处典籍名")
    efficacy: str | None = Field(default=None, description="功用摘要")
    usage: str | None = Field(default=None, description="用法原文")
    components: list[ComponentExtract] = Field(default_factory=list, description="组成药物")
    treats_patterns: list[str] = Field(default_factory=list, description="主治证候名列表")
    treats_diseases: list[str] = Field(default_factory=list, description="主治中医疾病名列表")


_EXTRACT_CLASSES: dict[str, type[BaseModel]] = {
    "herb": HerbExtract,
    "formula": FormulaExtract,
}

SYSTEM_PROMPT = (
    "你是中医药知识图谱的数据抽取引擎。从用户提供的百科文本中抽取结构化知识，"
    "严格遵循输出 JSON Schema。\n\n规则：\n"
    "1. 只抽取文本明确陈述的内容；未提及的字段留空（null/空列表），禁止臆造。\n"
    "2. 术语用简体中文规范词；功效术语拆分为短词列表"
    '（如“补气固表、利尿托毒”→["补气固表","利尿托毒"]）。\n'
    "3. 毒性只允许：无毒/小毒/有毒/大毒；药性药味归经严格按枚举取值。\n"
    "4. 剂量保留原文写法（含古典单位），不做换算。\n"
    "5. 组成药物只录文本明确列出的药味及其剂量/君臣佐使角色。"
)


def build_user_prompt(title: str, text: str) -> str:
    """用户消息：词条标题 + 截断正文。"""
    body = text[:MAX_TEXT_CHARS]
    return f"【词条标题】{title}\n\n【正文】\n{body}"


# ---------- 抽取结果 → 本体 envelope ----------


def _prov() -> Provenance:
    return Provenance(
        source_id=HERB_SOURCE_ID, confidence=CONFIDENCE_LLM, method=ProvenanceMethod.LLM_EXTRACT
    )


def herb_to_envelopes(extract: HerbExtract) -> Iterator[Envelope]:
    """HerbExtract → Herb + Effect×n + HAS_EFFECT×n。"""
    yield entity_envelope(
        Herb(
            name=extract.name,
            aliases=extract.aliases,
            nature=extract.nature,
            flavors=extract.flavors,
            meridians=extract.meridians,
            toxicity=_normalize_toxicity(extract.toxicity),
            dose_range=extract.dose_range,
            standard_ref=None,
            provenance=_prov(),
        )
    )
    herb_ref = NodeRef(label=EntityType.HERB, name=extract.name)
    for term in extract.efficacy_terms:
        if not term.strip():
            continue
        yield entity_envelope(Effect(name=term.strip(), provenance=_prov()))
        yield relation_envelope(
            HasEffect(
                start=herb_ref,
                end=NodeRef(label=EntityType.EFFECT, name=term.strip()),
                provenance=_prov(),
            )
        )


def _normalize_toxicity(raw: str | None) -> Toxicity | None:
    """LLM 输出的毒性文本 → Toxicity 枚举（宽松归一，非法值 None）。"""
    if not raw:
        return None
    mapping = {
        "无毒": Toxicity.NONE,
        "小毒": Toxicity.SLIGHT,
        "有毒": Toxicity.TOXIC,
        "大毒": Toxicity.HIGHLY_TOXIC,
    }
    return mapping.get(raw.strip())


def formula_to_envelopes(extract: FormulaExtract) -> Iterator[Envelope]:
    """FormulaExtract → Formula + 组成/主治边（引用节点不重复建实体）。"""
    yield entity_envelope(
        Formula(
            name=extract.name,
            source_book=extract.source_book,
            efficacy=extract.efficacy,
            usage=extract.usage,
            provenance=_prov(),
        )
    )
    formula_ref = NodeRef(label=EntityType.FORMULA, name=extract.name)
    for comp in extract.components:
        herb_name = comp.herb.strip()
        if not herb_name:
            continue
        yield entity_envelope(Herb(name=herb_name, provenance=_prov()))
        yield relation_envelope(
            ComposedOf(
                start=formula_ref,
                end=NodeRef(label=EntityType.HERB, name=herb_name),
                raw_dose=comp.dose_text,
                role=comp.role,
                provenance=_prov(),
            )
        )
    for pattern_name in extract.treats_patterns:
        if not pattern_name.strip():
            continue
        yield entity_envelope(Pattern(name=pattern_name.strip(), provenance=_prov()))
        yield relation_envelope(
            TreatsPattern(
                start=formula_ref,
                end=NodeRef(label=EntityType.PATTERN, name=pattern_name.strip()),
                provenance=_prov(),
            )
        )
    for disease_name in extract.treats_diseases:
        if not disease_name.strip():
            continue
        yield entity_envelope(DiseaseTCM(name=disease_name.strip(), provenance=_prov()))
        yield relation_envelope(
            TreatsDisease(
                start=formula_ref,
                end=NodeRef(label=EntityType.DISEASE_TCM, name=disease_name.strip()),
                provenance=_prov(),
            )
        )


_CONVERTERS: dict[str, Callable[[BaseModel], Iterator[Envelope]]] = {
    "herb": herb_to_envelopes,  # type: ignore[dict-item]
    "formula": formula_to_envelopes,  # type: ignore[dict-item]
}


# ---------- 编排（C4.3-C4.7） ----------


@dataclass
class ExtractJob:
    """一个待抽取词条。"""

    kind: str  # herb | formula
    title: str
    text: str

    def content_hash(self) -> str:
        payload = f"{self.kind}\x00{self.title}\x00{self.text}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass
class ExtractStats:
    """C4.7 统计报告。"""

    total: int = 0
    succeeded: int = 0
    failed: int = 0
    skipped: int = 0
    quarantined: int = 0
    envelopes: dict[str, int] = field(default_factory=dict)
    field_coverage: dict[str, float] = field(default_factory=dict)
    tokens: int | None = None
    elapsed_seconds: float = 0.0

    @property
    def success_rate(self) -> float:
        attempted = self.succeeded + self.failed
        return self.succeeded / attempted if attempted else 1.0


class Checkpoint:
    """C4.4 断点续跑：已完成的 content_hash 集合（JSON 持久化）。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.done: set[str] = set()
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            self.done = set(data.get("done", []))

    def mark(self, content_hash: str) -> None:
        self.done.add(content_hash)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"done": sorted(self.done)}, ensure_ascii=False), encoding="utf-8"
        )


async def _extract_with_retry(
    llm: object,
    job: ExtractJob,
    *,
    retries: int = RETRIES,
) -> tuple[BaseModel, int | None]:
    """单任务：重试链（首次 + retries 次），全败抛最后一次异常。"""
    model_cls = _EXTRACT_CLASSES[job.kind]
    system = (
        SYSTEM_PROMPT
        + f"\n\n输出 JSON Schema：\n{json.dumps(model_cls.model_json_schema(), ensure_ascii=False)}"
    )
    user = build_user_prompt(job.title, job.text)
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            result = await llm.extract(model_cls, system, user)  # type: ignore[attr-defined]
            return result.data, result.tokens
        except Exception as exc:  # noqa: BLE001 网关错误形态多样
            last_exc = exc
            logger.warning("extract_retry", title=job.title, attempt=attempt, error=str(exc)[:200])
            if attempt < retries:
                await asyncio.sleep(2**attempt)
    raise last_exc if last_exc else RuntimeError("unreachable")


async def run_extraction(
    jobs: list[ExtractJob],
    llm: object,
    out_dir: Path,
    *,
    concurrency: int = 5,
    checkpoint: Checkpoint | None = None,
    on_quarantine: Callable[[str, str, dict[str, str]], None] | None = None,
) -> ExtractStats:
    """批量抽取主流程（并发 + 断点 + 隔离 + 统计）。"""
    stats = ExtractStats(total=len(jobs))
    out_dir.mkdir(parents=True, exist_ok=True)
    output_files = {
        kind: (out_dir / f"legacy_{kind}.jsonl").open("w", encoding="utf-8")
        for kind in _EXTRACT_CLASSES
    }
    semaphore = asyncio.Semaphore(concurrency)
    tokens_total = 0
    field_values: dict[str, list[bool]] = {}
    started = time.monotonic()

    async def one(job: ExtractJob) -> None:
        nonlocal tokens_total
        async with semaphore:
            content_hash = job.content_hash()
            if checkpoint is not None and content_hash in checkpoint.done:
                stats.skipped += 1
                return
            try:
                data, tokens = await _extract_with_retry(llm, job)
            except Exception as exc:  # noqa: BLE001
                stats.failed += 1
                failures_path = out_dir / "failures.jsonl"
                with failures_path.open("a", encoding="utf-8") as fh:
                    fh.write(
                        json.dumps(
                            {"title": job.title, "kind": job.kind, "error": str(exc)[:500]},
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
                return
            if tokens:
                tokens_total += tokens
            try:
                envelopes = list(_CONVERTERS[job.kind](data))
            except Exception as exc:  # noqa: BLE001 本体校验失败 → 隔离
                stats.quarantined += 1
                if on_quarantine is not None:
                    on_quarantine(HERB_SOURCE_ID, str(exc), {"title": job.title, "kind": job.kind})
                return
            for envelope in envelopes:
                output_files[job.kind].write(json.dumps(envelope, ensure_ascii=False) + "\n")
                key = envelope.get("label") or envelope.get("type") or "?"
                stats.envelopes[key] = stats.envelopes.get(key, 0) + 1
            stats.succeeded += 1
            if checkpoint is not None:
                checkpoint.mark(content_hash)
            for field_name, value in data.model_dump().items():
                present = bool(value) or value is False
                field_values.setdefault(field_name, []).append(present)

    await asyncio.gather(*(one(job) for job in jobs))
    for fh in output_files.values():
        fh.close()
    stats.tokens = tokens_total or None
    stats.elapsed_seconds = round(time.monotonic() - started, 2)
    stats.field_coverage = {
        name: round(sum(flags) / len(flags), 4) for name, flags in field_values.items() if flags
    }
    return stats


def format_extract_report(stats: ExtractStats) -> str:
    """C4.7 人类可读报告。"""
    envelopes = ", ".join(f"{k} {v}" for k, v in sorted(stats.envelopes.items()))
    coverage = ", ".join(f"{k} {v:.0%}" for k, v in sorted(stats.field_coverage.items()))
    tokens = stats.tokens if stats.tokens is not None else "n/a"
    return (
        f"抽取统计：总 {stats.total}｜成功 {stats.succeeded}（{stats.success_rate:.1%}）"
        f"｜失败 {stats.failed}｜跳过(断点) {stats.skipped}｜隔离 {stats.quarantined}\n"
        f"envelope：{envelopes}\n字段覆盖率：{coverage}\n"
        f"token：{tokens}｜耗时 {stats.elapsed_seconds}s"
    )


def discover_legacy_jobs(raw_dir: Path, kind: str) -> list[ExtractJob]:
    """legacy 目录 → ExtractJob 列表（zhongyao→herb / fangji→formula）。"""
    subdir = {"herb": "legacy/zhongyao", "formula": "legacy/fangji"}[kind]
    base = raw_dir / subdir
    if not base.is_dir():
        return []
    jobs: list[ExtractJob] = []
    for txt in sorted(base.glob("*.txt")):
        title = txt.stem
        text = txt.read_text(encoding="utf-8", errors="ignore")
        if text.strip():
            jobs.append(ExtractJob(kind=kind, title=title, text=text))
    return jobs


async def extract_cli(
    raw_dir: Path,
    out_dir: Path,
    llm: object,
    *,
    kinds: list[str] | None = None,
    limit: int | None = None,
    concurrency: int = 5,
) -> ExtractStats:
    """CLI 入口：发现任务 + 断点 + 全流程。"""
    target_kinds = kinds or ["herb", "formula"]
    jobs: list[ExtractJob] = []
    for kind in target_kinds:
        jobs.extend(discover_legacy_jobs(raw_dir, kind))
    if limit is not None:
        jobs = jobs[:limit]
    checkpoint = Checkpoint(out_dir / "checkpoint.json")
    return await run_extraction(jobs, llm, out_dir, concurrency=concurrency, checkpoint=checkpoint)


__all__ = [
    "ComponentExtract",
    "ExtractJob",
    "ExtractStats",
    "FormulaExtract",
    "HERB_SOURCE_ID",
    "HerbExtract",
    "Checkpoint",
    "discover_legacy_jobs",
    "extract_cli",
    "format_extract_report",
    "formula_to_envelopes",
    "herb_to_envelopes",
    "run_extraction",
]
