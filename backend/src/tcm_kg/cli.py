"""tcm CLI（B7 骨架）：数据管线与服务入口。

子命令在 Phase C（数据管线）/ Phase E（Agent）逐步接入实现；
当前为带帮助文档的占位实现，`tcm --help` 可查。
"""

import typer

app = typer.Typer(
    name="tcm",
    help="本草通 2.0（tcm-kg）：中医知识图谱数据管线与服务 CLI",
    no_args_is_help=True,
    add_completion=False,
)


def _stub(phase: str) -> None:
    typer.secho(f"尚未实现：将于 Phase {phase} 接入。", fg=typer.colors.YELLOW)
    raise typer.Exit(code=1)


@app.command()
def download() -> None:
    """下载冷启动数据源（SymMap/BATMAN/nmm-data/OpenKG/国标 PDF）→ data/raw/（C1）。"""
    _stub("C")


@app.command()
def parse() -> None:
    """解析归一：各源 → 统一中间 JSONL（C3）。"""
    _stub("C")


@app.command()
def extract() -> None:
    """LLM 结构化抽取（旧项目 txt + 药典文本，带 provenance）（C4）。"""
    _stub("C")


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
