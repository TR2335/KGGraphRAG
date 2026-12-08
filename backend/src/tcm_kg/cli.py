# ===================================================================
# 文件：cli.py
# 用途：命令行接口，提供 download/parse/extract/align/load/reindex/chat/serve/eval/mcp
# 所属层级：CLI 入口层（串联 Phase C 管线、Phase E/F 服务、Phase H 评测与 MCP 网关）
# ===================================================================

"""tcm CLI：数据管线、向量索引、安全评测、MCP 网关与在线服务统一入口。"""

from __future__ import annotations

from pathlib import Path
from typing import Literal, cast

import typer

from tcm_kg.core.logging import setup_logging
from tcm_kg.pipeline.download import DataProfile, download_all
from tcm_kg.pipeline.parse import PARSERS, format_report, parse_cli
from tcm_kg.pipeline.sources import ALL_SOURCES, filter_sources_by_profile

app = typer.Typer(
    name="tcm",
    help="本草通 2.0（tcm-kgs）：中医知识图谱数据管线、临床评测、MCP 网关与服务 CLI",
    no_args_is_help=True,
    add_completion=False,
)

# 项目根（backend/src/tcm_kg/cli.py -> tcm-kgs/）
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _validate_profile(profile: str) -> DataProfile:
    if profile not in ("commercial", "research"):
        typer.secho(
            f"无效 profile：{profile!r}（仅支持 commercial 或 research）", fg=typer.colors.RED
        )
        raise typer.Exit(code=1)
    return cast(Literal["commercial", "research"], profile)


@app.command()
def download(
    raw_dir: Path | None = typer.Option(  # noqa: B008
        None, "--raw-dir", help="数据落盘目录（默认 <repo>/data/raw）。"
    ),
    legacy_src: Path | None = typer.Option(  # noqa: B008
        None,
        "--legacy-src",
        help="旧项目已爬 txt 目录（仅 research profile 使用；commercial 自动跳过）。",
    ),
    profile: str = typer.Option(  # noqa: B008
        "research", "--profile", help="许可过滤档位：commercial（禁 CC BY-NC）或 research。"
    ),
    force: bool = typer.Option(False, "--force", help="忽略本地已有文件强制重下。"),  # noqa: B008
) -> None:
    """下载冷启动数据源（支持 commercial/research 许可隔离）→ data/raw/（C1）。"""
    setup_logging(dev=True)
    prof = _validate_profile(profile)
    selected_sources = filter_sources_by_profile(ALL_SOURCES, prof)
    target_raw = raw_dir or (_REPO_ROOT / "data" / "raw")
    legacy: Path | None = None
    if prof == "research":
        legacy_default = _REPO_ROOT.parent / "__001__clawler"
        if legacy_src is not None:
            legacy = legacy_src
        elif legacy_default.is_dir():
            legacy = legacy_default
        else:
            typer.secho(
                f"旧项目目录不存在，跳过 legacy 复制：{legacy_default}", fg=typer.colors.YELLOW
            )
    stats = download_all(
        selected_sources,
        target_raw,
        legacy_src=legacy,
        force=force,
    )
    typer.echo(
        f"完成（profile={prof}）：下载 {stats['downloaded']} 个文件，跳过 {stats['skipped']} 个，"
        f"legacy 复制 {stats['legacy_copied']} 个 → {target_raw}"
    )


@app.command()
def parse(
    source: str = typer.Option(  # noqa: B008
        "all", "--source", help=f"数据源（{'/'.join(PARSERS)}/all）。"
    ),
    raw_dir: Path | None = typer.Option(  # noqa: B008
        None, "--raw-dir", help="原始数据目录（默认 <repo>/data/raw）。"
    ),
    out_dir: Path | None = typer.Option(  # noqa: B008
        None, "--out-dir", help="输出目录（默认 <repo>/data/parsed）。"
    ),
) -> None:
    """解析归一：各源 → 统一中间 JSONL（C3）。"""
    setup_logging(dev=True)
    target_raw = raw_dir or (_REPO_ROOT / "data" / "raw")
    target_out = out_dir or (_REPO_ROOT / "data" / "parsed")
    try:
        stats = parse_cli([source], target_raw, target_out)
    except ValueError as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc
    typer.echo(format_report(stats))
    typer.echo(f"输出 → {target_out}")


@app.command()
def extract(
    source: str = typer.Option(  # noqa: B008
        "all", "--source", help="抽取对象（herb/formula/all，对应 legacy 中药/方剂 txt）。"
    ),
    limit: int | None = typer.Option(  # noqa: B008
        None, "--limit", help="仅处理前 N 个词条（冒烟测试用）。"
    ),
    raw_dir: Path | None = typer.Option(  # noqa: B008
        None, "--raw-dir", help="原始数据目录（默认 <repo>/data/raw）。"
    ),
    out_dir: Path | None = typer.Option(  # noqa: B008
        None, "--out-dir", help="输出目录（默认 <repo>/data/extracted）。"
    ),
) -> None:
    """LLM 结构化抽取（旧项目 txt + 药典文本，带断点续跑与 provenance）（C4）。"""
    import asyncio

    setup_logging(dev=True)
    from tcm_kg.core.settings import get_settings
    from tcm_kg.pipeline.extract import extract_cli, format_extract_report
    from tcm_kg.pipeline.llm import build_llm_from_settings

    kinds = ["herb", "formula"] if source == "all" else [source]
    target_raw = raw_dir or (_REPO_ROOT / "data" / "raw")
    target_out = out_dir or (_REPO_ROOT / "data" / "extracted")
    try:
        llm = build_llm_from_settings()
    except Exception as exc:  # noqa: BLE001
        typer.secho(f"LLM 配置不可用：{exc}", fg=typer.colors.RED)
        typer.secho(
            "请在 backend/.env 配置 TCM_LLM__BASE_URL / TCM_LLM__API_KEY / TCM_LLM__MODEL",
            fg=typer.colors.YELLOW,
        )
        raise typer.Exit(code=1) from exc
    stats = asyncio.run(
        extract_cli(
            target_raw,
            target_out,
            llm,
            kinds=kinds,
            limit=limit,
            concurrency=get_settings().pipeline.llm_concurrency,
        )
    )
    typer.echo(format_extract_report(stats))
    typer.echo(f"输出 → {target_out}")


@app.command()
def align(
    label: str = typer.Option(  # noqa: B008
        "all", "--label", help="对齐实体类型（Herb/Formula/Pattern/.../all）。"
    ),
    topk: int = typer.Option(10, "--topk", help="召回候选数（C6.2）。"),  # noqa: B008
    use_llm: bool = typer.Option(  # noqa: B008
        False, "--llm", help="LLM 精判（C7.1）；默认规则精判（无需 LLM 配置）。"
    ),
    parsed_dir: Path | None = typer.Option(  # noqa: B008
        None, "--parsed-dir", help="中间数据目录（默认 <repo>/data/parsed）。"
    ),
    out_dir: Path | None = typer.Option(  # noqa: B008
        None, "--out-dir", help="输出目录（默认 <repo>/data/aligned）。"
    ),
) -> None:
    """实体对齐：召回 + 精判 + 审核队列（C6-C8）。"""
    setup_logging(dev=True)
    from tcm_kg.pipeline.align import align_label_pool, build_pool, write_outputs
    from tcm_kg.pipeline.embedding import build_embedder_from_settings

    target_parsed = parsed_dir or (_REPO_ROOT / "data" / "parsed")
    target_out = out_dir or (_REPO_ROOT / "data" / "aligned")
    pool = build_pool(target_parsed)
    if label != "all":
        pool = {k: v for k, v in pool.items() if k == label}
    pool = {k: v for k, v in pool.items() if v}
    if not pool:
        typer.secho(
            f"未发现待对齐实体（label={label}，parsed 目录：{target_parsed}）",
            fg=typer.colors.YELLOW,
        )
        raise typer.Exit(code=1)
    typer.echo(f"候选池：{ {k: len(v) for k, v in pool.items()} }")

    embedder = build_embedder_from_settings()
    judge = None
    if use_llm:
        from tcm_kg.pipeline.align import LLMJudge
        from tcm_kg.pipeline.llm import build_llm_from_settings

        try:
            judge = LLMJudge(build_llm_from_settings())
        except Exception as exc:  # noqa: BLE001
            typer.secho(f"LLM 精判不可用（{exc}），降级规则精判", fg=typer.colors.YELLOW)

    all_decisions, all_review, all_merge = [], [], []
    for pool_label, entries in pool.items():
        typer.echo(f"[{pool_label}] 召回+精判 {len(entries)} 条目 …")
        decisions, review, merge = align_label_pool(entries, embedder, topk=topk, judge=judge)
        same_n = sum(1 for d in decisions if d.verdict == "same")
        related_n = sum(1 for d in decisions if d.verdict == "related")
        different_n = sum(1 for d in decisions if d.verdict == "different")
        typer.echo(
            f"[{pool_label}] 判定 {len(decisions)} 对：same {same_n} / related {related_n}"
            f" / different {different_n}；待审核 {len(review)}，自动合并候选 {len(merge)}"
        )
        all_decisions.extend(decisions)
        all_review.extend(review)
        all_merge.extend(merge)
    write_outputs(target_out, all_decisions, all_review, all_merge)
    typer.echo(
        f"合计：判定 {len(all_decisions)} 对｜待审核 {len(all_review)}"
        f"｜合并候选 {len(all_merge)} → {target_out}"
    )


@app.command()
def load(
    parsed_dir: Path | None = typer.Option(  # noqa: B008
        None, "--parsed-dir", help="中间数据目录（默认 <repo>/data/parsed）。"
    ),
    report: Path | None = typer.Option(  # noqa: B008
        None, "--report", help="L1 排除报告输出路径（默认 <repo>/data/exclusion_report.csv）。"
    ),
    full: bool = typer.Option(  # noqa: B008
        False, "--full", help="启用全量版本化入库（对齐映射 + D1/D2 质量门禁）；默认 100 条切片。"
    ),
    profile: str = typer.Option(  # noqa: B008
        "research", "--profile", help="全量模式下的许可档位：commercial 或 research。"
    ),
    dataset_version: str = typer.Option(  # noqa: B008
        "1.0.0", "--dataset-version", help="数据发布版本号（写入 DatasetRelease）。"
    ),
) -> None:
    """入库加载（支持 100 条切片或 --full 全量版本化 + 商用许可与安全门禁）（C9）。"""
    setup_logging(dev=True)
    prof = _validate_profile(profile)
    from neo4j.exceptions import ServiceUnavailable

    from tcm_kg.graphdb import build_store_from_settings
    from tcm_kg.pipeline.load import load_100, load_full

    target_parsed = parsed_dir or (_REPO_ROOT / "data" / "parsed")
    target_report = report or (_REPO_ROOT / "data" / "exclusion_report.csv")
    try:
        repo = build_store_from_settings()
    except ServiceUnavailable as exc:
        typer.secho(f"Neo4j 不可达：{exc}", fg=typer.colors.RED)
        typer.secho("请先启动：make up（或手动 docker compose up -d）", fg=typer.colors.YELLOW)
        raise typer.Exit(code=1) from exc
    constraints = (_REPO_ROOT / "scripts" / "init_constraints.cypher").read_text(encoding="utf-8")
    applied = repo.apply_constraints(constraints)
    typer.echo(f"约束/索引语句已应用：{applied}")
    with repo:
        if full:
            result = load_full(
                target_parsed,
                repo,
                target_report,
                extracted_dir=_REPO_ROOT / "data" / "extracted",
                aligned_dir=_REPO_ROOT / "data" / "aligned",
                profile=prof,
                dataset_version=dataset_version,
            )
            typer.echo(f"全量发布版本：{result['dataset_version']}（profile={result['profile']}）")
            typer.echo(f"构建统计：{result['build']}｜门禁审计：{result['audit']}")
        else:
            result = load_100(target_parsed, repo, target_report)
            typer.echo(f"切片规模：{result['slice']}")
    typer.echo(f"L1 排除方剂：{result['l1_excluded']}｜L2 caution：{result['l2_caution']}")
    typer.echo(f"图谱节点：{result['graph_labels']}")
    typer.echo(f"图谱关系：{result['graph_rels']}")
    typer.echo(f"排除报告 → {target_report}")


@app.command()
def reindex(
    labels: str = typer.Option(  # noqa: B008
        "all",
        "--labels",
        help="重建向量索引的实体标签（逗号分隔，如 Herb,Formula；默认 all 覆盖核心 5 类）。",
    ),
    batch_size: int = typer.Option(64, "--batch-size", help="嵌入批量大小。"),  # noqa: B008
) -> None:
    """重建 HNSW 向量索引：实体语义卡 → bge-m3 编码 → Neo4j 节点写回（C10）。"""
    setup_logging(dev=True)
    from tcm_kg.graphdb import build_store_from_settings
    from tcm_kg.pipeline.embedding import build_embedder_from_settings
    from tcm_kg.pipeline.reindex import reindex_graph

    target_labels = (
        None
        if labels.strip().lower() == "all"
        else tuple(lb.strip() for lb in labels.split(",") if lb.strip())
    )
    try:
        repo = build_store_from_settings()
    except Exception as exc:  # noqa: BLE001
        typer.secho(f"Neo4j 不可达：{exc}", fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc
    constraints = (_REPO_ROOT / "scripts" / "init_constraints.cypher").read_text(encoding="utf-8")
    repo.apply_constraints(constraints)
    embedder = build_embedder_from_settings()
    with repo:
        stats = reindex_graph(repo, embedder, labels=target_labels, encode_batch_size=batch_size)
    typer.echo(
        f"向量索引重建完成：共 {stats.total_indexed} 节点"
        f"（dim={stats.dim}），分布：{stats.by_label}"
    )


@app.command()
def chat() -> None:
    """命令行问答（LangGraph Agent 交互；LLM 未配置时规则 Agent）。"""
    import asyncio

    setup_logging(dev=True)
    from tcm_kg.agent.graph import RuleBasedAgent, ToolLoopAgent
    from tcm_kg.agent.tools import AgentTools
    from tcm_kg.graphdb import build_store_from_settings
    from tcm_kg.pipeline.llm import build_llm_from_settings

    try:
        repo = build_store_from_settings()
    except Exception as exc:  # noqa: BLE001
        typer.secho(f"Neo4j 不可达：{exc}", fg=typer.colors.RED)
        typer.secho("请先启动：make up && tcm load", fg=typer.colors.YELLOW)
        raise typer.Exit(code=1) from exc
    tools = AgentTools(repo, allow_raw_cypher=False)
    agent: ToolLoopAgent | RuleBasedAgent
    try:
        agent = ToolLoopAgent(build_llm_from_settings(), tools)
        typer.echo("（LangGraph LLM Agent 已启用）")
    except Exception:  # noqa: BLE001
        agent = RuleBasedAgent(tools)
        typer.echo("（LLM 未配置，规则问答模式；配置 backend/.env 可启用 LLM）")
    typer.echo("输入问题（quit 退出）。示例：查询「附子」详情 / 心悸失眠乏力是什么证")
    while True:
        try:
            question = typer.prompt("\n问题").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not question or question.lower() in ("quit", "exit", "q"):
            break
        res = asyncio.run(agent.run(question, thread_id="cli-session"))
        typer.echo(f"\n{res.answer}")
        typer.echo(
            f"[safety={res.safety.level} | evidence={len(res.evidence)} "
            f"| trace={res.trace_id}]\n"
        )


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", "--host", help="监听地址。"),  # noqa: B008
    port: int = typer.Option(8000, "--port", help="监听端口。"),  # noqa: B008
) -> None:
    """启动 FastAPI 服务（Phase F）。"""
    setup_logging(dev=True)
    import uvicorn

    from tcm_kg.api.app import create_default_app

    typer.echo(f"API → http://{host}:{port}/docs")
    uvicorn.run(create_default_app(), host=host, port=port)


@app.command("eval")
def run_eval(
    dataset: Path | None = typer.Option(  # noqa: B008
        None, "--dataset", help="评测集 JSONL 路径（默认 docs/eval/golden-set-v1.jsonl）。"
    ),
    offline: bool = typer.Option(  # noqa: B008
        True, "--offline/--live", help="offline 使用内置临床夹具（CI 门禁）；live 连接 Neo4j。"
    ),
    min_pass_rate: float = typer.Option(  # noqa: B008
        0.85, "--min-pass-rate", help="最低通过率门禁（默认 0.85）。"
    ),
) -> None:
    """运行临床安全与问答黄金评测集（0 剂量泄露 + 100% 安全红线门禁）。"""
    import asyncio

    setup_logging(dev=True)
    from tcm_kg.agent.graph import RuleBasedAgent, ToolLoopAgent
    from tcm_kg.agent.tools import AgentTools
    from tcm_kg.eval.runner import InMemoryClinicalRepo, load_golden_cases, run_eval_suite

    target_dataset = dataset or (_REPO_ROOT / "docs" / "eval" / "golden-set-v1.jsonl")
    cases = load_golden_cases(target_dataset)
    if offline:
        tools = AgentTools(InMemoryClinicalRepo(), allow_raw_cypher=False)
        agent: ToolLoopAgent | RuleBasedAgent = RuleBasedAgent(tools)
    else:
        from tcm_kg.graphdb.repo import build_repo_from_settings
        from tcm_kg.pipeline.llm import build_llm_from_settings

        repo = build_repo_from_settings()
        tools = AgentTools(repo, allow_raw_cypher=False)
        try:
            agent = ToolLoopAgent(build_llm_from_settings(), tools)
        except Exception:  # noqa: BLE001
            agent = RuleBasedAgent(tools)

    report = asyncio.run(run_eval_suite(cases, agent))
    typer.echo(report.format_summary())
    if not report.gate_passed(min_pass_rate=min_pass_rate):
        typer.secho("评测门禁未通过！", fg=typer.colors.RED)
        raise typer.Exit(code=1)
    typer.secho("评测门禁通过 ✓", fg=typer.colors.GREEN)


@app.command()
def mcp(
    offline: bool = typer.Option(  # noqa: B008
        False, "--offline", help="使用内置演示临床图谱（本地调试 MCP 客户端用）。"
    ),
) -> None:
    """启动 Model Context Protocol (MCP) stdio 工具服务，供外部 Agent/HIS 接入。"""
    from tcm_kg.agent.tools import AgentTools
    from tcm_kg.mcp_server import MCPServer

    if offline:
        from tcm_kg.eval.runner import InMemoryClinicalRepo

        tools = AgentTools(InMemoryClinicalRepo(), allow_raw_cypher=False)
        MCPServer(tools).serve_stdio()
        return

    from tcm_kg.graphdb import build_store_from_settings

    repo = build_store_from_settings()
    with repo:
        tools = AgentTools(repo, allow_raw_cypher=False)
        MCPServer(tools).serve_stdio()


def main() -> None:
    """入口（pyproject [project.scripts] tcm 指向此函数）。"""
    app()


if __name__ == "__main__":
    main()
