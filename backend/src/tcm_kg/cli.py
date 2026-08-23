"""tcm CLI（B7 骨架）：数据管线与服务入口。

子命令在 Phase C（数据管线）/ Phase E（Agent）逐步接入实现；
当前为带帮助文档的占位实现，`tcm --help` 可查。
"""

from pathlib import Path

import typer

from tcm_kg.core.logging import setup_logging
from tcm_kg.pipeline.download import download_all
from tcm_kg.pipeline.parse import PARSERS, format_report, parse_cli
from tcm_kg.pipeline.sources import ALL_SOURCES

app = typer.Typer(
    name="tcm",
    help="本草通 2.0（tcm-kg）：中医知识图谱数据管线与服务 CLI",
    no_args_is_help=True,
    add_completion=False,
)

# 项目根（backend/src/tcm_kg/cli.py -> tcm-kg/）
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _stub(phase: str) -> None:
    typer.secho(f"尚未实现：将于 Phase {phase} 接入。", fg=typer.colors.YELLOW)
    raise typer.Exit(code=1)


@app.command()
def download(
    raw_dir: Path | None = typer.Option(  # noqa: B008
        None, "--raw-dir", help="数据落盘目录（默认 <repo>/data/raw）。"
    ),
    legacy_src: Path | None = typer.Option(  # noqa: B008
        None,
        "--legacy-src",
        help="旧项目已爬 txt 目录（默认 <repo>/../__001__clawler；不存在则跳过）。",
    ),
    force: bool = typer.Option(False, "--force", help="忽略本地已有文件强制重下。"),  # noqa: B008
) -> None:
    """下载冷启动数据源（SymMap/BATMAN/nmm-data/OpenKG/国标 PDF）→ data/raw/（C1）。"""
    setup_logging(dev=True)
    target_raw = raw_dir or (_REPO_ROOT / "data" / "raw")
    legacy_default = _REPO_ROOT.parent / "__001__clawler"
    legacy: Path | None
    if legacy_src is not None:
        legacy = legacy_src
    elif legacy_default.is_dir():
        legacy = legacy_default
    else:
        typer.secho(f"旧项目目录不存在，跳过 legacy 复制：{legacy_default}", fg=typer.colors.YELLOW)
        legacy = None
    stats = download_all(
        ALL_SOURCES,
        target_raw,
        legacy_src=legacy,
        force=force,
    )
    typer.echo(
        f"完成：下载 {stats['downloaded']} 个文件，跳过（未变化）{stats['skipped']} 个，"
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
    """LLM 结构化抽取（旧项目 txt + 药典文本，带 provenance）（C4）。"""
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
    except Exception as exc:  # noqa: BLE001 配置缺失提示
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
def align() -> None:
    """实体对齐：召回 + 精判 + 审核队列（C6-C8）。"""
    _stub("C")


@app.command()
def load() -> None:
    """入库加载（含 L1 安全过滤与 L2 分级推导）（C9）。"""
    _stub("C")


@app.command()
def reindex() -> None:
    """重建向量索引：bge-m3 嵌入 + HNSW（C10）。"""
    _stub("C")


@app.command()
def chat() -> None:
    """命令行问答（Agent 交互，Phase E）。"""
    _stub("E")


def main() -> None:
    """入口（pyproject [project.scripts] tcm 指向此函数）。"""
    app()


if __name__ == "__main__":
    main()
